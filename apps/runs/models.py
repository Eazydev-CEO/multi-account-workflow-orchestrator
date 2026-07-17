import uuid

from django.conf import settings
from django.db import models

from apps.connected.models import ConnectedAccount
from apps.core.models import TimeStampedModel
from apps.egress.models import EgressProfile
from apps.orgs.models import Organization
from apps.workflows.models import WorkflowTemplate, WorkflowVersion


class RunStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    SCHEDULED = "scheduled", "Scheduled"
    RUNNING = "running", "Running"
    WAITING_APPROVAL = "waiting_approval", "Waiting for Approval"
    RETRYING = "retrying", "Retrying"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"
    PAUSED = "paused", "Paused"
    CANCELLED = "cancelled", "Cancelled"


TERMINAL_RUN_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
)


class JobStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    SCHEDULED = "scheduled", "Scheduled"
    RUNNING = "running", "Running"
    WAITING_APPROVAL = "waiting_approval", "Waiting for Approval"
    RETRYING = "retrying", "Retrying"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"
    PAUSED = "paused", "Paused"
    CANCELLED = "cancelled", "Cancelled"


TERMINAL_JOB_STATUSES = frozenset(
    {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}
)

# Job states from which a worker may (re)start execution.
RUNNABLE_JOB_STATUSES = frozenset(
    {JobStatus.QUEUED, JobStatus.SCHEDULED, JobStatus.RETRYING}
)


class StepStatus(models.TextChoices):
    RUNNING = "running", "Running"
    RETRYING = "retrying", "Retrying"
    WAITING_APPROVAL = "waiting_approval", "Waiting for Approval"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"
    SKIPPED = "skipped", "Skipped"


def new_idempotency_key() -> str:
    return uuid.uuid4().hex


class WorkflowRun(TimeStampedModel):
    """One triggered execution of a workflow version against 1..N accounts."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="runs")
    template = models.ForeignKey(WorkflowTemplate, on_delete=models.CASCADE, related_name="runs")
    version = models.ForeignKey(WorkflowVersion, on_delete=models.PROTECT, related_name="runs")
    trigger = models.CharField(max_length=16, default="manual")  # manual | scheduled | webhook
    status = models.CharField(
        max_length=24, choices=RunStatus.choices, default=RunStatus.QUEUED, db_index=True
    )
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="runs"
    )
    schedule = models.ForeignKey(
        "schedules.Schedule", on_delete=models.SET_NULL, null=True, blank=True, related_name="runs"
    )
    egress_profile = models.ForeignKey(
        EgressProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name="runs"
    )
    # Client-suppliable for API idempotency; always unique.
    idempotency_key = models.CharField(max_length=64, unique=True, default=new_idempotency_key)
    variables = models.JSONField(default=dict, blank=True)
    scheduled_for = models.DateTimeField(null=True, blank=True, db_index=True)
    jitter_seconds = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    total_jobs = models.PositiveIntegerField(default=0)
    completed_jobs = models.PositiveIntegerField(default=0)
    failed_jobs = models.PositiveIntegerField(default=0)
    cancelled_jobs = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["organization", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"Run #{self.pk} — {self.template.name}"

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_RUN_STATUSES

    @property
    def progress_percent(self) -> int:
        if not self.total_jobs:
            return 0
        done = self.completed_jobs + self.failed_jobs + self.cancelled_jobs
        return int(done * 100 / self.total_jobs)

    @property
    def success_rate(self) -> float:
        done = self.completed_jobs + self.failed_jobs
        return (self.completed_jobs / done * 100.0) if done else 0.0


class AccountJob(TimeStampedModel):
    """Execution of a run against one account. The unique (run, account)
    constraint is the database-level duplicate-execution guard; Redis
    concurrency slots guard cross-run conflicts on the same account."""

    run = models.ForeignKey(WorkflowRun, on_delete=models.CASCADE, related_name="jobs")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="jobs")
    account = models.ForeignKey(ConnectedAccount, on_delete=models.CASCADE, related_name="jobs")
    status = models.CharField(
        max_length=24, choices=JobStatus.choices, default=JobStatus.QUEUED, db_index=True
    )
    current_step_index = models.PositiveIntegerField(default=0)
    context = models.JSONField(default=dict, blank=True)
    # Job-level delivery attempts (stale recovery / worker loss), not step retries.
    attempt = models.PositiveSmallIntegerField(default=0)
    # Retry count for the step currently being executed.
    step_retries = models.PositiveSmallIntegerField(default=0)
    idempotency_key = models.CharField(max_length=100, unique=True)
    jitter_delay_seconds = models.FloatField(default=0.0)
    not_before = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["run", "account"], name="uniq_job_run_account"),
        ]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["status", "heartbeat_at"]),
        ]

    def __str__(self) -> str:
        return f"Job #{self.pk} ({self.account_id} in run {self.run_id})"

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_JOB_STATUSES


class StepExecution(TimeStampedModel):
    """Persistent record of one workflow step within a job (attempts collapse
    into this row; output is stored redacted)."""

    job = models.ForeignKey(AccountJob, on_delete=models.CASCADE, related_name="steps")
    step_index = models.PositiveIntegerField()
    step_id = models.CharField(max_length=64)
    step_type = models.CharField(max_length=32)
    name = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=24, choices=StepStatus.choices, default=StepStatus.RUNNING)
    attempts = models.PositiveSmallIntegerField(default=1)
    output = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=500, blank=True)
    idempotency_key = models.CharField(max_length=160, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["job_id", "step_index"]
        constraints = [
            models.UniqueConstraint(fields=["job", "step_index"], name="uniq_step_job_index"),
        ]

    def __str__(self) -> str:
        return f"{self.step_id} of job {self.job_id} [{self.status}]"
