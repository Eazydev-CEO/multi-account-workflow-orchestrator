"""Worker-loss recovery: stale heartbeats, lost deliveries, missed schedules."""
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.core.rbac import Role
from apps.runs.models import JobStatus, RunStatus
from apps.runs.services import create_run
from apps.runs.tasks import MAX_JOB_ATTEMPTS, recover_stale_jobs

pytestmark = pytest.mark.django_db(transaction=True)


def _stale_running_job(org_ctx, workflow, account, minutes=10, attempt=0):
    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.admin, membership_role=Role.ADMIN)
    job = run.jobs.get()
    stale_time = timezone.now() - timedelta(minutes=minutes)
    run.status = RunStatus.RUNNING
    run.save(update_fields=["status"])
    job.status = JobStatus.RUNNING
    job.heartbeat_at = stale_time
    job.attempt = attempt
    job.save(update_fields=["status", "heartbeat_at", "attempt"])
    return run, job


def test_stale_running_job_is_requeued(org_ctx, workflow, account, settings):
    run, job = _stale_running_job(org_ctx, workflow, account)
    summary = recover_stale_jobs()
    assert summary["recovered"] == 1
    job.refresh_from_db()
    # Celery runs eagerly in tests, so the re-enqueued task already executed
    # the recovered job to completion; attempt reflects the recovery cycle.
    assert job.attempt == 1
    assert job.status == JobStatus.COMPLETED
    run.refresh_from_db()
    assert run.status == RunStatus.COMPLETED


def test_stale_job_gives_up_after_max_attempts(org_ctx, workflow, account):
    run, job = _stale_running_job(org_ctx, workflow, account, attempt=MAX_JOB_ATTEMPTS - 1)
    summary = recover_stale_jobs()
    assert summary["failed"] == 1
    job.refresh_from_db()
    run.refresh_from_db()
    assert job.status == JobStatus.FAILED
    assert run.status == RunStatus.FAILED


def test_healthy_running_job_untouched(org_ctx, workflow, account):
    run, job = _stale_running_job(org_ctx, workflow, account, minutes=0)
    job.heartbeat_at = timezone.now()
    job.save(update_fields=["heartbeat_at"])
    summary = recover_stale_jobs()
    assert summary["recovered"] == 0
    job.refresh_from_db()
    assert job.status == JobStatus.RUNNING


def test_lost_queued_job_redelivered(org_ctx, workflow, account, settings):
    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.admin, membership_role=Role.ADMIN)
    job = run.jobs.get()
    long_ago = timezone.now() - timedelta(hours=2)
    run.jobs.update(updated_at=long_ago)
    type(run).objects.filter(pk=run.pk).update(status=RunStatus.QUEUED)
    summary = recover_stale_jobs()
    # eager celery: the redelivered task executed inline and finished the job
    assert summary["redelivered"] == 1
    job.refresh_from_db()
    assert job.status == JobStatus.COMPLETED


def test_missed_scheduled_run_dispatched(org_ctx, workflow, account):
    run = create_run(
        template=workflow, organization=org_ctx.org, accounts=[account],
        user=org_ctx.admin, membership_role=Role.ADMIN,
        scheduled_for=timezone.now() + timedelta(minutes=5),
    )
    assert run.status == RunStatus.SCHEDULED
    # time passes; the dispatch beat was down at the scheduled moment
    type(run).objects.filter(pk=run.pk).update(scheduled_for=timezone.now() - timedelta(minutes=1))
    summary = recover_stale_jobs()
    assert summary["dispatched_runs"] == 1
    run.refresh_from_db()
    assert run.status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.COMPLETED)
