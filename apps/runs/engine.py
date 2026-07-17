"""AsyncIO execution engine.

Celery delivers `execute_account_job(job_id)` tasks; each task drives this
engine. The engine is a plain asyncio coroutine so it can also be executed in
large concurrent batches inside a single event loop (`execute_jobs_batch`),
which is how the load test achieves high concurrency and how future dedicated
async workers can run.

Safety properties enforced here:
- All-or-nothing Redis concurrency slots: per-account (serializes conflicting
  jobs on one account), per-workflow global, per-provider, per-organization.
- Circuit breaker per provider (open → jobs requeue until cooldown).
- Request timeout on every provider call.
- Retry with exponential backoff + full respect for 429 Retry-After.
- Heartbeats for crash detection; interrupted jobs resume from the step they
  were on (idempotency keys make provider steps replay-safe).
- Cooperative pause/cancel between steps.
"""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from enum import Enum

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from apps.core.redaction import redact
from apps.core.redis import CircuitBreaker, ConcurrencySlot, acquire_slots, release_slots
from apps.providers.base import (
    PermanentProviderError,
    ProviderError,
    RateLimitedError,
)
from apps.providers.health import record_provider_result
from apps.providers.registry import get_adapter
from apps.runs.models import (
    RUNNABLE_JOB_STATUSES,
    AccountJob,
    JobStatus,
    RunStatus,
    StepExecution,
    StepStatus,
)
from apps.workflows.steps import render_params, render_template_string

logger = logging.getLogger("orchestrator.engine")

# Waits shorter than these happen in-process (asyncio.sleep); longer waits
# requeue the job with a countdown so worker capacity is never parked.
INPROCESS_RETRY_AFTER_MAX = 75.0
INPROCESS_BACKOFF_MAX = 30.0
INPROCESS_DELAY_STEP_MAX = 60.0
HEARTBEAT_CHUNK = 15.0
SLOT_TTL = max(getattr(settings, "JOB_STALE_AFTER_SECONDS", 120), 120) + 60
MAX_TRANSITIONS_FACTOR = 4  # condition-goto loop guard


class Outcome(Enum):
    DONE = "done"          # job reached a terminal/parked state
    REQUEUE = "requeue"    # deliver again after `delay` seconds
    SKIPPED = "skipped"    # job was not in a runnable state


@dataclass
class EngineResult:
    outcome: Outcome
    delay: float = 0.0
    detail: str = ""


# ---------------------------------------------------------------------------
# Sync DB helpers (executed in worker threads; each closes stale connections)
# ---------------------------------------------------------------------------
def _db(func):
    def wrapper(*args, **kwargs):
        close_old_connections()
        return func(*args, **kwargs)

    wrapper.__name__ = func.__name__
    return sync_to_async(wrapper, thread_sensitive=False)


@_db
def _load_environment(job_id: int):
    job = (
        AccountJob.objects.select_related(
            "run", "run__template", "run__version", "run__organization", "account"
        )
        .filter(pk=job_id)
        .first()
    )
    if job is None:
        return None
    return job


@_db
def _mark_running(job_id: int) -> bool:
    """Atomically flip a runnable job to RUNNING. Returns False if someone else
    already did (duplicate task delivery)."""
    now = timezone.now()
    updated = AccountJob.objects.filter(
        pk=job_id, status__in=list(RUNNABLE_JOB_STATUSES)
    ).update(status=JobStatus.RUNNING, heartbeat_at=now, updated_at=now)
    if updated:
        AccountJob.objects.filter(pk=job_id, started_at__isnull=True).update(started_at=now)
        job = AccountJob.objects.select_related("run").get(pk=job_id)
        if job.run.status in (RunStatus.QUEUED, RunStatus.SCHEDULED, RunStatus.RETRYING):
            job.run.status = RunStatus.RUNNING
            if job.run.started_at is None:
                job.run.started_at = now
            job.run.save(update_fields=["status", "started_at", "updated_at"])
    return bool(updated)


@_db
def _heartbeat(job_id: int) -> tuple[str, str]:
    """Refresh the heartbeat and return fresh (job_status, run_status) for
    cooperative pause/cancel."""
    now = timezone.now()
    AccountJob.objects.filter(pk=job_id).update(heartbeat_at=now)
    row = AccountJob.objects.filter(pk=job_id).values_list("status", "run__status").first()
    return (row[0], row[1]) if row else (JobStatus.CANCELLED, RunStatus.CANCELLED)


@_db
def _upsert_step(job_id: int, step: dict, step_index: int, idempotency_key: str) -> int:
    now = timezone.now()
    record, created = StepExecution.objects.get_or_create(
        job_id=job_id,
        step_index=step_index,
        defaults={
            "step_id": step.get("id", f"s{step_index + 1}"),
            "step_type": step.get("type", ""),
            "name": step.get("name", ""),
            "status": StepStatus.RUNNING,
            "idempotency_key": idempotency_key,
            "started_at": now,
        },
    )
    if not created:
        record.status = StepStatus.RUNNING
        record.attempts = record.attempts + 1
        record.save(update_fields=["status", "attempts", "updated_at"])
    return record.id


@_db
def _complete_step(
    step_record_id: int,
    job_id: int,
    *,
    status: str,
    output: dict | None,
    error: str,
    next_index: int,
    context: dict,
    job_status: str | None = None,
    step_retries: int = 0,
) -> None:
    now = timezone.now()
    record = StepExecution.objects.get(pk=step_record_id)
    record.status = status
    record.output = redact(output or {})
    record.error = error[:500]
    record.finished_at = now
    if record.started_at:
        record.duration_ms = int((now - record.started_at).total_seconds() * 1000)
    record.save(
        update_fields=["status", "output", "error", "finished_at", "duration_ms", "updated_at"]
    )
    fields = {
        "current_step_index": next_index,
        "context": redact(context),
        "step_retries": step_retries,
        "heartbeat_at": now,
        "updated_at": now,
    }
    if job_status:
        fields["status"] = job_status
    AccountJob.objects.filter(pk=job_id).update(**fields)


@_db
def _park_job(job_id: int, *, status: str, step_index: int, step_retries: int, error: str = "") -> None:
    """Persist state before releasing the worker (requeue/pause/approval)."""
    AccountJob.objects.filter(pk=job_id).update(
        status=status,
        current_step_index=step_index,
        step_retries=step_retries,
        error=error[:500],
        heartbeat_at=None,
        updated_at=timezone.now(),
    )


@_db
def _finish_job(job_id: int, *, status: str, error: str = "") -> None:
    now = timezone.now()
    AccountJob.objects.filter(pk=job_id).update(
        status=status, error=error[:500], finished_at=now, heartbeat_at=None, updated_at=now
    )
    job = AccountJob.objects.select_related("account").get(pk=job_id)
    account = job.account
    if status == JobStatus.COMPLETED:
        account.health = "healthy"
        account.last_synced_at = now
        account.save(update_fields=["health", "last_synced_at", "updated_at"])
    elif status == JobStatus.FAILED:
        account.health = "degraded"
        account.last_failure_at = now
        account.last_error = (error or "Workflow job failed")[:300]
        account.save(update_fields=["health", "last_failure_at", "last_error", "updated_at"])


@_db
def _create_step_approval(job_id: int, step: dict, step_index: int) -> None:
    from apps.approvals.services import create_step_approval

    job = AccountJob.objects.select_related("run", "organization").get(pk=job_id)
    create_step_approval(job, step, step_index)


@_db
def _send_step_notification(job_id: int, title: str, body: str, level: str) -> None:
    from apps.notifications.services import notify_workflow_step

    job = AccountJob.objects.select_related("run", "organization", "run__initiated_by").get(pk=job_id)
    notify_workflow_step(job, title=title, body=body, level=level)


@_db
def _finalize_run_if_complete(run_id: int) -> None:
    from apps.runs.tasks import finalize_run

    finalize_run(run_id)


# ---------------------------------------------------------------------------
# Condition evaluation (safe, data-driven — never eval)
# ---------------------------------------------------------------------------
def _coerce(value):
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "false"):
            return lowered == "true"
        try:
            return float(value) if "." in value else int(value)
        except ValueError:
            return value
    return value


def evaluate_condition(config: dict, *, variables: dict, context: dict, account) -> bool:
    left = config.get("left")
    right = config.get("right")
    if isinstance(left, str):
        left = render_template_string(left, variables=variables, context=context, account=account)
    if isinstance(right, str):
        right = render_template_string(right, variables=variables, context=context, account=account)
    left, right = _coerce(left), _coerce(right)
    op = config.get("op", "eq")
    try:
        if op == "eq":
            return left == right
        if op == "ne":
            return left != right
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        if op == "lte":
            return left <= right
        if op == "contains":
            return str(right) in str(left)
        if op == "truthy":
            return bool(left)
        if op == "falsy":
            return not bool(left)
    except TypeError:
        return False
    return False


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------
def _slots_for(job) -> list[ConcurrencySlot]:
    template = job.run.template
    adapter = get_adapter(template.provider)
    org = job.run.organization
    provider_limit = min(adapter.max_concurrency, settings.MAX_CONCURRENCY_PER_PROVIDER)
    org_limit = min(org.max_concurrent_jobs, settings.MAX_CONCURRENCY_PER_ORG)
    slots = [
        ConcurrencySlot(f"acct:{job.account_id}:wf:{template.id}", template.per_account_concurrency),
        ConcurrencySlot(f"wf:{template.id}", template.global_concurrency),
        ConcurrencySlot(f"provider:{template.provider}", provider_limit),
        ConcurrencySlot(f"org:{org.id}", org_limit),
    ]
    for slot in slots:
        slot.TTL = SLOT_TTL
    return slots


async def _pause_or_cancel(
    job_id: int, job_status: str, run_status: str, step_index: int
) -> EngineResult | None:
    """Handle cooperative control signals observed between steps."""
    if run_status == RunStatus.CANCELLED or job_status == JobStatus.CANCELLED:
        await _finish_job(job_id, status=JobStatus.CANCELLED, error="Cancelled")
        return EngineResult(Outcome.DONE, detail="cancelled")
    if run_status == RunStatus.PAUSED or job_status == JobStatus.PAUSED:
        await _park_job(job_id, status=JobStatus.PAUSED, step_index=step_index, step_retries=0)
        return EngineResult(Outcome.DONE, detail="paused")
    return None


async def _sleep_cooperatively(job_id: int, seconds: float, slots: list[ConcurrencySlot]) -> str | None:
    """Sleep in chunks, refreshing heartbeat/slots and watching for control
    signals. Returns a control status ('paused'/'cancelled') or None."""
    remaining = float(seconds)
    while remaining > 0:
        chunk = min(HEARTBEAT_CHUNK, remaining)
        await asyncio.sleep(chunk)
        remaining -= chunk
        for slot in slots:
            slot.refresh()
        job_status, run_status = await _heartbeat(job_id)
        if run_status == RunStatus.CANCELLED or job_status == JobStatus.CANCELLED:
            return "cancelled"
        if run_status == RunStatus.PAUSED or job_status == JobStatus.PAUSED:
            return "paused"
    return None


async def run_job(job_id: int) -> EngineResult:  # noqa: C901 - the state machine lives here
    job = await _load_environment(job_id)
    if job is None:
        return EngineResult(Outcome.SKIPPED, detail="job not found")
    if job.status not in RUNNABLE_JOB_STATUSES:
        return EngineResult(Outcome.SKIPPED, detail=f"not runnable ({job.status})")

    run = job.run
    template = run.template
    version = run.version
    account = job.account

    # NOTE: run-level approval gating is enforced through job statuses (gated
    # jobs are WAITING_APPROVAL, hence not runnable) — a run that is
    # WAITING_APPROVAL because of ONE job's step checkpoint must not block the
    # other, runnable jobs.
    if run.status in (RunStatus.CANCELLED, RunStatus.PAUSED):
        if run.status == RunStatus.CANCELLED:
            await _finish_job(job_id, status=JobStatus.CANCELLED, error="Run cancelled")
            await _finalize_run_if_complete(run.id)
        return EngineResult(Outcome.SKIPPED, detail=f"run is {run.status}")

    if job.not_before and job.not_before > timezone.now():
        delay = (job.not_before - timezone.now()).total_seconds()
        return EngineResult(Outcome.REQUEUE, delay=max(1.0, delay), detail="not_before")

    adapter = get_adapter(template.provider)
    breaker = CircuitBreaker(f"provider:{template.provider}")

    # Provider circuit open → don't even take slots; try again after cooldown.
    if not await asyncio.to_thread(breaker.allow_request):
        return EngineResult(
            Outcome.REQUEUE, delay=breaker.cooldown + random.uniform(0, 5), detail="circuit open"
        )

    slots = _slots_for(job)
    if not await asyncio.to_thread(acquire_slots, slots):
        # Concurrency limits reached somewhere — brief, spread-out retry.
        return EngineResult(Outcome.REQUEUE, delay=5 + random.uniform(0, 10), detail="slots busy")

    try:
        if not await _mark_running(job_id):
            return EngineResult(Outcome.SKIPPED, detail="already claimed")

        steps: list[dict] = version.steps
        variables = {**version.variables, **(run.variables or {})}
        context: dict = dict(job.context or {})
        index = int(job.current_step_index)
        step_retries = int(job.step_retries)
        transitions = 0
        max_transitions = max(len(steps) * MAX_TRANSITIONS_FACTOR, 8)
        id_to_index = {step.get("id"): i for i, step in enumerate(steps)}

        while index < len(steps):
            transitions += 1
            if transitions > max_transitions:
                await _finish_job(
                    job_id, status=JobStatus.FAILED,
                    error="Aborted: condition branches formed a loop.",
                )
                await _finalize_run_if_complete(run.id)
                return EngineResult(Outcome.DONE, detail="loop detected")

            job_status, run_status = await _heartbeat(job_id)
            control = await _pause_or_cancel(job_id, job_status, run_status, index)
            if control:
                if control.detail == "cancelled":
                    await _finalize_run_if_complete(run.id)
                return control
            for slot in slots:
                slot.refresh()

            step = steps[index]
            step_type = step.get("type")
            config = step.get("config") or {}
            step_idem = f"{job.idempotency_key}:{step.get('id', index)}"
            record_id = await _upsert_step(job_id, step, index, step_idem)
            next_index = index + 1

            try:
                # ---------------------------------------------- provider call
                if step_type == "provider_action":
                    rendered = dict(config)
                    rendered["params"] = render_params(
                        config.get("params", {}), variables=variables, context=context, account=account
                    )
                    rendered_step = {**step, "config": rendered}
                    attempt = step_retries
                    rate_limit_hits = 0
                    while True:
                        try:
                            result = await asyncio.wait_for(
                                adapter.execute_workflow_step(
                                    account, account.get_credentials(), rendered_step, context, step_idem
                                ),
                                timeout=settings.PROVIDER_REQUEST_TIMEOUT_SECONDS,
                            )
                        except RateLimitedError as exc:
                            rate_limit_hits += 1
                            await asyncio.to_thread(record_provider_result, template.provider, False)
                            if rate_limit_hits > 10:
                                raise ProviderError(
                                    "Rate limited too many times in a row.", retryable=True
                                ) from exc
                            if exc.retry_after <= INPROCESS_RETRY_AFTER_MAX:
                                control_state = await _sleep_cooperatively(
                                    job_id, exc.retry_after, slots
                                )
                                if control_state:
                                    await _park_job(
                                        job_id,
                                        status=JobStatus.PAUSED
                                        if control_state == "paused"
                                        else JobStatus.CANCELLED,
                                        step_index=index,
                                        step_retries=attempt,
                                    )
                                    return EngineResult(Outcome.DONE, detail=control_state)
                                continue  # honour Retry-After, then try again
                            await _park_job(
                                job_id, status=JobStatus.RETRYING,
                                step_index=index, step_retries=attempt,
                                error=f"Rate limited; retry after {exc.retry_after:.0f}s",
                            )
                            return EngineResult(
                                Outcome.REQUEUE, delay=exc.retry_after, detail="retry-after"
                            )
                        except (TimeoutError, ProviderError) as exc:
                            is_permanent = isinstance(exc, PermanentProviderError)
                            await asyncio.to_thread(record_provider_result, template.provider, False)
                            if is_permanent:
                                raise
                            attempt += 1
                            if attempt > template.max_retries:
                                raise ProviderError(
                                    f"Failed after {template.max_retries} retries: {exc}", retryable=True
                                ) from exc
                            backoff = min(
                                template.backoff_base_seconds * (2 ** (attempt - 1)),
                                template.backoff_max_seconds,
                            )
                            backoff *= 1 + random.uniform(0, 0.25)
                            if backoff <= INPROCESS_BACKOFF_MAX:
                                control_state = await _sleep_cooperatively(job_id, backoff, slots)
                                if control_state:
                                    await _park_job(
                                        job_id,
                                        status=JobStatus.PAUSED
                                        if control_state == "paused"
                                        else JobStatus.CANCELLED,
                                        step_index=index,
                                        step_retries=attempt,
                                    )
                                    return EngineResult(Outcome.DONE, detail=control_state)
                                continue
                            await _park_job(
                                job_id, status=JobStatus.RETRYING,
                                step_index=index, step_retries=attempt,
                                error=f"Transient provider failure (attempt {attempt}).",
                            )
                            return EngineResult(Outcome.REQUEUE, delay=backoff, detail="backoff")
                        else:
                            await asyncio.to_thread(record_provider_result, template.provider, True)
                            context[step.get("id", f"s{index}")] = result.output
                            await _complete_step(
                                record_id, job_id,
                                status=StepStatus.COMPLETED,
                                output=result.output,
                                error="",
                                next_index=next_index,
                                context=context,
                                step_retries=0,
                            )
                            step_retries = 0
                            break

                # ---------------------------------------------- transform
                elif step_type == "transform":
                    for key, value in (config.get("set") or {}).items():
                        context[str(key)] = render_params(
                            value, variables=variables, context=context, account=account
                        )
                    await _complete_step(
                        record_id, job_id, status=StepStatus.COMPLETED,
                        output={"set": list((config.get("set") or {}).keys())},
                        error="", next_index=next_index, context=context,
                    )

                # ---------------------------------------------- condition
                elif step_type == "condition":
                    branch = evaluate_condition(
                        config, variables=variables, context=context, account=account
                    )
                    goto = config.get("then_goto") if branch else config.get("else_goto")
                    if goto:
                        target = id_to_index.get(goto)
                        if target is None:
                            raise ProviderError(f"Unknown goto target '{goto}'", retryable=False)
                        next_index = target
                    await _complete_step(
                        record_id, job_id, status=StepStatus.COMPLETED,
                        output={"result": branch, "next": goto or "continue"},
                        error="", next_index=next_index, context=context,
                    )

                # ---------------------------------------------- delay
                elif step_type == "delay":
                    seconds = float(config.get("seconds", 1))
                    if seconds <= INPROCESS_DELAY_STEP_MAX:
                        control_state = await _sleep_cooperatively(job_id, seconds, slots)
                        if control_state:
                            await _park_job(
                                job_id,
                                status=JobStatus.PAUSED
                                if control_state == "paused"
                                else JobStatus.CANCELLED,
                                step_index=index, step_retries=0,
                            )
                            return EngineResult(Outcome.DONE, detail=control_state)
                        await _complete_step(
                            record_id, job_id, status=StepStatus.COMPLETED,
                            output={"slept_seconds": seconds}, error="",
                            next_index=next_index, context=context,
                        )
                    else:
                        # Long delay: mark this step done, park, requeue later.
                        await _complete_step(
                            record_id, job_id, status=StepStatus.COMPLETED,
                            output={"deferred_seconds": seconds}, error="",
                            next_index=next_index, context=context,
                            job_status=JobStatus.RETRYING,
                        )
                        return EngineResult(Outcome.REQUEUE, delay=seconds, detail="long delay")

                # ---------------------------------------------- approval gate
                elif step_type == "approval":
                    await _create_step_approval(job_id, step, index)
                    await _complete_step(
                        record_id, job_id, status=StepStatus.WAITING_APPROVAL,
                        output={}, error="", next_index=index, context=context,
                        job_status=JobStatus.WAITING_APPROVAL,
                    )
                    return EngineResult(Outcome.DONE, detail="waiting approval")

                # ---------------------------------------------- notification
                elif step_type == "notification":
                    title = render_template_string(
                        config.get("title", "Workflow notification"),
                        variables=variables, context=context, account=account,
                    )
                    body = render_template_string(
                        config.get("body", ""), variables=variables, context=context, account=account
                    )
                    await _send_step_notification(job_id, title, body, config.get("level", "info"))
                    await _complete_step(
                        record_id, job_id, status=StepStatus.COMPLETED,
                        output={"title": title}, error="", next_index=next_index, context=context,
                    )

                # ---------------------------------------------- explicit mark
                elif step_type == "mark":
                    result = config.get("result", "success")
                    reason = render_template_string(
                        str(config.get("reason", "")), variables=variables, context=context, account=account
                    )
                    final = JobStatus.COMPLETED if result == "success" else JobStatus.FAILED
                    await _complete_step(
                        record_id, job_id,
                        status=StepStatus.COMPLETED if result == "success" else StepStatus.FAILED,
                        output={"result": result}, error=reason if result != "success" else "",
                        next_index=len(steps), context=context,
                    )
                    await _finish_job(job_id, status=final, error=reason if final == JobStatus.FAILED else "")
                    await _finalize_run_if_complete(run.id)
                    return EngineResult(Outcome.DONE, detail=f"marked {result}")

                else:
                    raise ProviderError(f"Unknown step type '{step_type}'", retryable=False)

            except ProviderError as exc:
                await _complete_step(
                    record_id, job_id,
                    status=StepStatus.FAILED, output={}, error=str(exc),
                    next_index=index, context=context,
                )
                await _finish_job(job_id, status=JobStatus.FAILED, error=str(exc))
                await _finalize_run_if_complete(run.id)
                return EngineResult(Outcome.DONE, detail="failed")

            index = next_index

        await _finish_job(job_id, status=JobStatus.COMPLETED)
        await _finalize_run_if_complete(run.id)
        return EngineResult(Outcome.DONE, detail="completed")

    except Exception as exc:  # unexpected engine bug — fail loudly but safely
        logger.exception("Engine error on job %s", job_id)
        await _finish_job(job_id, status=JobStatus.FAILED, error=f"Engine error: {exc}")
        await _finalize_run_if_complete(job.run_id)
        return EngineResult(Outcome.DONE, detail="engine error")
    finally:
        await asyncio.to_thread(release_slots, slots)


# ---------------------------------------------------------------------------
# Batch driver (load tests / dedicated async workers)
# ---------------------------------------------------------------------------
async def execute_jobs_batch(
    job_ids: list[int], *, concurrency: int = 50, max_cycles: int = 50
) -> dict:
    """Drive many jobs concurrently in one event loop. REQUEUE outcomes are
    honoured with in-loop sleeps. Returns aggregate counters."""
    semaphore = asyncio.Semaphore(max(1, concurrency))
    stats = {"done": 0, "skipped": 0, "requeues": 0, "failed_cycles": 0}

    async def drive(job_id: int) -> None:
        cycles = 0
        while True:
            cycles += 1
            async with semaphore:
                result = await run_job(job_id)
            if result.outcome == Outcome.REQUEUE and cycles < max_cycles:
                stats["requeues"] += 1
                await asyncio.sleep(min(result.delay, 30.0))
                continue
            if result.outcome == Outcome.DONE:
                stats["done"] += 1
            elif result.outcome == Outcome.SKIPPED:
                stats["skipped"] += 1
            else:
                stats["failed_cycles"] += 1
            return

    await asyncio.gather(*(drive(job_id) for job_id in job_ids))
    return stats
