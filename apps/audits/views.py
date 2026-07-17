from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render

from apps.audits.models import AuditLog
from apps.core.rbac import Perm, org_permission_required


@org_permission_required(Perm.VIEW_AUDIT)
def activity_log(request):
    qs = AuditLog.objects.filter(organization=request.organization).select_related("actor")
    query = (request.GET.get("q") or "").strip()
    action = request.GET.get("action") or ""
    if query:
        qs = qs.filter(
            Q(actor_label__icontains=query)
            | Q(target_label__icontains=query)
            | Q(action__icontains=query)
        )
    if action:
        qs = qs.filter(action__startswith=action)
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    action_prefixes = [
        "auth", "user", "org", "account", "group", "workflow", "run",
        "approval", "schedule", "egress", "apikey", "webhook",
    ]
    return render(
        request, "audits/activity_log.html",
        {"page": page, "q": query, "action": action, "action_prefixes": action_prefixes},
    )
