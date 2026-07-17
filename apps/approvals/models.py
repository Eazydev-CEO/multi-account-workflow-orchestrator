from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel
from apps.orgs.models import Organization
from apps.runs.models import AccountJob, WorkflowRun


class ApprovalStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    CHANGES_REQUESTED = "changes_requested", "Changes Requested"


class ApprovalKind(models.TextChoices):
    RUN = "run", "Run approval"
    STEP = "step", "Step checkpoint"


class ApprovalRequest(TimeStampedModel):
    """Approval gate for a whole run (pre-execution) or a single step
    checkpoint inside one job. Every decision is audited."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="approvals")
    kind = models.CharField(max_length=8, choices=ApprovalKind.choices)
    run = models.ForeignKey(WorkflowRun, on_delete=models.CASCADE, related_name="approvals")
    job = models.ForeignKey(
        AccountJob, on_delete=models.CASCADE, null=True, blank=True, related_name="approvals"
    )
    step_index = models.PositiveIntegerField(null=True, blank=True)
    step_id = models.CharField(max_length=64, blank=True)
    message = models.CharField(max_length=300, blank=True)
    status = models.CharField(
        max_length=24, choices=ApprovalStatus.choices, default=ApprovalStatus.PENDING, db_index=True
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approval_requests",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approval_decisions",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status"])]

    def __str__(self) -> str:
        scope = (
            f"job {self.job_id} step {self.step_id}"
            if self.kind == ApprovalKind.STEP
            else f"run {self.run_id}"
        )
        return f"Approval[{self.status}] {scope}"

    @property
    def is_pending(self) -> bool:
        return self.status == ApprovalStatus.PENDING
