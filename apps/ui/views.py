from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from apps.audits.models import AuditLog
from apps.connected.models import AccountHealth, AccountStatus, ConnectedAccount
from apps.core.health import health_summary
from apps.core.models import HealthSnapshot
from apps.core.rbac import Perm, org_permission_required
from apps.providers.health import provider_health
from apps.providers.registry import all_adapters
from apps.runs.models import RunStatus, WorkflowRun
from apps.workflows.models import WorkflowStatus, WorkflowTemplate


@login_required
def home(request):
    if getattr(request, "organization", None) is None:
        return redirect("orgs:create")
    return redirect("ui:dashboard")


@org_permission_required(Perm.VIEW_DASHBOARD)
def dashboard(request):
    org = request.organization
    now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    accounts = ConnectedAccount.objects.filter(organization=org)
    runs = WorkflowRun.objects.filter(organization=org)
    runs_today = runs.filter(created_at__gte=today_start)

    latest_health = HealthSnapshot.objects.first()
    live = health_summary(include_workers=False)

    stats = {
        "total_accounts": accounts.count(),
        "active_accounts": accounts.filter(status=AccountStatus.ACTIVE).count(),
        "attention_accounts": accounts.filter(status=AccountStatus.NEEDS_ATTENTION).count(),
        "running_now": runs.filter(
            status__in=[RunStatus.RUNNING, RunStatus.RETRYING, RunStatus.QUEUED]
        ).count(),
        "completed_today": runs_today.filter(status=RunStatus.COMPLETED).count(),
        "failed_today": runs_today.filter(status=RunStatus.FAILED).count(),
        "queue_depth": live.get("queue_depth", 0),
        "workers_online": latest_health.workers_online if latest_health else 0,
        "published_workflows": WorkflowTemplate.objects.filter(
            organization=org, status=WorkflowStatus.PUBLISHED
        ).count(),
        "pending_approvals": org.approvals.filter(status="pending").count(),
    }

    providers = [provider_health(key) for key in all_adapters()]
    recent_runs = runs.select_related("template")[:8]
    activity = AuditLog.objects.filter(organization=org).select_related("actor")[:10]

    return render(
        request, "ui/dashboard.html",
        {
            "stats": stats,
            "providers": providers,
            "recent_runs": recent_runs,
            "activity": activity,
            "db_ok": live.get("db_ok", True),
            "redis_ok": live.get("redis_ok", True),
        },
    )


@org_permission_required(Perm.VIEW_DASHBOARD)
def dashboard_charts(request):
    """JSON series for the dashboard Chart.js widgets."""
    org = request.organization
    now = timezone.now()
    days = []
    completed_series = []
    failed_series = []
    for offset in range(13, -1, -1):
        day_start = (now - timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        day_runs = WorkflowRun.objects.filter(
            organization=org, created_at__gte=day_start, created_at__lt=day_end
        )
        days.append(day_start.strftime("%b %d"))
        completed_series.append(day_runs.filter(status=RunStatus.COMPLETED).count())
        failed_series.append(day_runs.filter(status=RunStatus.FAILED).count())

    health_counts = dict(
        ConnectedAccount.objects.filter(organization=org)
        .values_list("health")
        .annotate(count=Count("id"))
    )
    health_data = {
        "labels": [label for _, label in AccountHealth.choices],
        "values": [health_counts.get(value, 0) for value, _ in AccountHealth.choices],
    }
    return JsonResponse(
        {
            "runs": {"labels": days, "completed": completed_series, "failed": failed_series},
            "account_health": health_data,
        }
    )


@org_permission_required(Perm.VIEW_DASHBOARD)
def system_health(request):
    live = health_summary(include_workers=True)
    snapshots = HealthSnapshot.objects.all()[:60]
    providers = [provider_health(key) for key in all_adapters()]
    return render(
        request, "ui/system_health.html",
        {
            "live": live,
            "snapshots": snapshots,
            "providers": providers,
            "beat_jobs": [
                ("dispatch-due-schedules", "every 30s"),
                ("recover-stale-jobs", "every 60s"),
                ("retry-pending-webhooks", "every 30s"),
                ("check-egress-health", "every 5m"),
                ("check-system-health", "every 60s"),
            ],
        },
    )
