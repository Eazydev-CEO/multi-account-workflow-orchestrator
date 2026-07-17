"""Schedule dispatcher (beat: every 30s).

Row-level locking (select_for_update skip_locked) plus a Redis mutex per
schedule tick guarantee a schedule fires once even with multiple beat/worker
replicas racing.
"""
from __future__ import annotations

import logging

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from apps.core.redis import DistributedLock
from apps.runs.services import RunCreationError, start_run
from apps.schedules.models import Schedule, ScheduleKind

logger = logging.getLogger("orchestrator.schedules")


@shared_task
def dispatch_due_schedules():
    now = timezone.now()
    fired = skipped = 0
    due_ids = list(
        Schedule.objects.filter(enabled=True, next_run_at__lte=now).values_list("id", flat=True)[:200]
    )
    for schedule_id in due_ids:
        with DistributedLock(f"schedule:{schedule_id}", ttl=60) as acquired:
            if not acquired:
                continue
            with transaction.atomic():
                schedule = (
                    Schedule.objects.select_for_update(skip_locked=True)
                    .select_related("template", "organization")
                    .filter(pk=schedule_id, enabled=True, next_run_at__lte=now)
                    .first()
                )
                if schedule is None:
                    continue
                fire_time = schedule.next_run_at
                schedule.last_run_at = now
                schedule.next_run_at = schedule.compute_next_run(after=now)
                if schedule.kind == ScheduleKind.ONCE:
                    schedule.enabled = False
                schedule.save(
                    update_fields=["last_run_at", "next_run_at", "enabled", "updated_at"]
                )
            try:
                accounts = list(schedule.resolve_accounts())
                run = start_run(
                    template=schedule.template,
                    organization=schedule.organization,
                    accounts=accounts,
                    user=None,
                    trigger="scheduled",
                    variables=schedule.variables or {},
                    schedule=schedule,
                )
                fired += 1
                logger.info(
                    "Schedule %s fired run %s (planned %s)", schedule.pk, run.pk, fire_time
                )
                if schedule.last_error:
                    Schedule.objects.filter(pk=schedule.pk).update(last_error="")
            except RunCreationError as exc:
                skipped += 1
                Schedule.objects.filter(pk=schedule.pk).update(last_error=str(exc)[:300])
                logger.warning("Schedule %s skipped: %s", schedule.pk, exc)
    return {"fired": fired, "skipped": skipped}
