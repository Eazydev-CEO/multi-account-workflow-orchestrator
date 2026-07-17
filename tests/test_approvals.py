"""Approval flow: run gates, step checkpoints, decisions, resume, audit."""
import asyncio

import pytest

from apps.approvals.models import ApprovalKind, ApprovalRequest, ApprovalStatus
from apps.approvals.services import ApprovalError, decide_approval
from apps.audits.models import AuditLog
from apps.core.rbac import Role
from apps.runs.engine import run_job
from apps.runs.models import JobStatus, RunStatus
from apps.runs.services import create_run
from tests.conftest import make_workflow

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def gated_workflow(org_ctx):
    return make_workflow(org_ctx.org, org_ctx.admin, requires_approval=True)


def submit_as_operator(org_ctx, workflow, account):
    return create_run(
        template=workflow, organization=org_ctx.org, accounts=[account],
        user=org_ctx.operator, trigger="manual", membership_role=Role.OPERATOR,
    )


def test_operator_submission_waits_for_approval(org_ctx, gated_workflow, account):
    run = submit_as_operator(org_ctx, gated_workflow, account)
    assert run.status == RunStatus.WAITING_APPROVAL
    assert run.jobs.get().status == JobStatus.WAITING_APPROVAL
    approval = ApprovalRequest.objects.get(run=run)
    assert approval.kind == ApprovalKind.RUN
    assert approval.is_pending
    assert AuditLog.objects.filter(action="approval.requested").exists()


def test_admin_initiator_is_auto_approved(org_ctx, gated_workflow, account):
    run = create_run(
        template=gated_workflow, organization=org_ctx.org, accounts=[account],
        user=org_ctx.admin, membership_role=Role.ADMIN,
    )
    run.refresh_from_db()
    assert run.status == RunStatus.QUEUED
    approval = ApprovalRequest.objects.get(run=run)
    assert approval.status == ApprovalStatus.APPROVED


def test_approve_resumes_run_automatically(org_ctx, gated_workflow, account):
    run = submit_as_operator(org_ctx, gated_workflow, account)
    approval = ApprovalRequest.objects.get(run=run)
    decide_approval(approval, org_ctx.admin, approved=True)
    run.refresh_from_db()
    # eager celery: dispatch executed the job inline
    assert run.status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.COMPLETED)
    assert AuditLog.objects.filter(action="approval.approved").exists()


def test_reject_requires_reason_and_fails_run(org_ctx, gated_workflow, account):
    run = submit_as_operator(org_ctx, gated_workflow, account)
    approval = ApprovalRequest.objects.get(run=run)
    with pytest.raises(ApprovalError, match="reason"):
        decide_approval(approval, org_ctx.admin, approved=False, reason="")
    decide_approval(approval, org_ctx.admin, approved=False, reason="Not compliant with policy")
    run.refresh_from_db()
    assert run.status == RunStatus.FAILED
    assert "Not compliant with policy" in run.error
    assert run.jobs.get().status == JobStatus.CANCELLED


def test_decided_approval_cannot_be_redecided(org_ctx, gated_workflow, account):
    run = submit_as_operator(org_ctx, gated_workflow, account)
    approval = ApprovalRequest.objects.get(run=run)
    decide_approval(approval, org_ctx.admin, approved=True)
    with pytest.raises(ApprovalError, match="already"):
        decide_approval(approval, org_ctx.admin, approved=False, reason="changed my mind")


def test_operator_cannot_decide_via_view(org_ctx, gated_workflow, account):
    run = submit_as_operator(org_ctx, gated_workflow, account)
    approval = ApprovalRequest.objects.get(run=run)
    client = org_ctx.client_for(Role.OPERATOR)
    response = client.post(f"/approvals/{approval.pk}/decide/", {"action": "approve"})
    assert response.status_code == 403
    approval.refresh_from_db()
    assert approval.is_pending


def test_step_checkpoint_parks_job_then_resumes(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Prep", "type": "transform", "config": {"set": {"ready": True}}},
        {"id": "s2", "name": "Sign-off", "type": "approval",
         "config": {"message": "Confirm the payload"}},
        {"id": "s3", "name": "Ship", "type": "provider_action",
         "config": {"action": "noop", "simulate": {"latency_ms": 1}}},
    ])
    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.operator, membership_role=Role.OPERATOR)
    job = run.jobs.get()
    asyncio.run(run_job(job.id))
    job.refresh_from_db()
    run.refresh_from_db()
    assert job.status == JobStatus.WAITING_APPROVAL
    assert run.status == RunStatus.WAITING_APPROVAL

    approval = ApprovalRequest.objects.get(job=job, kind=ApprovalKind.STEP)
    assert approval.step_id == "s2"
    decide_approval(approval, org_ctx.owner, approved=True)
    job.refresh_from_db()
    # eager celery re-ran the job inline past the checkpoint
    assert job.status == JobStatus.COMPLETED
    assert set(job.steps.values_list("step_id", flat=True)) == {"s1", "s2", "s3"}


def test_step_checkpoint_rejection_fails_job_with_reason(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "name": "Gate", "type": "approval", "config": {"message": "?"}},
        {"id": "s2", "name": "Never", "type": "mark", "config": {"result": "success"}},
    ])
    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.operator, membership_role=Role.OPERATOR)
    job = run.jobs.get()
    asyncio.run(run_job(job.id))
    approval = ApprovalRequest.objects.get(job__isnull=False)
    decide_approval(approval, org_ctx.owner, approved=False, reason="Do not ship on Friday")
    job.refresh_from_db()
    run.refresh_from_db()
    assert job.status == JobStatus.FAILED
    assert "Do not ship on Friday" in job.error
    assert run.status == RunStatus.FAILED


def test_notifications_sent_for_approval_cycle(org_ctx, gated_workflow, account):
    from apps.notifications.models import Notification

    run = submit_as_operator(org_ctx, gated_workflow, account)
    # owner + admin both hold APPROVE_RUNS
    approver_ids = {org_ctx.owner.id, org_ctx.admin.id}
    notified = set(
        Notification.objects.filter(event="approval_requested").values_list("user_id", flat=True)
    )
    assert approver_ids <= notified

    approval = ApprovalRequest.objects.get(run=run)
    decide_approval(approval, org_ctx.admin, approved=True)
    assert Notification.objects.filter(
        event="approval_decided", user=org_ctx.operator
    ).exists()
