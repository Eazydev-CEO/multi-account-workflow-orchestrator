"""Workflow lifecycle: draft → published (immutable versions) → paused/archived."""
from __future__ import annotations

from django.db import transaction

from apps.audits.services import record_audit
from apps.workflows.models import WorkflowStatus, WorkflowTemplate, WorkflowVersion
from apps.workflows.steps import validate_definition


class WorkflowStateError(ValueError):
    pass


@transaction.atomic
def publish_workflow(template: WorkflowTemplate, user) -> WorkflowVersion:
    """Validate the draft definition and freeze it as the next immutable version."""
    if template.status == WorkflowStatus.ARCHIVED:
        raise WorkflowStateError("Archived workflows cannot be published.")
    cleaned = validate_definition(template.draft_definition)
    locked = WorkflowTemplate.objects.select_for_update().get(pk=template.pk)
    last = locked.versions.order_by("-number").first()
    version = WorkflowVersion.objects.create(
        template=locked,
        number=(last.number + 1) if last else 1,
        definition=cleaned,
        published_by=user,
    )
    locked.current_version = version
    locked.status = WorkflowStatus.PUBLISHED
    locked.draft_definition = cleaned
    locked.save(update_fields=["current_version", "status", "draft_definition", "updated_at"])
    template.refresh_from_db()
    record_audit(
        actor=user, organization=template.organization, action="workflow.published",
        target=template, metadata={"version": version.number, "checksum": version.checksum[:12]},
    )
    return version


def pause_workflow(template: WorkflowTemplate, user) -> None:
    if template.status != WorkflowStatus.PUBLISHED:
        raise WorkflowStateError("Only published workflows can be paused.")
    template.status = WorkflowStatus.PAUSED
    template.save(update_fields=["status", "updated_at"])
    record_audit(actor=user, organization=template.organization,
                 action="workflow.paused", target=template)


def resume_workflow(template: WorkflowTemplate, user) -> None:
    if template.status != WorkflowStatus.PAUSED:
        raise WorkflowStateError("Only paused workflows can be resumed.")
    template.status = WorkflowStatus.PUBLISHED
    template.save(update_fields=["status", "updated_at"])
    record_audit(actor=user, organization=template.organization,
                 action="workflow.resumed", target=template)


def archive_workflow(template: WorkflowTemplate, user) -> None:
    template.status = WorkflowStatus.ARCHIVED
    template.save(update_fields=["status", "updated_at"])
    record_audit(actor=user, organization=template.organization,
                 action="workflow.archived", target=template)


def clone_workflow(template: WorkflowTemplate, user) -> WorkflowTemplate:
    base_name = f"{template.name} (copy)"
    name = base_name
    counter = 2
    while WorkflowTemplate.objects.filter(organization=template.organization, name=name).exists():
        name = f"{base_name} {counter}"
        counter += 1
    clone = WorkflowTemplate.objects.create(
        organization=template.organization,
        name=name,
        description=template.description,
        provider=template.provider,
        trigger_type=template.trigger_type,
        status=WorkflowStatus.DRAFT,
        requires_approval=template.requires_approval,
        max_retries=template.max_retries,
        backoff_base_seconds=template.backoff_base_seconds,
        backoff_max_seconds=template.backoff_max_seconds,
        per_account_concurrency=template.per_account_concurrency,
        global_concurrency=template.global_concurrency,
        jitter_seconds=template.jitter_seconds,
        draft_definition=template.draft_definition,
        created_by=user,
    )
    record_audit(actor=user, organization=template.organization,
                 action="workflow.cloned", target=clone, metadata={"source": template.pk})
    return clone
