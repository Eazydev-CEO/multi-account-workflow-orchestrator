import json

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.core.rbac import Perm, org_permission_required
from apps.providers.registry import get_adapter
from apps.workflows import services
from apps.workflows.forms import WorkflowTemplateForm
from apps.workflows.models import WorkflowStatus, WorkflowTemplate
from apps.workflows.steps import STEP_TYPES, WorkflowValidationError, validate_definition


@org_permission_required(Perm.VIEW_WORKFLOWS)
def workflow_list(request):
    qs = (
        WorkflowTemplate.objects.filter(organization=request.organization)
        .select_related("current_version")
        .annotate(run_count=Count("runs"))
    )
    query = (request.GET.get("q") or "").strip()
    status = request.GET.get("status") or ""
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(description__icontains=query))
    if status:
        qs = qs.filter(status=status)
    else:
        qs = qs.exclude(status=WorkflowStatus.ARCHIVED)
    page = Paginator(qs.order_by("name"), 20).get_page(request.GET.get("page"))
    return render(
        request, "workflows/workflow_list.html",
        {"page": page, "q": query, "status": status, "statuses": WorkflowStatus.choices},
    )


@org_permission_required(Perm.MANAGE_WORKFLOWS)
@require_http_methods(["GET", "POST"])
def workflow_create(request):
    return _workflow_form(request, None)


@org_permission_required(Perm.MANAGE_WORKFLOWS)
@require_http_methods(["GET", "POST"])
def workflow_edit(request, pk):
    template = get_object_or_404(WorkflowTemplate, pk=pk, organization=request.organization)
    if not template.is_editable:
        messages.error(request, "Archived workflows cannot be edited.")
        return redirect("workflows:detail", pk=pk)
    return _workflow_form(request, template)


def _workflow_form(request, template):
    form = WorkflowTemplateForm(request.POST or None, instance=template)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.organization = request.organization
        if obj.created_by_id is None:
            obj.created_by = request.user
        obj.draft_definition = form.cleaned_data.get("definition_json") or {}
        obj.save()
        from apps.audits.services import record_audit

        record_audit(
            actor=request.user, organization=request.organization,
            action="workflow.saved", target=obj,
            metadata={"steps": len(obj.draft_definition.get("steps", []))},
        )
        messages.success(request, f"Workflow '{obj.name}' saved as draft.")
        return redirect("workflows:detail", pk=obj.pk)
    capabilities = []
    provider_key = None
    if template:
        provider_key = template.provider
    try:
        if provider_key:
            capabilities = get_adapter(provider_key).get_capabilities()
    except KeyError:
        capabilities = []
    return render(
        request, "workflows/workflow_form.html",
        {
            "form": form,
            "template": template,
            "step_types": STEP_TYPES,
            "capabilities_json": json.dumps(capabilities),
        },
    )


@org_permission_required(Perm.VIEW_WORKFLOWS)
def workflow_detail(request, pk):
    template = get_object_or_404(
        WorkflowTemplate.objects.select_related("current_version"),
        pk=pk, organization=request.organization,
    )
    versions = template.versions.select_related("published_by")[:20]
    runs = template.runs.select_related("initiated_by").order_by("-created_at")[:10]
    steps = (template.draft_definition or {}).get("steps", [])
    return render(
        request, "workflows/workflow_detail.html",
        {"template": template, "versions": versions, "runs": runs, "steps": steps},
    )


@org_permission_required(Perm.MANAGE_WORKFLOWS)
@require_http_methods(["POST"])
def workflow_publish(request, pk):
    template = get_object_or_404(WorkflowTemplate, pk=pk, organization=request.organization)
    try:
        version = services.publish_workflow(template, request.user)
    except WorkflowValidationError as exc:
        for problem in exc.problems[:8]:
            messages.error(request, problem)
        return redirect("workflows:edit", pk=pk)
    except services.WorkflowStateError as exc:
        messages.error(request, str(exc))
        return redirect("workflows:detail", pk=pk)
    messages.success(request, f"Published version {version.number}.")
    return redirect("workflows:detail", pk=pk)


@org_permission_required(Perm.MANAGE_WORKFLOWS)
@require_http_methods(["POST"])
def workflow_state(request, pk, action):
    template = get_object_or_404(WorkflowTemplate, pk=pk, organization=request.organization)
    try:
        if action == "pause":
            services.pause_workflow(template, request.user)
            messages.success(request, "Workflow paused. Scheduled/new runs will not start.")
        elif action == "resume":
            services.resume_workflow(template, request.user)
            messages.success(request, "Workflow resumed.")
        elif action == "archive":
            services.archive_workflow(template, request.user)
            messages.success(request, "Workflow archived.")
        elif action == "clone":
            clone = services.clone_workflow(template, request.user)
            messages.success(request, f"Cloned to '{clone.name}'.")
            return redirect("workflows:edit", pk=clone.pk)
        else:
            messages.error(request, "Unknown action.")
    except services.WorkflowStateError as exc:
        messages.error(request, str(exc))
    return redirect("workflows:detail", pk=pk)


@org_permission_required(Perm.MANAGE_WORKFLOWS)
@require_http_methods(["POST"])
def workflow_validate(request):
    """AJAX endpoint used by the builder for live validation."""
    try:
        definition = json.loads(request.body.decode("utf-8"))
        validate_definition(definition)
    except WorkflowValidationError as exc:
        return JsonResponse({"ok": False, "problems": exc.problems})
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "problems": ["Invalid JSON."]})
    return JsonResponse({"ok": True, "problems": []})


@org_permission_required(Perm.VIEW_WORKFLOWS)
def version_detail(request, pk, number):
    template = get_object_or_404(WorkflowTemplate, pk=pk, organization=request.organization)
    version = get_object_or_404(template.versions, number=number)
    pretty = json.dumps(version.definition, indent=2)
    return render(
        request, "workflows/version_detail.html",
        {"template": template, "version": version, "definition_pretty": pretty},
    )
