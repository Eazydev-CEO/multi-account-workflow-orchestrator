"""Notification fanout: in-app records always; email according to per-user
preferences. Noisy platform events (worker offline, backlog) are deduplicated
via short-lived Redis keys."""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail

from apps.core.rbac import Perm, role_has_perm
from apps.core.redis import get_redis
from apps.notifications.models import Notification, NotificationEvent, NotificationPreference
from apps.orgs.models import Membership

logger = logging.getLogger("orchestrator.notifications")


def _deliver(users, *, organization, event: str, title: str, body: str = "",
             link: str = "", level: str = "info") -> int:
    delivered = 0
    seen: set[int] = set()
    for user in users:
        if user is None or user.pk in seen:
            continue
        seen.add(user.pk)
        Notification.objects.create(
            organization=organization, user=user, event=event,
            level=level, title=title[:200], body=body, link=link[:300],
        )
        delivered += 1
        pref = NotificationPreference.for_user(user)
        if pref.wants_email(event):
            try:
                send_mail(
                    subject=f"[Orchestrator] {title[:160]}",
                    message=body or title,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[user.email],
                    fail_silently=True,
                )
            except Exception:  # email must never break the pipeline
                logger.exception("Email delivery failed for %s", user.pk)
    return delivered


def _org_members_with(organization, perm: str):
    memberships = Membership.objects.filter(organization=organization).select_related("user")
    return [m.user for m in memberships if role_has_perm(m.role, perm)]


def _dedupe(key: str, ttl: int) -> bool:
    """True if this event should fire (first occurrence within ttl)."""
    return bool(get_redis().set(f"notifydedupe:{key}", "1", nx=True, ex=ttl))


# ------------------------------------------------------------------ events
def notify_run_finished(run) -> None:
    from apps.runs.models import RunStatus

    link = f"/runs/{run.pk}/"
    if run.status == RunStatus.FAILED:
        recipients = set(_org_members_with(run.organization, Perm.APPROVE_RUNS))
        if run.initiated_by:
            recipients.add(run.initiated_by)
        _deliver(
            recipients, organization=run.organization,
            event=NotificationEvent.RUN_FAILED, level="error",
            title=f"Run #{run.pk} failed — {run.template.name}",
            body=f"{run.failed_jobs} of {run.total_jobs} job(s) failed. {run.error}".strip(),
            link=link,
        )
        # Repeated provider failure signal (dedupe 15 min per org+provider).
        if run.failed_jobs >= max(3, run.total_jobs // 2) and _dedupe(
            f"providerfail:{run.organization_id}:{run.template.provider}", 900
        ):
            _deliver(
                _org_members_with(run.organization, Perm.MANAGE_ACCOUNTS),
                organization=run.organization,
                event=NotificationEvent.PROVIDER_FAILURE, level="warning",
                title=f"Repeated failures on provider '{run.template.provider}'",
                body=f"Run #{run.pk} of '{run.template.name}' had {run.failed_jobs} failed job(s). "
                     "Check provider health and account credentials.",
                link="/providers/",
            )
    elif run.initiated_by:
        _deliver(
            [run.initiated_by], organization=run.organization,
            event=NotificationEvent.RUN_COMPLETED, level="success",
            title=f"Run #{run.pk} completed — {run.template.name}",
            body=f"{run.completed_jobs}/{run.total_jobs} job(s) completed.",
            link=link,
        )


def notify_approval_requested(approval) -> None:
    _deliver(
        _org_members_with(approval.organization, Perm.APPROVE_RUNS),
        organization=approval.organization,
        event=NotificationEvent.APPROVAL_REQUESTED, level="warning",
        title=f"Approval requested — {approval.run.template.name}",
        body=approval.message,
        link="/approvals/",
    )


def notify_approval_decided(approval) -> None:
    target = approval.requested_by or approval.run.initiated_by
    if target is None:
        return
    _deliver(
        [target], organization=approval.organization,
        event=NotificationEvent.APPROVAL_DECIDED,
        level="success" if approval.status == "approved" else "warning",
        title=f"Approval {approval.status.replace('_', ' ')} — {approval.run.template.name}",
        body=approval.reason or approval.message,
        link=f"/runs/{approval.run_id}/",
    )


def notify_account_disconnected(account) -> None:
    _deliver(
        _org_members_with(account.organization, Perm.MANAGE_ACCOUNTS),
        organization=account.organization,
        event=NotificationEvent.ACCOUNT_DISCONNECTED, level="warning",
        title=f"Account disconnected — {account.name}",
        body=f"Provider '{account.provider}' account '{account.external_id}' was disconnected.",
        link=f"/accounts/{account.pk}/",
    )


def notify_workflow_step(job, *, title: str, body: str, level: str = "info") -> None:
    recipients = [job.run.initiated_by] if job.run.initiated_by else _org_members_with(
        job.organization, Perm.APPROVE_RUNS
    )
    _deliver(
        recipients, organization=job.organization,
        event=NotificationEvent.WORKFLOW_STEP, level=level,
        title=title, body=body, link=f"/runs/{job.run_id}/jobs/{job.pk}/",
    )


def notify_worker_offline() -> None:
    if not _dedupe("worker_offline", 1800):
        return
    from apps.orgs.models import Organization

    for org in Organization.objects.filter(is_active=True):
        _deliver(
            _org_members_with(org, Perm.MANAGE_ORG),
            organization=org,
            event=NotificationEvent.WORKER_OFFLINE, level="error",
            title="No workers online",
            body="No Celery workers are responding. Queued jobs will not execute until a worker returns.",
            link="/system/health/",
        )


QUEUE_BACKLOG_THRESHOLD = 500


def notify_queue_backlog_if_needed(queue_depth: int) -> None:
    if queue_depth < QUEUE_BACKLOG_THRESHOLD or not _dedupe("queue_backlog", 1800):
        return
    from apps.orgs.models import Organization

    for org in Organization.objects.filter(is_active=True):
        _deliver(
            _org_members_with(org, Perm.MANAGE_ORG),
            organization=org,
            event=NotificationEvent.QUEUE_BACKLOG, level="warning",
            title=f"Queue backlog: {queue_depth} pending tasks",
            body="The job queue is building up. Consider adding workers or reviewing stuck runs.",
            link="/system/health/",
        )
