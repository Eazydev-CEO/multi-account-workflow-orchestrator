"""Workflow lifecycle: validation, publish, immutability, states."""
import pytest

from apps.core.rbac import Role
from apps.workflows.models import WorkflowStatus, WorkflowVersion
from apps.workflows.services import (
    WorkflowStateError,
    archive_workflow,
    clone_workflow,
    pause_workflow,
    publish_workflow,
    resume_workflow,
)
from apps.workflows.steps import WorkflowValidationError, validate_definition
from tests.conftest import make_workflow

pytestmark = pytest.mark.django_db


def test_validate_definition_rejects_bad_steps():
    with pytest.raises(WorkflowValidationError) as excinfo:
        validate_definition({
            "steps": [
                {"id": "s1", "type": "provider_action", "config": {}},          # no action
                {"id": "s1", "type": "condition", "config": {"op": "??"}},      # dup id, bad op
                {"id": "s3", "type": "delay", "config": {"seconds": 999999}},   # out of range
                {"id": "s4", "type": "wat", "config": {}},                      # unknown type
                {"id": "s5", "type": "condition",
                 "config": {"left": "x", "op": "eq", "then_goto": "missing"}},  # bad goto
            ]
        })
    problems = " | ".join(excinfo.value.problems)
    assert "requires a string 'action'" in problems
    assert "duplicated" in problems
    assert "between 1 and 86400" in problems
    assert "unknown type" in problems
    assert "does not reference a step id" in problems


def test_validate_definition_normalises_ids():
    cleaned = validate_definition({"steps": [{"type": "mark", "config": {"result": "success"}}]})
    assert cleaned["steps"][0]["id"] == "s1"


def test_publish_requires_valid_definition(org_ctx):
    template = make_workflow(org_ctx.org, org_ctx.admin, publish=False,
                             steps=[{"type": "provider_action", "config": {}}])
    with pytest.raises(WorkflowValidationError):
        publish_workflow(template, org_ctx.admin)
    template.refresh_from_db()
    assert template.status == WorkflowStatus.DRAFT
    assert template.current_version is None


def test_publish_creates_incrementing_immutable_versions(org_ctx, workflow):
    assert workflow.status == WorkflowStatus.PUBLISHED
    assert workflow.current_version.number == 1

    workflow.draft_definition = {
        "steps": [{"id": "s1", "type": "mark", "config": {"result": "success"}}]
    }
    workflow.save()
    version2 = publish_workflow(workflow, org_ctx.admin)
    assert version2.number == 2

    version2.definition = {"steps": []}
    with pytest.raises(ValueError, match="immutable"):
        version2.save()
    with pytest.raises(ValueError):
        version2.delete()
    with pytest.raises(ValueError):
        WorkflowVersion.objects.filter(pk=version2.pk).first().save()


def test_pause_resume_archive_rules(org_ctx, workflow):
    pause_workflow(workflow, org_ctx.admin)
    workflow.refresh_from_db()
    assert workflow.status == WorkflowStatus.PAUSED
    assert not workflow.can_run

    with pytest.raises(WorkflowStateError):
        pause_workflow(workflow, org_ctx.admin)

    resume_workflow(workflow, org_ctx.admin)
    workflow.refresh_from_db()
    assert workflow.can_run

    archive_workflow(workflow, org_ctx.admin)
    workflow.refresh_from_db()
    assert workflow.status == WorkflowStatus.ARCHIVED
    with pytest.raises(WorkflowStateError):
        publish_workflow(workflow, org_ctx.admin)


def test_draft_workflow_cannot_run(org_ctx, account):
    from apps.runs.services import RunCreationError, create_run

    draft = make_workflow(org_ctx.org, org_ctx.admin, publish=False)
    with pytest.raises(RunCreationError, match="published"):
        create_run(template=draft, organization=org_ctx.org, accounts=[account],
                   user=org_ctx.admin, membership_role=Role.ADMIN)


def test_clone_copies_draft_and_resets_state(org_ctx, workflow):
    clone = clone_workflow(workflow, org_ctx.admin)
    assert clone.status == WorkflowStatus.DRAFT
    assert clone.current_version is None
    assert clone.draft_definition == workflow.draft_definition
    assert clone.name != workflow.name


def test_runs_pin_version_after_republish(org_ctx, workflow, account):
    from apps.runs.services import create_run

    run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.admin, membership_role=Role.ADMIN)
    original_version = run.version.number
    workflow.draft_definition = {
        "steps": [{"id": "s1", "type": "mark", "config": {"result": "success"}}]
    }
    workflow.save()
    publish_workflow(workflow, org_ctx.admin)
    run.refresh_from_db()
    assert run.version.number == original_version  # pinned, immutable
