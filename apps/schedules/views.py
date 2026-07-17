from collections import defaultdict
from datetime import timedelta

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.audits.services import record_audit
from apps.connected.models import ConnectedAccount
from apps.core.rbac import Perm, org_permission_required
from apps.schedules.forms import ScheduleForm, parse_selected_account_ids
from apps.schedules.models import Schedule


@org_permission_required(Perm.VIEW_WORKFLOWS)
def calendar(request):
    """Schedule calendar: month grid of upcoming fires + schedule list."""
    schedules = (
        Schedule.objects.filter(organization=request.organization)
        .select_related("template", "target_group")
        .order_by("next_run_at")
    )
    horizon = timezone.now() + timedelta(days=31)
    by_day: dict[str, list] = defaultdict(list)
    for schedule in schedules.filter(enabled=True):
        for occurrence in schedule.preview_occurrences(count=10):
            if occurrence <= horizon:
                by_day[occurrence.strftime("%Y-%m-%d")].append(
                    {"time": occurrence, "schedule": schedule}
                )
    today = timezone.now().date()
    days = []
    for offset in range(31):
        day = today + timedelta(days=offset)
        key = day.strftime("%Y-%m-%d")
        days.append({"date": day, "events": sorted(by_day.get(key, []), key=lambda e: e["time"])})
    return render(
        request, "schedules/calendar.html",
        {"schedules": schedules, "days": days},
    )


@org_permission_required(Perm.MANAGE_SCHEDULES)
@require_http_methods(["GET", "POST"])
def schedule_create(request):
    return _schedule_form(request, None)


@org_permission_required(Perm.MANAGE_SCHEDULES)
@require_http_methods(["GET", "POST"])
def schedule_edit(request, pk):
    schedule = get_object_or_404(Schedule, pk=pk, organization=request.organization)
    return _schedule_form(request, schedule)


def _schedule_form(request, schedule):
    form = ScheduleForm(request.POST or None, instance=schedule, organization=request.organization)
    org_accounts = ConnectedAccount.objects.filter(organization=request.organization).order_by("name")
    selected_ids = set(schedule.target_accounts.values_list("id", flat=True)) if schedule else set()

    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.organization = request.organization
        if obj.created_by_id is None:
            obj.created_by = request.user
        obj.variables = form.cleaned_data.get("variables_json") or {}
        obj.next_run_at = obj.compute_next_run()
        obj.save()
        if not obj.target_group_id:
            obj.target_accounts.set(parse_selected_account_ids(request, request.organization))
        else:
            obj.target_accounts.clear()
        record_audit(
            actor=request.user, organization=request.organization,
            action="schedule.saved", target=obj,
            metadata={"kind": obj.kind, "next_run_at": str(obj.next_run_at)},
        )
        preview = obj.preview_occurrences(count=5)
        return render(
            request, "schedules/schedule_preview.html",
            {"schedule": obj, "preview": preview, "just_saved": True},
        )
    return render(
        request, "schedules/schedule_form.html",
        {
            "form": form, "schedule": schedule,
            "org_accounts": org_accounts, "selected_ids": selected_ids,
        },
    )


@org_permission_required(Perm.VIEW_WORKFLOWS)
def schedule_preview(request, pk):
    schedule = get_object_or_404(
        Schedule.objects.select_related("template"), pk=pk, organization=request.organization
    )
    preview = schedule.preview_occurrences(count=5)
    return render(
        request, "schedules/schedule_preview.html",
        {"schedule": schedule, "preview": preview, "just_saved": False},
    )


@org_permission_required(Perm.MANAGE_SCHEDULES)
@require_http_methods(["POST"])
def schedule_toggle(request, pk):
    schedule = get_object_or_404(Schedule, pk=pk, organization=request.organization)
    schedule.enabled = not schedule.enabled
    if schedule.enabled:
        schedule.next_run_at = schedule.compute_next_run()
    schedule.save(update_fields=["enabled", "next_run_at", "updated_at"])
    record_audit(
        actor=request.user, organization=request.organization,
        action="schedule.enabled" if schedule.enabled else "schedule.disabled",
        target=schedule,
    )
    messages.success(request, f"Schedule {'enabled' if schedule.enabled else 'disabled'}.")
    return redirect("schedules:calendar")


@org_permission_required(Perm.MANAGE_SCHEDULES)
@require_http_methods(["POST"])
def schedule_delete(request, pk):
    schedule = get_object_or_404(Schedule, pk=pk, organization=request.organization)
    record_audit(
        actor=request.user, organization=request.organization,
        action="schedule.deleted", target=schedule, metadata={"name": schedule.name},
    )
    schedule.delete()
    messages.success(request, "Schedule deleted.")
    return redirect("schedules:calendar")
