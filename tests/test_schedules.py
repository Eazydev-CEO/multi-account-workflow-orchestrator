"""Schedules: next-run computation, dispatch, jitter distribution, preview."""
from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone
from freezegun import freeze_time

from apps.core.rbac import Role
from apps.runs.models import RunStatus, WorkflowRun
from apps.runs.services import _job_delays
from apps.schedules.models import Schedule, ScheduleKind
from apps.schedules.tasks import dispatch_due_schedules
from tests.conftest import make_account, make_workflow

pytestmark = pytest.mark.django_db


def make_schedule(org_ctx, workflow, accounts, **overrides):
    fields = dict(
        organization=org_ctx.org, template=workflow, name="Test schedule",
        kind=ScheduleKind.INTERVAL, every_seconds=3600, created_by=org_ctx.admin,
    )
    fields.update(overrides)
    schedule = Schedule.objects.create(**fields)
    schedule.target_accounts.set(accounts)
    schedule.next_run_at = schedule.compute_next_run()
    schedule.save()
    return schedule


@freeze_time("2026-07-01 12:00:00")
def test_compute_next_run_once():
    schedule = Schedule(kind=ScheduleKind.ONCE, run_at=timezone.now() + timedelta(hours=2))
    assert schedule.compute_next_run() == timezone.now() + timedelta(hours=2)
    past = Schedule(kind=ScheduleKind.ONCE, run_at=timezone.now() - timedelta(hours=1))
    assert past.compute_next_run() is None


@freeze_time("2026-07-01 12:00:00")
def test_compute_next_run_interval():
    schedule = Schedule(kind=ScheduleKind.INTERVAL, every_seconds=1800)
    assert schedule.compute_next_run() == timezone.now() + timedelta(seconds=1800)
    schedule.last_run_at = timezone.now() - timedelta(seconds=600)
    assert schedule.compute_next_run() == timezone.now() + timedelta(seconds=1200)


@freeze_time("2026-07-01 12:00:00")  # a Wednesday
def test_compute_next_run_cron_with_timezone():
    schedule = Schedule(kind=ScheduleKind.CRON, cron_expr="0 9 * * 1-5",
                        timezone_name="Africa/Lagos")
    nxt = schedule.compute_next_run()
    # 09:00 Lagos (UTC+1) on Thursday = 08:00 UTC
    assert nxt == datetime(2026, 7, 2, 8, 0, tzinfo=UTC)


def test_invalid_cron_returns_none():
    schedule = Schedule(kind=ScheduleKind.CRON, cron_expr="not a cron")
    assert schedule.compute_next_run() is None


@freeze_time("2026-07-01 12:00:00")
def test_preview_occurrences_progression():
    schedule = Schedule(kind=ScheduleKind.INTERVAL, every_seconds=600)
    occurrences = schedule.preview_occurrences(count=3)
    assert len(occurrences) == 3
    assert occurrences[1] - occurrences[0] == timedelta(seconds=600)


def test_dispatch_due_schedule_fires_and_advances(org_ctx, workflow):
    account = make_account(org_ctx.org, name="Sched target")
    schedule = make_schedule(org_ctx, workflow, [account])
    Schedule.objects.filter(pk=schedule.pk).update(next_run_at=timezone.now() - timedelta(seconds=5))

    summary = dispatch_due_schedules()
    assert summary["fired"] == 1
    schedule.refresh_from_db()
    assert schedule.last_run_at is not None
    assert schedule.next_run_at > timezone.now()
    run = WorkflowRun.objects.get(schedule=schedule)
    assert run.trigger == "scheduled"
    # eager celery executed it inline
    assert run.status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.COMPLETED)

    # not due again immediately
    assert dispatch_due_schedules()["fired"] == 0


def test_once_schedule_disables_after_firing(org_ctx, workflow):
    account = make_account(org_ctx.org, name="Once target")
    schedule = make_schedule(
        org_ctx, workflow, [account],
        kind=ScheduleKind.ONCE, every_seconds=None,
        run_at=timezone.now() + timedelta(seconds=1),
    )
    Schedule.objects.filter(pk=schedule.pk).update(next_run_at=timezone.now() - timedelta(seconds=1))
    dispatch_due_schedules()
    schedule.refresh_from_db()
    assert not schedule.enabled


def test_schedule_skips_but_records_error_when_no_runnable_accounts(org_ctx, workflow):
    paused = make_account(org_ctx.org, name="Paused target", status="paused")
    schedule = make_schedule(org_ctx, workflow, [paused])
    Schedule.objects.filter(pk=schedule.pk).update(next_run_at=timezone.now() - timedelta(seconds=5))
    summary = dispatch_due_schedules()
    assert summary["skipped"] == 1
    schedule.refresh_from_db()
    assert schedule.last_error


def test_jitter_delays_spread_within_window():
    delays = _job_delays(50, jitter_seconds=100)
    assert len(delays) == 50
    assert all(0 <= delay <= 100.001 for delay in delays)
    # spread, not clustered at zero: average should sit near the middle
    average = sum(delays) / len(delays)
    assert 20 < average < 80
    # deterministic even spacing component keeps starts ordered
    assert delays == sorted(delays)


def test_zero_jitter_means_immediate():
    assert _job_delays(5, jitter_seconds=0) == [0.0] * 5


def test_run_records_jitter_window(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, jitter_seconds=90)
    from apps.runs.services import create_run

    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.admin, membership_role=Role.ADMIN)
    assert run.jitter_seconds == 90
    job = run.jobs.get()
    assert 0 <= job.jitter_delay_seconds <= 90
