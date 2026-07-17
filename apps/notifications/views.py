from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.notifications.models import (
    EMAIL_PREF_EVENTS,
    NotificationEvent,
    NotificationPreference,
)


@login_required
def notification_list(request):
    qs = request.user.notifications.select_related("organization")
    show = request.GET.get("show") or "all"
    if show == "unread":
        qs = qs.filter(read_at__isnull=True)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "notifications/list.html", {"page": page, "show": show})


@login_required
@require_http_methods(["POST"])
def mark_read(request, pk):
    request.user.notifications.filter(pk=pk, read_at__isnull=True).update(read_at=timezone.now())
    return redirect(request.POST.get("next") or "notifications:list")


@login_required
@require_http_methods(["POST"])
def mark_all_read(request):
    request.user.notifications.filter(read_at__isnull=True).update(read_at=timezone.now())
    messages.success(request, "All notifications marked as read.")
    return redirect("notifications:list")


@login_required
@require_http_methods(["GET", "POST"])
def preferences(request):
    pref = NotificationPreference.for_user(request.user)
    if request.method == "POST":
        pref.email_enabled = request.POST.get("email_enabled") == "on"
        pref.email_events = [
            str(event) for event in EMAIL_PREF_EVENTS if request.POST.get(f"event_{event}") == "on"
        ]
        pref.save()
        messages.success(request, "Notification preferences saved.")
        return redirect("notifications:preferences")
    event_labels = dict(NotificationEvent.choices)
    rows = [
        {"key": str(event), "label": event_labels[event], "enabled": pref.wants_email(event)}
        for event in EMAIL_PREF_EVENTS
    ]
    return render(
        request, "notifications/preferences.html",
        {"pref": pref, "rows": rows},
    )
