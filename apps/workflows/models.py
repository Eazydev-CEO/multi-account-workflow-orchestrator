import hashlib
import json
import secrets

from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel
from apps.orgs.models import Organization


class WorkflowStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    PUBLISHED = "published", "Published"
    PAUSED = "paused", "Paused"
    ARCHIVED = "archived", "Archived"


class TriggerType(models.TextChoices):
    MANUAL = "manual", "Manual"
    SCHEDULED = "scheduled", "Scheduled"
    WEBHOOK = "webhook", "Event / Webhook"


def _trigger_token() -> str:
    return secrets.token_urlsafe(32)


class WorkflowTemplate(TimeStampedModel):
    """Editable workflow template. Publishing snapshots the draft definition
    into an immutable WorkflowVersion; runs always execute a version."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="workflows")
    name = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    provider = models.CharField(max_length=64, db_index=True, help_text="Compatible provider key.")
    trigger_type = models.CharField(max_length=16, choices=TriggerType.choices, default=TriggerType.MANUAL)
    status = models.CharField(
        max_length=16, choices=WorkflowStatus.choices, default=WorkflowStatus.DRAFT, db_index=True
    )
    requires_approval = models.BooleanField(
        default=False, help_text="Runs pause for Admin/Owner approval before executing."
    )
    # Retry policy for provider steps.
    max_retries = models.PositiveSmallIntegerField(default=3)
    backoff_base_seconds = models.FloatField(default=2.0)
    backoff_max_seconds = models.FloatField(default=300.0)
    # Concurrency management.
    per_account_concurrency = models.PositiveSmallIntegerField(
        default=1, help_text="Max simultaneous jobs per account for this workflow (1 = serialized)."
    )
    global_concurrency = models.PositiveSmallIntegerField(
        default=10, help_text="Max simultaneous jobs across all accounts for this workflow."
    )
    # Safe workload smoothing ONLY (UI label: Load Distribution Window): job
    # starts are spread across this many seconds to avoid internal spikes.
    jitter_seconds = models.PositiveIntegerField(
        default=0, help_text="Load Distribution Window in seconds (0 = start immediately)."
    )
    draft_definition = models.JSONField(default=dict, blank=True)
    current_version = models.ForeignKey(
        "workflows.WorkflowVersion", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    trigger_token = models.CharField(max_length=64, default=_trigger_token, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="uniq_workflow_org_name")
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def can_run(self) -> bool:
        return self.status == WorkflowStatus.PUBLISHED and self.current_version_id is not None

    @property
    def is_editable(self) -> bool:
        return self.status != WorkflowStatus.ARCHIVED


class WorkflowVersion(TimeStampedModel):
    """Immutable snapshot of a workflow definition. Any UPDATE is refused at
    the model layer; corrections require publishing a new version."""

    template = models.ForeignKey(WorkflowTemplate, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    definition = models.JSONField()
    checksum = models.CharField(max_length=64, editable=False)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    published_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["template", "number"], name="uniq_version_template_number")
        ]

    def __str__(self) -> str:
        return f"{self.template.name} v{self.number}"

    @staticmethod
    def compute_checksum(definition: dict) -> str:
        canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("WorkflowVersion is immutable once published.")
        self.checksum = self.compute_checksum(self.definition)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("WorkflowVersion records cannot be deleted; archive the template instead.")

    @property
    def steps(self) -> list[dict]:
        return self.definition.get("steps", [])

    @property
    def variables(self) -> dict:
        return self.definition.get("variables", {})
