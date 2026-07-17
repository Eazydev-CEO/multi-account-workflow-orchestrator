import json

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.connected.models import AccountGroup, AccountStatus, ConnectedAccount
from apps.core.rbac import Perm, org_permission_required
from apps.runs import services
from apps.runs.models import JobStatus, RunStatus, WorkflowRun
from apps.workflows.models import WorkflowStatus, WorkflowTemplate


@org_permission_required(Perm.VIEW_WORKFLOWS)
def run_list(request):
    qs = (
        WorkflowRun.objects.filter(organization=request.organization)
        .select_related("template", "initiated_by", "egress_profile")
    )
    status = request.GET.get("status") or ""
    template_id = request.GET.get("workflow") or ""
    trigger = request.GET.get("trigger") or ""
    if status:
        qs = qs.filter(status=status)
    if template_id:
        qs = qs.filter(template_id=template_id)
    if trigger:
        qs = qs.filter(trigger=trigger)
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    templates = WorkflowTemplate.objects.filter(organization=request.organization).order_by("name")
    return render(
        request, "runs/run_list.html",
        {
            "page": page, "statuses": RunStatus.choices, "templates": templates,
            "status": status, "workflow": template_id, "trigger": trigger,
        },
    )


@org_permission_required(Perm.VIEW_WORKFLOWS)
def run_detail(request, pk):
    run = get_object_or_404(
        WorkflowRun.objects.select_related("template", "version", "initiated_by", "egress_profile"),
        pk=pk, organization=request.organization,
    )
    jobs_qs = run.jobs.select_related("account").order_by("id")
    job_status = request.GET.get("job_status") or ""
    if job_status:
        jobs_qs = jobs_qs.filter(status=job_status)
    jobs_page = Paginator(jobs_qs, 25).get_page(request.GET.get("page"))
    approvals = (
        run.approvals.select_related("requested_by", "decided_by")
        if hasattr(run, "approvals") else []
    )
    return render(
        request, "runs/run_detail.html",
        {
            "run": run, "jobs_page": jobs_page, "job_statuses": JobStatus.choices,
            "job_status": job_status, "approvals": approvals,
        },
    )


@org_permission_required(Perm.VIEW_WORKFLOWS)
def job_detail(request, pk, job_id):
    run = get_object_or_404(WorkflowRun, pk=pk, organization=request.organization)
    job = get_object_or_404(run.jobs.select_related("account"), pk=job_id)
    steps = job.steps.order_by("step_index")
    context_pretty = json.dumps(job.context or {}, indent=2)
    return render(
        request, "runs/job_detail.html",
        {"run": run, "job": job, "steps": steps, "context_pretty": context_pretty},
    )


@org_permission_required(Perm.RUN_WORKFLOWS)
@require_http_methods(["GET", "POST"])
def run_start(request):
    """Bulk-run launcher with pre-flight preview and confirmation."""
    templates = (
        WorkflowTemplate.objects.filter(
            organization=request.organization, status=WorkflowStatus.PUBLISHED
        ).order_by("name")
    )
    groups = AccountGroup.objects.filter(organization=request.organization).order_by("name")

    if request.method == "POST":
        template = get_object_or_404(
            WorkflowTemplate, pk=request.POST.get("template_id"), organization=request.organization
        )
        accounts = _resolve_target_accounts(request, template)
        stage = request.POST.get("stage", "preview")

        if not accounts:
            messages.error(request, "Select at least one matching Active account.")
        elif stage == "preview":
            preview = services.build_preview(template, accounts)
            return render(
                request, "runs/run_confirm.html",
                {
                    "template": template,
                    "accounts": accounts,
                    "preview": preview,
                    "target_mode": request.POST.get("target_mode", "accounts"),
                    "group_id": request.POST.get("group_id", ""),
                    "account_ids": [a.id for a in accounts],
                    "variables_raw": request.POST.get("variables", "{}"),
                },
            )
        else:  # confirmed
            try:
                variables = json.loads(request.POST.get("variables") or "{}")
                if not isinstance(variables, dict):
                    raise ValueError("Variables must be a JSON object.")
            except ValueError as exc:
                messages.error(request, f"Invalid variables JSON: {exc}")
                return redirect("runs:start")
            try:
                run = services.start_run(
                    template=template,
                    organization=request.organization,
                    accounts=accounts,
                    user=request.user,
                    trigger="manual",
                    variables=variables,
                    membership_role=request.membership.role,
                )
            except services.RunCreationError as exc:
                messages.error(request, str(exc))
                return redirect("runs:start")
            if run.status == RunStatus.WAITING_APPROVAL:
                messages.info(request, "Run submitted and waiting for approval.")
            else:
                messages.success(request, f"Run #{run.pk} started across {run.total_jobs} account(s).")
            return redirect("runs:detail", pk=run.pk)

    preselected_template = request.GET.get("workflow") or ""
    return render(
        request, "runs/run_start.html",
        {"templates": templates, "groups": groups, "preselected_template": preselected_template},
    )


def _resolve_target_accounts(request, template):
    mode = request.POST.get("target_mode", "accounts")
    if mode == "group":
        group = AccountGroup.objects.filter(
            organization=request.organization, pk=request.POST.get("group_id") or 0
        ).first()
        if group is None:
            return []
        accounts = list(group.resolve_accounts().filter(provider=template.provider))
    else:
        ids = request.POST.getlist("account_ids")
        accounts = list(
            ConnectedAccount.objects.filter(
                organization=request.organization, id__in=ids, provider=template.provider
            )
        )
    return [a for a in accounts if a.status == AccountStatus.ACTIVE]


@org_permission_required(Perm.RUN_WORKFLOWS)
def target_options(request):
    """JSON: Active accounts for a workflow's provider (run launcher AJAX)."""
    template = get_object_or_404(
        WorkflowTemplate, pk=request.GET.get("template_id") or 0, organization=request.organization
    )
    accounts = ConnectedAccount.objects.filter(
        organization=request.organization, provider=template.provider, status=AccountStatus.ACTIVE
    ).order_by("name")
    return JsonResponse(
        {
            "provider": template.provider,
            "requires_approval": template.requires_approval,
            "accounts": [
                {"id": a.id, "name": a.name, "external_id": a.external_id, "health": a.health}
                for a in accounts
            ],
        }
    )


def _run_action(request, pk):
    return get_object_or_404(WorkflowRun, pk=pk, organization=request.organization)


@org_permission_required(Perm.CONTROL_RUNS)
@require_http_methods(["POST"])
def run_pause(request, pk):
    try:
        services.pause_run(_run_action(request, pk), request.user)
        messages.success(request, "Run paused. Running jobs stop after their current step.")
    except services.RunActionError as exc:
        messages.error(request, str(exc))
    return redirect("runs:detail", pk=pk)


@org_permission_required(Perm.CONTROL_RUNS)
@require_http_methods(["POST"])
def run_resume(request, pk):
    try:
        services.resume_run(_run_action(request, pk), request.user)
        messages.success(request, "Run resumed.")
    except services.RunActionError as exc:
        messages.error(request, str(exc))
    return redirect("runs:detail", pk=pk)


@org_permission_required(Perm.CONTROL_RUNS)
@require_http_methods(["POST"])
def run_cancel(request, pk):
    try:
        services.cancel_run(_run_action(request, pk), request.user)
        messages.success(request, "Run cancelled.")
    except services.RunActionError as exc:
        messages.error(request, str(exc))
    return redirect("runs:detail", pk=pk)


@org_permission_required(Perm.CONTROL_RUNS)
@require_http_methods(["POST"])
def run_retry(request, pk):
    try:
        count = services.retry_run(_run_action(request, pk), request.user)
        messages.success(request, f"Retrying {count} failed job(s).")
    except services.RunActionError as exc:
        messages.error(request, str(exc))
    return redirect("runs:detail", pk=pk)


@org_permission_required(Perm.RUN_WORKFLOWS)
@require_http_methods(["POST"])
def run_clone(request, pk):
    try:
        new_run = services.clone_run(
            _run_action(request, pk), request.user, membership_role=request.membership.role
        )
        messages.success(request, f"Cloned into run #{new_run.pk}.")
        return redirect("runs:detail", pk=new_run.pk)
    except (services.RunActionError, services.RunCreationError) as exc:
        messages.error(request, str(exc))
        return redirect("runs:detail", pk=pk)
