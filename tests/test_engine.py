"""Engine behaviour: idempotency, duplicate prevention, retries, 429s,
circuit breaker, concurrency slots. These drive the real asyncio engine, so
they use transactional DB access (worker threads must see committed rows)."""
import asyncio

import pytest
from django.db import IntegrityError

from apps.core.rbac import Role
from apps.core.redis import CircuitBreaker, get_redis
from apps.providers.demo import DemoProvider
from apps.runs.engine import Outcome, run_job
from apps.runs.models import AccountJob, JobStatus, RunStatus
from apps.runs.services import RunCreationError, create_run
from tests.conftest import make_account, make_workflow

pytestmark = pytest.mark.django_db(transaction=True)


def run_sync(coro):
    return asyncio.run(coro)


def make_run(org_ctx, workflow, accounts, **kwargs):
    return create_run(
        template=workflow, organization=org_ctx.org, accounts=accounts,
        user=org_ctx.admin, membership_role=Role.ADMIN, **kwargs,
    )


def test_job_executes_to_completion(org_ctx, workflow, account):
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    result = run_sync(run_job(job.id))
    assert result.outcome == Outcome.DONE
    job.refresh_from_db()
    run.refresh_from_db()
    assert job.status == JobStatus.COMPLETED
    assert run.status == RunStatus.COMPLETED
    assert run.completed_jobs == 1
    assert job.steps.count() == 1


def test_replayed_job_is_idempotent(org_ctx, workflow, account):
    """Executing the same job twice (duplicate delivery) causes exactly one
    provider side effect."""
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    run_sync(run_job(job.id))
    first = DemoProvider.total_side_effects()
    # simulate duplicate task delivery / crash-recovery re-run
    AccountJob.objects.filter(pk=job.pk).update(status=JobStatus.RETRYING, current_step_index=0)
    run_sync(run_job(job.id))
    job.refresh_from_db()
    assert job.status == JobStatus.COMPLETED
    assert DemoProvider.total_side_effects() == first  # replay, no new side effect
    assert DemoProvider.duplicate_side_effects() == {}


def test_duplicate_run_idempotency_key_rejected(org_ctx, workflow, account):
    make_run(org_ctx, workflow, [account], idempotency_key="dup-key-1")
    with pytest.raises(RunCreationError, match="idempotency"):
        make_run(org_ctx, workflow, [account], idempotency_key="dup-key-1")


def test_one_job_per_account_per_run(org_ctx, workflow, account):
    run = make_run(org_ctx, workflow, [account])
    with pytest.raises(IntegrityError):
        AccountJob.objects.create(
            run=run, organization=org_ctx.org, account=account,
            idempotency_key="different-key",
        )


def test_retry_with_backoff_then_success(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Flaky", "type": "provider_action",
         "config": {"action": "noop", "simulate": {"latency_ms": 1, "fail_times": 2}}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    result = run_sync(run_job(job.id))
    assert result.outcome == Outcome.DONE
    job.refresh_from_db()
    assert job.status == JobStatus.COMPLETED
    step = job.steps.get()
    assert step.output.get("attempt") == 3  # failed twice, succeeded third


def test_retries_exhausted_marks_job_failed(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Always down", "type": "provider_action",
         "config": {"action": "noop", "simulate": {"latency_ms": 1, "fail_times": 99}}},
    ], max_retries=2)
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    run_sync(run_job(job.id))
    job.refresh_from_db()
    run.refresh_from_db()
    assert job.status == JobStatus.FAILED
    assert "retries" in job.error
    assert run.status == RunStatus.FAILED
    assert run.failed_jobs == 1


def test_permanent_error_fails_fast_without_retries(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Bad request", "type": "provider_action",
         "config": {"action": "noop", "simulate": {"permanent_error": True}}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    run_sync(run_job(job.id))
    job.refresh_from_db()
    assert job.status == JobStatus.FAILED
    assert job.steps.get().attempts == 1  # no retry on permanent errors


def test_rate_limit_retry_after_is_honoured_in_process(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "429 once", "type": "provider_action",
         "config": {"action": "noop",
                    "simulate": {"latency_ms": 1, "rate_limit_times": 1, "retry_after": 0.3}}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    import time

    started = time.monotonic()
    run_sync(run_job(job.id))
    elapsed = time.monotonic() - started
    job.refresh_from_db()
    assert job.status == JobStatus.COMPLETED
    assert elapsed >= 0.3  # waited at least Retry-After before the second call


def test_long_retry_after_requeues_instead_of_blocking(org_ctx, account, settings):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "429 long", "type": "provider_action",
         "config": {"action": "noop",
                    "simulate": {"latency_ms": 1, "rate_limit_times": 1, "retry_after": 500}}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    result = run_sync(run_job(job.id))
    assert result.outcome == Outcome.REQUEUE
    assert result.delay == pytest.approx(500, abs=1)
    job.refresh_from_db()
    assert job.status == JobStatus.RETRYING  # parked, resumable


def test_circuit_breaker_opens_and_requeues(org_ctx, workflow, account, settings):
    breaker = CircuitBreaker("provider:demo")
    for _ in range(settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD):
        breaker.record_failure()
    assert breaker.state() == "open"

    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    result = run_sync(run_job(job.id))
    assert result.outcome == Outcome.REQUEUE
    assert result.detail == "circuit open"
    job.refresh_from_db()
    assert job.status == JobStatus.QUEUED  # untouched, will be retried later


def test_transform_condition_delay_and_mark_steps(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Set flag", "type": "transform",
         "config": {"set": {"vip": True, "who": "{{account.name}}"}}},
        {"id": "s2", "name": "Branch", "type": "condition",
         "config": {"left": "{{ctx.vip}}", "op": "eq", "right": True, "then_goto": "s4"}},
        {"id": "s3", "name": "Should be skipped", "type": "mark",
         "config": {"result": "failure", "reason": "wrong branch"}},
        {"id": "s4", "name": "Tiny delay", "type": "delay", "config": {"seconds": 1}},
        {"id": "s5", "name": "Win", "type": "mark", "config": {"result": "success"}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    run_sync(run_job(job.id))
    job.refresh_from_db()
    assert job.status == JobStatus.COMPLETED
    assert job.context["vip"] is True
    assert job.context["who"] == account.name
    executed_ids = set(job.steps.values_list("step_id", flat=True))
    assert "s3" not in executed_ids  # branch skipped it


def test_condition_loop_detection(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Loop", "type": "condition",
         "config": {"left": 1, "op": "eq", "right": 1, "then_goto": "s1"}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    run_sync(run_job(job.id))
    job.refresh_from_db()
    assert job.status == JobStatus.FAILED
    assert "loop" in job.error.lower()


def test_inactive_accounts_are_skipped_at_run_creation(org_ctx, workflow):
    active = make_account(org_ctx.org, name="Active one")
    paused = make_account(org_ctx.org, name="Paused one", status="paused")
    run = make_run(org_ctx, workflow, [active, paused])
    assert run.total_jobs == 1
    assert run.jobs.get().account_id == active.id

    with pytest.raises(RunCreationError):
        make_run(org_ctx, workflow, [paused])


def test_cancel_between_steps(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "One", "type": "provider_action",
         "config": {"action": "noop", "simulate": {"latency_ms": 1}}},
        {"id": "s2", "name": "Cancelled before this", "type": "provider_action",
         "config": {"action": "noop", "simulate": {"latency_ms": 1}}},
    ])
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()

    async def cancel_midway():
        from asgiref.sync import sync_to_async

        task = asyncio.create_task(run_job(job.id))
        # cancel as soon as the run flips to RUNNING

        async def flip():
            from apps.runs.models import WorkflowRun

            for _ in range(200):
                status = await sync_to_async(
                    lambda: WorkflowRun.objects.get(pk=run.pk).status, thread_sensitive=False
                )()
                if status == RunStatus.RUNNING:
                    await sync_to_async(
                        lambda: WorkflowRun.objects.filter(pk=run.pk).update(
                            status=RunStatus.CANCELLED
                        ),
                        thread_sensitive=False,
                    )()
                    return
                await asyncio.sleep(0.005)

        await asyncio.gather(task, flip())
        return task.result()

    run_sync(cancel_midway())
    job.refresh_from_db()
    assert job.status in (JobStatus.CANCELLED, JobStatus.COMPLETED)


def test_engine_slot_contention_requeues(org_ctx, workflow, account):
    """When the per-account slot is taken, a second job politely requeues."""
    from apps.core.redis import ConcurrencySlot

    slot = ConcurrencySlot(f"acct:{account.id}:wf:{workflow.id}", 1)
    assert slot.acquire()
    try:
        run = make_run(org_ctx, workflow, [account])
        job = run.jobs.get()
        result = run_sync(run_job(job.id))
        assert result.outcome == Outcome.REQUEUE
        assert result.detail == "slots busy"
        job.refresh_from_db()
        assert job.status == JobStatus.QUEUED
    finally:
        slot.release()


def test_batch_driver_completes_all_jobs_without_duplicates(org_ctx):
    from apps.runs.engine import execute_jobs_batch

    workflow = make_workflow(org_ctx.org, org_ctx.admin, global_concurrency=10)
    accounts = [make_account(org_ctx.org, name=f"B{i}") for i in range(6)]
    run = make_run(org_ctx, workflow, accounts)
    job_ids = list(run.jobs.values_list("id", flat=True))
    stats = run_sync(execute_jobs_batch(job_ids, concurrency=6))
    assert stats["done"] == 6
    run.refresh_from_db()
    assert run.status == RunStatus.COMPLETED
    assert run.completed_jobs == 6
    assert DemoProvider.duplicate_side_effects() == {}


def test_engine_releases_slots_after_run(org_ctx, workflow, account):
    run = make_run(org_ctx, workflow, [account])
    job = run.jobs.get()
    run_sync(run_job(job.id))
    client = get_redis()
    for key in client.keys("slots:*"):
        assert int(client.get(key) or 0) == 0, f"leaked slot {key}"
