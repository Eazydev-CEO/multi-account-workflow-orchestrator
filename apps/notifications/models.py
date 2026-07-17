from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel
from apps.orgs.models import Organization


class NotificationEvent(models.TextChoices):
    RUN_FAILED = "run_failed", "Workflow run failed"
    RUN_COMPLETED = "run_completed", "Workflow run completed"
    PROVIDER_FAILURE = "provider_failure", "Repeated provider failure"
    ACCOUNT_DISCONNECTED = "account_disconnected", "Account disconnected"
    APPROVAL_REQUESTED = "approval_requested", "Approval requested"
    APPROVAL_DECIDED = "approval_decided", "Approval decision"
    WORKER_OFFLINE = "worker_offline", "Worker offline"
    QUEUE_BACKLOG = "queue_backlog", "Queue backlog warning"
    WORKFLOW_STEP = "workflow_step", "Workflow step notification"


class Notification(TimeStampedModel):
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    event = models.CharField(max_length=32, choices=NotificationEvent.choices, db_index=True)
    level = models.CharField(max_length=12, default="info")  # info|success|warning|error
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    link = models.CharField(max_length=300, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "read_at"])]

    def __str__(self) -> str:
        return f"{self.event} → {self.user_id}: {self.title[:40]}"

    @property
    def is_read(self) -> bool:
        return self.read_at is not None


# Events a user can toggle email delivery for (in-app is always on).
EMAIL_PREF_EVENTS = [
    NotificationEvent.RUN_FAILED,
    NotificationEvent.PROVIDER_FAILURE,
    NotificationEvent.ACCOUNT_DISCONNECTED,
    NotificationEvent.APPROVAL_REQUESTED,
    NotificationEvent.APPROVAL_DECIDED,
    NotificationEvent.WORKER_OFFLINE,
    NotificationEvent.QUEUE_BACKLOG,
]


class NotificationPreference(TimeStampedModel):
    """Per-user email preferences. Defaults: everything on except run_completed."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preference"
    )
    email_enabled = models.BooleanField(default=True, help_text="Master switch for email notifications.")
    email_events = models.JSONField(default=list, blank=True)

    def __str__(self) -> str:
        return f"Prefs for {self.user_id}"

    @classmethod
    def for_user(cls, user) -> "NotificationPreference":
        pref, created = cls.objects.get_or_create(
            user=user, defaults={"email_events": [str(e) for e in EMAIL_PREF_EVENTS]}
        )
        return pref

    def wants_email(self, event: str) -> bool:
        return self.email_enabled and event in (self.email_events or [])
