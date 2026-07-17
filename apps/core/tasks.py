"""Platform-level periodic tasks."""
from celery import shared_task


@shared_task
def record_system_health():
    """Record a HealthSnapshot row (beat: every 60s) and prune old rows."""
    from apps.core.health import health_summary
    from apps.core.models import HealthSnapshot
    from apps.runs.models import AccountJob, JobStatus

    summary = health_summary(include_workers=True)
    running = AccountJob.objects.filter(status=JobStatus.RUNNING).count()
    HealthSnapshot.objects.create(
        db_ok=summary["db_ok"],
        redis_ok=summary["redis_ok"],
        workers_online=summary.get("workers_online", 0),
        queue_depth=summary["queue_depth"],
        queue_depths=summary["queue_depths"],
        running_jobs=running,
    )
    # Keep roughly 24h of minute-level snapshots.
    stale_ids = HealthSnapshot.objects.order_by("-taken_at").values_list("id", flat=True)[1500:]
    if stale_ids:
        HealthSnapshot.objects.filter(id__in=list(stale_ids)).delete()

    # Queue-backlog notification for org owners/admins is handled by the
    # notifications app so thresholds live in one place.
    from apps.notifications.services import notify_queue_backlog_if_needed

    notify_queue_backlog_if_needed(summary["queue_depth"])
    return summary
