"""Run lifecycle: creation, targeting, dispatch, and user actions.

Duplicate-execution guards, in order:
1. run.idempotency_key is UNIQUE — API/webhook retries of the same trigger
   can't create a second run.
2. (run, account) is UNIQUE — one job per account per run at the DB level.
3. job.idempotency_key is UNIQUE and deterministic (run key + account id).
4. Redis concurrency slots serialize conflicting jobs on the same account
   across runs (per_account_concurrency, default 1).
5. Provider adapters replay results for already-executed idempotency keys.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audits.services import record_audit
from apps.connected.models import AccountStatus, ConnectedAccount
from apps.core.rbac import Perm, role_has_perm
from apps.egress.models import select_profile_for
from apps.runs.models import (
    TERMINAL_JOB_STATUSES,
    AccountJob,
    JobStatus,
    RunStatus,
    WorkflowRun,
    new_idempotency_key,
)
from apps.workflows.models import WorkflowTemplate


class RunCreationError(ValueError):
    pass


@dataclass
class RunPreview:
    """Shown before a bulk run starts (account count, duration, warnings)."""

    account_count: int
    step_count: int
    per_account_concurrency: int
    global_concurrency: int
    jitter_seconds: int
    requires_approval: bool
    estimated_seconds: int
    warnings: list[str] = field(default_factory=list)


AVERAGE_STEP_SECONDS = 1.0  # planning heuristic for previews only


def build_preview(template: WorkflowTemplate, accounts) -> RunPreview:
    definition = (
        template.current_version.definition if template.current_version else template.draft_definition
    )
    steps = definition.get("steps", []) if definition else []
    delay_seconds = sum(
        float(step.get("config", {}).get("seconds", 0)) for step in steps if step.get("type") == "delay"
    )
    account_count = len(accounts)
    effective_concurrency = max(1, min(template.global_concurrency, account_count or 1))
    waves = (account_count + effective_concurrency - 1) // effective_concurrency if account_count else 0
    estimated = int(waves * (len(steps) * AVERAGE_STEP_SECONDS + delay_seconds)) + template.jitter_seconds

    warnings: list[str] = []
    if account_count > 100:
        warnings.append(f"This run targets {account_count} accounts — a large bulk operation.")
    if any(step.get("type") == "approval" for step in steps):
        warnings.append("The workflow contains approval checkpoints; jobs will pause mid-run.")
    if template.requires_approval:
        warnings.append("This workflow requires approval before execution starts.")
    not_runnable = [a for a in accounts if a.status != AccountStatus.ACTIVE]
    if not_runnable:
        warnings.append(f"{len(not_runnable)} selected account(s) are not Active and will be skipped.")
    return RunPreview(
        account_count=account_count,
        step_count=len(steps),
        per_account_concurrency=template.per_account_concurrency,
        global_concurrency=template.global_concurrency,
        jitter_seconds=template.jitter_seconds,
        requires_approval=template.requires_approval,
        estimated_seconds=max(estimated, 0),
        warnings=warnings,
    )


def _job_delays(count: int, jitter_seconds: int) -> list[float]:
    """Spread job start offsets across the Load Distribution Window.

    Deterministic even spacing plus a small random component within each slot —
    smooths internal load spikes; it is not a stealth mechanism.
    """
    if count <= 0:
        return []
    if jitter_seconds <= 0:
        return [0.0] * count
    slot = jitter_seconds / count
    return [round(i * slot + random.uniform(0, slot), 3) for i in range(count)]


@transaction.atomic
def create_run(
    *,
    template: WorkflowTemplate,
    organization,
    accounts: list[ConnectedAccount],
    user=None,
    trigger: str = "manual",
    variables: dict | None = None,
    scheduled_for=None,
    schedule=None,
    idempotency_key: str | None = None,
    membership_role: str | None = None,
) -> WorkflowRun:
    """Create a run plus its per-account jobs (no dispatch yet)."""
    if template.organization_id != organization.id:
        raise RunCreationError("Workflow does not belong to this organization.")
    if not template.can_run:
        raise RunCreationError("Workflow must be published before it can run.")

    runnable = [
        account for account in accounts
        if account.organization_id == organization.id
        and account.provider == template.provider
        and account.status == AccountStatus.ACTIVE
    ]
    if not runnable:
        raise RunCreationError(
            "No runnable accounts selected (accounts must be Active and match the workflow provider)."
        )

    requires_approval = template.requires_approval
    auto_approved = (
        requires_approval and membership_role and role_has_perm(membership_role, Perm.APPROVE_RUNS)
    )
    if scheduled_for is not None and timezone.is_naive(scheduled_for):
        raise RunCreationError("scheduled_for must be timezone-aware.")

    if requires_approval and not auto_approved:
        initial_status = RunStatus.WAITING_APPROVAL
    elif scheduled_for and scheduled_for > timezone.now():
        initial_status = RunStatus.SCHEDULED
    else:
        initial_status = RunStatus.QUEUED

    try:
        run = WorkflowRun.objects.create(
            organization=organization,
            template=template,
            version=template.current_version,
            trigger=trigger,
            status=initial_status,
            initiated_by=user,
            schedule=schedule,
            egress_profile=select_profile_for(organization, template.provider),
            idempotency_key=idempotency_key or new_idempotency_key(),
            variables=variables or {},
            scheduled_for=scheduled_for,
            jitter_seconds=template.jitter_seconds,
            total_jobs=len(runnable),
        )
    except IntegrityError as exc:
        raise RunCreationError("A run with this idempotency key already exists.") from exc

    job_status = JobStatus.SCHEDULED if initial_status == RunStatus.SCHEDULED else JobStatus.QUEUED
    delays = _job_delays(len(runnable), template.jitter_seconds)
    jobs = [
        AccountJob(
            run=run,
            organization=organization,
            account=account,
            status=job_status if initial_status != RunStatus.WAITING_APPROVAL else JobStatus.WAITING_APPROVAL,
            idempotency_key=f"{run.idempotency_key}:{account.id}",
            jitter_delay_seconds=delay,
        )
        for account, delay in zip(runnable, delays, strict=True)
    ]
    AccountJob.objects.bulk_create(jobs)

    record_audit(
        actor=user, organization=organization, action="run.created", target=run,
        metadata={
            "workflow": template.name, "version": run.version.number,
            "accounts": len(runnable), "trigger": trigger, "status": initial_status,
        },
    )

    if requires_approval:
        from apps.approvals.services import create_run_approval

        approval = create_run_approval(run, requested_by=user)
        if auto_approved:
            from apps.approvals.services import decide_approval

            decide_approval(
                approval, user, approved=True,
                reason="Auto-approved: initiator can approve runs.",
            )
    return run


def dispatch_run(run: WorkflowRun) -> int:
    """Enqueue Celery tasks for all pending jobs, honouring the run's Load
    Distribution Window and scheduled_for. Returns number of jobs enqueued."""
    from apps.runs.tasks import execute_account_job

    now = timezone.now()
    base_delay = max(0.0, (run.scheduled_for - now).total_seconds()) if run.scheduled_for else 0.0
    enqueued = 0
    jobs = run.jobs.filter(status__in=[JobStatus.QUEUED, JobStatus.SCHEDULED])
    for job in jobs:
        countdown = base_delay + job.jitter_delay_seconds
        execute_account_job.apply_async(args=[job.id], countdown=countdown)
        enqueued += 1
    if run.status == RunStatus.SCHEDULED and base_delay <= 0:
        run.status = RunStatus.QUEUED
        run.save(update_fields=["status", "updated_at"])
    return enqueued


def start_run(**kwargs) -> WorkflowRun:
    """create_run + dispatch (the everyday entry point)."""
    run = create_run(**kwargs)
    if run.status in (RunStatus.QUEUED, RunStatus.SCHEDULED):
        dispatch_run(run)
    return run


# ------------------------------------------------------------------ actions
class RunActionError(ValueError):
    pass


def pause_run(run: WorkflowRun, user) -> None:
    if run.status not in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.RETRYING, RunStatus.SCHEDULED):
        raise RunActionError("Only queued, scheduled, or running runs can be paused.")
    run.status = RunStatus.PAUSED
    run.save(update_fields=["status", "updated_at"])
    run.jobs.filter(status__in=[JobStatus.QUEUED, JobStatus.SCHEDULED, JobStatus.RETRYING]).update(
        status=JobStatus.PAUSED, updated_at=timezone.now()
    )
    # RUNNING jobs observe run.status between steps and pause themselves.
    record_audit(actor=user, organization=run.organization, action="run.paused", target=run)


def resume_run(run: WorkflowRun, user) -> None:
    if run.status != RunStatus.PAUSED:
        raise RunActionError("Only paused runs can be resumed.")
    run.status = RunStatus.QUEUED
    run.save(update_fields=["status", "updated_at"])
    resumed = run.jobs.filter(status=JobStatus.PAUSED).update(
        status=JobStatus.QUEUED, updated_at=timezone.now()
    )
    dispatch_run(run)
    record_audit(
        actor=user, organization=run.organization, action="run.resumed",
        target=run, metadata={"jobs_resumed": resumed},
    )


def cancel_run(run: WorkflowRun, user) -> None:
    if run.is_terminal:
        raise RunActionError("Run already finished.")
    run.status = RunStatus.CANCELLED
    run.finished_at = timezone.now()
    cancelled = run.jobs.exclude(status__in=TERMINAL_JOB_STATUSES).update(
        status=JobStatus.CANCELLED, finished_at=timezone.now(), updated_at=timezone.now()
    )
    run.cancelled_jobs = run.jobs.filter(status=JobStatus.CANCELLED).count()
    run.save(update_fields=["status", "finished_at", "cancelled_jobs", "updated_at"])
    record_audit(
        actor=user, organization=run.organization, action="run.cancelled",
        target=run, metadata={"jobs_cancelled": cancelled},
    )


def retry_run(run: WorkflowRun, user) -> int:
    """Re-queue failed jobs of a finished run (picks up where each job failed)."""
    if run.status not in (RunStatus.FAILED, RunStatus.COMPLETED, RunStatus.CANCELLED):
        raise RunActionError("Only finished runs can be retried.")
    failed_jobs = list(run.jobs.filter(status=JobStatus.FAILED))
    if not failed_jobs:
        raise RunActionError("No failed jobs to retry.")
    from apps.runs.tasks import execute_account_job

    run.status = RunStatus.RETRYING
    run.finished_at = None
    run.failed_jobs = 0
    run.error = ""
    run.save(update_fields=["status", "finished_at", "failed_jobs", "error", "updated_at"])
    for job in failed_jobs:
        job.status = JobStatus.RETRYING
        job.step_retries = 0
        job.error = ""
        job.finished_at = None
        job.save(update_fields=["status", "step_retries", "error", "finished_at", "updated_at"])
        execute_account_job.apply_async(args=[job.id])
    record_audit(
        actor=user, organization=run.organization, action="run.retried",
        target=run, metadata={"jobs": len(failed_jobs)},
    )
    return len(failed_jobs)


def clone_run(run: WorkflowRun, user, membership_role: str | None = None) -> WorkflowRun:
    accounts = list(
        ConnectedAccount.objects.filter(jobs__run=run).distinct()
    )
    new_run = start_run(
        template=run.template,
        organization=run.organization,
        accounts=accounts,
        user=user,
        trigger="manual",
        variables=run.variables,
        membership_role=membership_role,
    )
    record_audit(
        actor=user, organization=run.organization, action="run.cloned",
        target=new_run, metadata={"source_run": run.pk},
    )
    return new_run
