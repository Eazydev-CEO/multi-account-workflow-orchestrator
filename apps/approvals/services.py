"""Approval flow.

Run approvals gate a whole run before any job starts. Step approvals pause one
job at an approval checkpoint. Approving resumes execution automatically;
rejecting fails the gated work with a recorded reason. Every decision writes
an audit record and notifies the relevant users.
"""
from __future__ import annotations

from django.utils import timezone

from apps.approvals.models import ApprovalKind, ApprovalRequest, ApprovalStatus
from apps.audits.services import record_audit
from apps.runs.models import AccountJob, JobStatus, RunStatus


class ApprovalError(ValueError):
    pass


def create_run_approval(run, requested_by=None) -> ApprovalRequest:
    approval = ApprovalRequest.objects.filter(
        run=run, kind=ApprovalKind.RUN, status=ApprovalStatus.PENDING
    ).first()
    if approval:
        return approval
    approval = ApprovalRequest.objects.create(
        organization=run.organization,
        kind=ApprovalKind.RUN,
        run=run,
        message=f"Approve run of '{run.template.name}' across {run.total_jobs} account(s).",
        requested_by=requested_by,
    )
    from apps.notifications.services import notify_approval_requested

    notify_approval_requested(approval)
    record_audit(
        actor=requested_by, organization=run.organization,
        action="approval.requested", target=approval,
        metadata={"kind": "run", "run": run.pk},
    )
    return approval


def create_step_approval(job: AccountJob, step: dict, step_index: int) -> ApprovalRequest:
    approval = ApprovalRequest.objects.filter(
        job=job, step_index=step_index, kind=ApprovalKind.STEP, status=ApprovalStatus.PENDING
    ).first()
    if approval:
        return approval
    message = (step.get("config") or {}).get("message") or f"Approve step '{step.get('name', '')}'."
    approval = ApprovalRequest.objects.create(
        organization=job.organization,
        kind=ApprovalKind.STEP,
        run=job.run,
        job=job,
        step_index=step_index,
        step_id=step.get("id", ""),
        message=message[:300],
        requested_by=job.run.initiated_by,
    )
    if job.run.status != RunStatus.WAITING_APPROVAL:
        job.run.status = RunStatus.WAITING_APPROVAL
        job.run.save(update_fields=["status", "updated_at"])
    from apps.notifications.services import notify_approval_requested

    notify_approval_requested(approval)
    record_audit(
        actor=None, organization=job.organization,
        action="approval.requested", target=approval,
        metadata={"kind": "step", "run": job.run_id, "job": job.pk, "step": approval.step_id},
    )
    return approval


def decide_approval(
    approval: ApprovalRequest, user, *, approved: bool, reason: str = "", request_changes: bool = False
) -> ApprovalRequest:
    if not approval.is_pending:
        raise ApprovalError("This approval has already been decided.")
    if not approved and not request_changes and not reason.strip():
        raise ApprovalError("A reason is required when rejecting.")

    if request_changes:
        approval.status = ApprovalStatus.CHANGES_REQUESTED
    else:
        approval.status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
    approval.decided_by = user
    approval.decided_at = timezone.now()
    approval.reason = reason[:500]
    approval.save(update_fields=["status", "decided_by", "decided_at", "reason", "updated_at"])

    record_audit(
        actor=user, organization=approval.organization,
        action=f"approval.{approval.status}", target=approval,
        metadata={"kind": approval.kind, "run": approval.run_id, "reason": reason[:200]},
    )
    from apps.notifications.services import notify_approval_decided

    notify_approval_decided(approval)

    if approval.status == ApprovalStatus.APPROVED:
        _resume_after_approval(approval)
    elif approval.status == ApprovalStatus.REJECTED:
        _reject_gated_work(approval)
    # CHANGES_REQUESTED leaves the run/job waiting; a new decision can follow
    # once the requester adjusts and re-submits (rejecting stale approvals).
    return approval


def _resume_after_approval(approval: ApprovalRequest) -> None:
    from apps.runs.services import dispatch_run
    from apps.runs.tasks import execute_account_job

    run = approval.run
    if approval.kind == ApprovalKind.RUN:
        if run.status == RunStatus.WAITING_APPROVAL:
            now = timezone.now()
            new_status = (
                RunStatus.SCHEDULED
                if run.scheduled_for and run.scheduled_for > now
                else RunStatus.QUEUED
            )
            run.status = new_status
            run.save(update_fields=["status", "updated_at"])
            run.jobs.filter(status=JobStatus.WAITING_APPROVAL).update(
                status=JobStatus.SCHEDULED if new_status == RunStatus.SCHEDULED else JobStatus.QUEUED,
                updated_at=now,
            )
            dispatch_run(run)
    else:
        job = approval.job
        if job and job.status == JobStatus.WAITING_APPROVAL:
            # Advance past the approval checkpoint and continue.
            job.status = JobStatus.QUEUED
            job.current_step_index = (approval.step_index or 0) + 1
            job.save(update_fields=["status", "current_step_index", "updated_at"])
            job.steps.filter(step_index=approval.step_index).update(status="completed")
            # Reflect run state BEFORE re-enqueueing (the task may start —
            # or, in eager mode, complete — immediately).
            if run.status == RunStatus.WAITING_APPROVAL:
                still_waiting = run.jobs.filter(status=JobStatus.WAITING_APPROVAL).exists()
                if not still_waiting:
                    run.status = RunStatus.RUNNING
                    run.save(update_fields=["status", "updated_at"])
            execute_account_job.apply_async(args=[job.id])


def _reject_gated_work(approval: ApprovalRequest) -> None:
    from apps.runs.tasks import finalize_run

    now = timezone.now()
    reason = f"Rejected: {approval.reason}"
    if approval.kind == ApprovalKind.RUN:
        run = approval.run
        run.status = RunStatus.FAILED
        run.error = reason[:500]
        run.finished_at = now
        run.save(update_fields=["status", "error", "finished_at", "updated_at"])
        run.jobs.filter(status=JobStatus.WAITING_APPROVAL).update(
            status=JobStatus.CANCELLED, error=reason[:500], finished_at=now, updated_at=now
        )
        finalize_run(run.pk)
    else:
        job = approval.job
        if job and job.status == JobStatus.WAITING_APPROVAL:
            job.status = JobStatus.FAILED
            job.error = reason[:500]
            job.finished_at = now
            job.save(update_fields=["status", "error", "finished_at", "updated_at"])
            job.steps.filter(step_index=approval.step_index).update(status="failed", error=reason[:500])
            finalize_run(job.run_id)
