"""Celery coordination layer around the AsyncIO engine."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.runs.models import (
    TERMINAL_JOB_STATUSES,
    TERMINAL_RUN_STATUSES,
    AccountJob,
    JobStatus,
    RunStatus,
    WorkflowRun,
)

logger = logging.getLogger("orchestrator.tasks")

MAX_JOB_ATTEMPTS = 5


@shared_task(bind=True, acks_late=True)
def execute_account_job(self, job_id: int):
    """Run one account job through the async engine. Requeue outcomes are
    delivered as fresh tasks with a countdown (keeps worker slots free)."""
    from apps.runs.engine import Outcome, run_job

    result = asyncio.run(run_job(job_id))
    if result.outcome == Outcome.REQUEUE:
        execute_account_job.apply_async(args=[job_id], countdown=max(1.0, result.delay))
        return {"job": job_id, "requeued_in": round(result.delay, 1), "reason": result.detail}
    return {"job": job_id, "outcome": result.outcome.value, "detail": result.detail}


def finalize_run(run_id: int) -> bool:
    """Recompute run counters; when every job is terminal, transition the run
    exactly once (guarded update) and fire notifications/webhooks/audit."""
    from django.db.models import Count

    run = WorkflowRun.objects.filter(pk=run_id).first()
    if run is None:
        return False

    # Single aggregate query — this runs after every job, so it must be cheap.
    grouped = dict(
        run.jobs.values_list("status").annotate(count=Count("id")).order_by()
    )
    counts = {
        JobStatus.COMPLETED: grouped.get(JobStatus.COMPLETED, 0),
        JobStatus.FAILED: grouped.get(JobStatus.FAILED, 0),
        JobStatus.CANCELLED: grouped.get(JobStatus.CANCELLED, 0),
    }
    pending = sum(
        count for status, count in grouped.items() if status not in TERMINAL_JOB_STATUSES
    )
    WorkflowRun.objects.filter(pk=run_id).update(
        completed_jobs=counts[JobStatus.COMPLETED],
        failed_jobs=counts[JobStatus.FAILED],
        cancelled_jobs=counts[JobStatus.CANCELLED],
        updated_at=timezone.now(),
    )
    if pending:
        return False

    if counts[JobStatus.FAILED]:
        final_status, error = RunStatus.FAILED, f"{counts[JobStatus.FAILED]} job(s) failed."
    elif counts[JobStatus.COMPLETED] == 0 and counts[JobStatus.CANCELLED]:
        final_status, error = RunStatus.CANCELLED, ""
    else:
        final_status, error = RunStatus.COMPLETED, ""

    with transaction.atomic():
        updated = (
            WorkflowRun.objects.filter(pk=run_id)
            .exclude(status__in=TERMINAL_RUN_STATUSES)
            .update(status=final_status, error=error, finished_at=timezone.now(), updated_at=timezone.now())
        )
    if not updated:
        return False  # another worker finalized concurrently

    run.refresh_from_db()
    from apps.audits.services import record_audit

    record_audit(
        actor=None, organization=run.organization, action=f"run.{final_status}",
        target=run,
        metadata={
            "workflow": run.template.name,
            "completed": run.completed_jobs,
            "failed": run.failed_jobs,
            "cancelled": run.cancelled_jobs,
        },
    )

    from apps.integrations.services import emit_event
    from apps.notifications.services import notify_run_finished

    notify_run_finished(run)
    event = "run.completed" if final_status == RunStatus.COMPLETED else "run.failed"
    if final_status in (RunStatus.COMPLETED, RunStatus.FAILED):
        emit_event(
            run.organization,
            event,
            {
                "run_id": run.pk,
                "workflow": run.template.name,
                "version": run.version.number,
                "status": final_status,
                "total_jobs": run.total_jobs,
                "completed_jobs": run.completed_jobs,
                "failed_jobs": run.failed_jobs,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            },
        )
    return True


@shared_task
def recover_stale_jobs():
    """Crash recovery (beat: every 60s).

    1. RUNNING jobs whose heartbeat went silent → retried (bounded attempts).
    2. QUEUED/RETRYING jobs untouched for far too long (lost broker delivery)
       → re-enqueued. Safe because _mark_running is atomic and provider steps
       are idempotent per step key.
    3. SCHEDULED runs whose time passed while the beat was down → dispatched.
    """
    now = timezone.now()
    stale_cutoff = now - timedelta(seconds=settings.JOB_STALE_AFTER_SECONDS)
    recovered = failed = redelivered = dispatched = 0

    stale = AccountJob.objects.filter(status=JobStatus.RUNNING, heartbeat_at__lt=stale_cutoff)
    for job in stale.select_related("run"):
        job.attempt += 1
        if job.attempt >= MAX_JOB_ATTEMPTS:
            job.status = JobStatus.FAILED
            job.error = "Worker lost repeatedly; giving up after max attempts."
            job.finished_at = now
            job.save(update_fields=["attempt", "status", "error", "finished_at", "updated_at"])
            finalize_run(job.run_id)
            failed += 1
        else:
            job.status = JobStatus.RETRYING
            job.heartbeat_at = None
            job.save(update_fields=["attempt", "status", "heartbeat_at", "updated_at"])
            execute_account_job.apply_async(args=[job.id])
            recovered += 1

    lost_cutoff = now - timedelta(seconds=max(settings.JOB_STALE_AFTER_SECONDS * 3, 300))
    lost = AccountJob.objects.filter(
        status__in=[JobStatus.QUEUED, JobStatus.RETRYING],
        updated_at__lt=lost_cutoff,
        run__status__in=[RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.RETRYING],
    )
    for job in lost:
        execute_account_job.apply_async(args=[job.id])
        job.save(update_fields=["updated_at"])  # bump so we don't redeliver every minute
        redelivered += 1

    due_runs = WorkflowRun.objects.filter(status=RunStatus.SCHEDULED, scheduled_for__lte=now)
    for run in due_runs:
        from apps.runs.services import dispatch_run

        dispatch_run(run)
        dispatched += 1

    summary = {
        "recovered": recovered, "failed": failed,
        "redelivered": redelivered, "dispatched_runs": dispatched,
    }
    if any(summary.values()):
        logger.info("recover_stale_jobs: %s", summary)
    return summary
