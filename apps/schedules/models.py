from datetime import timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.connected.models import AccountGroup, ConnectedAccount
from apps.core.models import TimeStampedModel
from apps.orgs.models import Organization
from apps.workflows.models import WorkflowTemplate


class ScheduleKind(models.TextChoices):
    ONCE = "once", "One-time"
    INTERVAL = "interval", "Recurring interval"
    CRON = "cron", "Cron expression"


class Schedule(TimeStampedModel):
    """Time-based trigger for a workflow.

    Jitter (Load Distribution Window) spreads job starts across a window after
    the fire time so large fleets ramp smoothly instead of spiking — workload
    smoothing for our own infrastructure and provider quotas, nothing else.
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="schedules")
    template = models.ForeignKey(WorkflowTemplate, on_delete=models.CASCADE, related_name="schedules")
    name = models.CharField(max_length=140)
    kind = models.CharField(max_length=12, choices=ScheduleKind.choices, default=ScheduleKind.ONCE)
    run_at = models.DateTimeField(null=True, blank=True, help_text="For one-time schedules.")
    every_seconds = models.PositiveIntegerField(
        null=True, blank=True, help_text="For interval schedules (minimum 60)."
    )
    cron_expr = models.CharField(max_length=120, blank=True, help_text='e.g. "0 9 * * 1-5"')
    timezone_name = models.CharField(max_length=64, default="UTC")
    jitter_override_seconds = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Optional Load Distribution Window override (defaults to the workflow's).",
    )
    target_group = models.ForeignKey(
        AccountGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="schedules"
    )
    target_accounts = models.ManyToManyField(ConnectedAccount, blank=True, related_name="schedules")
    variables = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)
    next_run_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["next_run_at", "name"]

    def __str__(self) -> str:
        return self.name

    # ------------------------------------------------------------- targeting
    def resolve_accounts(self):
        if self.target_group_id:
            return self.target_group.resolve_accounts()
        return self.target_accounts.all()

    @property
    def effective_jitter_seconds(self) -> int:
        if self.jitter_override_seconds is not None:
            return self.jitter_override_seconds
        return self.template.jitter_seconds

    # ------------------------------------------------------------- timing
    def tzinfo(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone_name or "UTC")
        except Exception:
            return ZoneInfo("UTC")

    def compute_next_run(self, after=None):
        """Next fire time strictly after *after* (default now), or None."""
        after = after or timezone.now()
        if self.kind == ScheduleKind.ONCE:
            if self.run_at and self.run_at > after and self.last_run_at is None:
                return self.run_at
            return None
        if self.kind == ScheduleKind.INTERVAL:
            if not self.every_seconds:
                return None
            base = self.last_run_at or after
            step = max(60, self.every_seconds)
            candidate = base + timedelta(seconds=step)
            return candidate if candidate > after else after + timedelta(seconds=step)
        if self.kind == ScheduleKind.CRON:
            if not self.cron_expr:
                return None
            local = after.astimezone(self.tzinfo())
            try:
                nxt = croniter(self.cron_expr, local).get_next(ret_type=type(local))
            except (ValueError, KeyError):
                return None
            return nxt.astimezone(ZoneInfo("UTC"))
        return None

    def preview_occurrences(self, count: int = 5) -> list:
        """Upcoming fire times (used by the schedule preview before activation)."""
        occurrences = []
        cursor = timezone.now()
        for _ in range(count):
            saved_last = self.last_run_at
            if occurrences:
                # simulate progression for interval schedules
                self.last_run_at = occurrences[-1]
            nxt = self.compute_next_run(after=cursor)
            self.last_run_at = saved_last
            if nxt is None:
                break
            occurrences.append(nxt)
            cursor = nxt
            if self.kind == ScheduleKind.ONCE:
                break
        return occurrences
