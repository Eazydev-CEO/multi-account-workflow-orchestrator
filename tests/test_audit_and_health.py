"""Audit immutability + health checks + provider health + notifications."""
import pytest
from django.core import mail

from apps.audits.models import AuditLog
from apps.audits.services import record_audit
from apps.core.health import check_database, check_redis, health_summary
from apps.providers.health import provider_health, record_provider_result

pytestmark = pytest.mark.django_db


# -------------------------------------------------------------------- audit
def test_audit_records_are_immutable(org_ctx):
    entry = record_audit(actor=org_ctx.owner, organization=org_ctx.org,
                         action="test.action", target=org_ctx.owner)
    entry.action = "tampered"
    with pytest.raises(PermissionError):
        entry.save()
    with pytest.raises(PermissionError):
        entry.delete()
    with pytest.raises(PermissionError):
        AuditLog.objects.filter(pk=entry.pk).update(action="tampered")
    with pytest.raises(PermissionError):
        AuditLog.objects.all().delete()
    entry.refresh_from_db()
    assert entry.action == "test.action"


def test_audit_survives_actor_deletion(org_ctx):
    entry = record_audit(actor=org_ctx.viewer, organization=org_ctx.org,
                         action="test.actor", target=org_ctx.viewer)
    email = org_ctx.viewer.email
    org_ctx.viewer.delete()
    entry.refresh_from_db()
    assert entry.actor is None
    assert entry.actor_label == email  # label persists


def test_account_lifecycle_produces_audit_trail(org_ctx):
    from apps.connected.services import connect_account, disconnect_account

    account, _, _ = connect_account(
        organization=org_ctx.org, user=org_ctx.admin, name="Audited",
        provider="demo", external_id="aud-1", credentials={"api_token": "t-123"},
    )
    disconnect_account(account, org_ctx.admin)
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert "account.connected" in actions
    assert "account.disconnected" in actions


# ------------------------------------------------------------------- health
def test_database_and_redis_checks():
    assert check_database() is True
    assert check_redis() is True
    summary = health_summary(include_workers=False)
    assert summary["db_ok"] and summary["redis_ok"]
    assert set(summary["queue_depths"].keys()) == {"default", "jobs", "webhooks"}


def test_provider_health_transitions(settings):
    assert provider_health("demo")["status"] == "unknown"  # no traffic yet
    record_provider_result("demo", ok=True)
    assert provider_health("demo")["status"] == "healthy"
    for _ in range(settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD):
        record_provider_result("demo", ok=False)
    health = provider_health("demo")
    assert health["status"] == "failing"
    assert health["circuit"] == "open"
    record_provider_result("demo", ok=True)
    assert provider_health("demo")["status"] == "healthy"


def test_health_snapshot_task(org_ctx):
    from apps.core.models import HealthSnapshot
    from apps.core.tasks import record_system_health

    record_system_health()
    snapshot = HealthSnapshot.objects.first()
    assert snapshot is not None
    assert snapshot.db_ok and snapshot.redis_ok


# ------------------------------------------------------------ notifications
@pytest.mark.django_db(transaction=True)
def test_run_failure_notifies_admins_with_email(org_ctx, account):
    import asyncio

    from apps.core.rbac import Role
    from apps.notifications.models import Notification
    from apps.runs.engine import run_job
    from apps.runs.services import create_run
    from tests.conftest import make_workflow

    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "type": "provider_action", "name": "fails",
         "config": {"action": "noop", "simulate": {"permanent_error": True}}},
    ])
    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.admin, membership_role=Role.ADMIN)
    asyncio.run(run_job(run.jobs.get().id))

    notified_ids = set(Notification.objects.filter(event="run_failed")
                       .values_list("user_id", flat=True))
    assert org_ctx.admin.id in notified_ids
    assert org_ctx.owner.id in notified_ids
    assert any("failed" in message.subject.lower() for message in mail.outbox)


def test_notification_preferences_control_email(org_ctx):
    from apps.notifications.models import NotificationPreference
    from apps.notifications.services import _deliver

    pref = NotificationPreference.for_user(org_ctx.viewer)
    pref.email_enabled = False
    pref.save()
    before = len(mail.outbox)
    _deliver([org_ctx.viewer], organization=org_ctx.org, event="run_failed",
             title="No email please")
    assert len(mail.outbox) == before  # in-app only
    assert org_ctx.viewer.notifications.filter(title="No email please").exists()


def test_queue_backlog_notification_dedupes(org_ctx):
    from apps.notifications.models import Notification
    from apps.notifications.services import notify_queue_backlog_if_needed

    notify_queue_backlog_if_needed(10_000)
    first = Notification.objects.filter(event="queue_backlog").count()
    assert first >= 1
    notify_queue_backlog_if_needed(10_000)  # deduped within window
    assert Notification.objects.filter(event="queue_backlog").count() == first
