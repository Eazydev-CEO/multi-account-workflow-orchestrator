from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.approvals import services
from apps.approvals.models import ApprovalRequest, ApprovalStatus
from apps.core.rbac import Perm, org_permission_required, role_has_perm


@org_permission_required(Perm.VIEW_WORKFLOWS)
def approval_list(request):
    qs = (
        ApprovalRequest.objects.filter(organization=request.organization)
        .select_related("run", "run__template", "job", "job__account", "requested_by", "decided_by")
    )
    status = request.GET.get("status") or "pending"
    if status != "all":
        qs = qs.filter(status=status)
    page = Paginator(qs, 20).get_page(request.GET.get("page"))
    pending_count = ApprovalRequest.objects.filter(
        organization=request.organization, status=ApprovalStatus.PENDING
    ).count()
    return render(
        request, "approvals/approval_list.html",
        {
            "page": page, "status": status, "pending_count": pending_count,
            "statuses": ApprovalStatus.choices,
            "can_decide": role_has_perm(request.membership.role, Perm.APPROVE_RUNS),
        },
    )


@org_permission_required(Perm.APPROVE_RUNS)
@require_http_methods(["POST"])
def decide(request, pk):
    approval = get_object_or_404(ApprovalRequest, pk=pk, organization=request.organization)
    action = request.POST.get("action")
    reason = (request.POST.get("reason") or "").strip()
    try:
        if action == "approve":
            services.decide_approval(approval, request.user, approved=True, reason=reason)
            messages.success(request, "Approved — execution resumes automatically.")
        elif action == "reject":
            services.decide_approval(approval, request.user, approved=False, reason=reason)
            messages.success(request, "Rejected.")
        elif action == "request_changes":
            services.decide_approval(
                approval, request.user, approved=False, reason=reason, request_changes=True
            )
            messages.success(request, "Changes requested.")
        else:
            messages.error(request, "Unknown action.")
    except services.ApprovalError as exc:
        messages.error(request, str(exc))
    return redirect(request.POST.get("next") or "approvals:list")
