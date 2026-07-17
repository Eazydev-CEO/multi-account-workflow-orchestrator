import secrets

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.audits.services import record_audit
from apps.core.http import get_client_ip
from apps.core.rbac import Perm, org_permission_required
from apps.integrations.models import (
    API_SCOPES,
    ApiKey,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEventType,
)
from apps.workflows.models import TriggerType, WorkflowTemplate


@org_permission_required(Perm.MANAGE_API_KEYS)
def api_settings(request):
    """API & Webhooks page: keys, endpoints, delivery log, webhook triggers."""
    keys = ApiKey.objects.filter(organization=request.organization).select_related("created_by")
    endpoints = WebhookEndpoint.objects.filter(organization=request.organization)
    deliveries = (
        WebhookDelivery.objects.filter(endpoint__organization=request.organization)
        .select_related("endpoint")[:20]
    )
    webhook_workflows = WorkflowTemplate.objects.filter(
        organization=request.organization, trigger_type=TriggerType.WEBHOOK
    )
    new_key = request.session.pop("new_api_key", None)
    return render(
        request, "integrations/api_settings.html",
        {
            "keys": keys,
            "endpoints": endpoints,
            "deliveries": deliveries,
            "scopes": API_SCOPES,
            "webhook_events": WebhookEventType.choices,
            "webhook_workflows": webhook_workflows,
            "new_key": new_key,
        },
    )


@org_permission_required(Perm.MANAGE_API_KEYS)
@require_http_methods(["POST"])
def api_key_create(request):
    name = (request.POST.get("name") or "").strip()
    scopes = request.POST.getlist("scopes")
    if not name:
        messages.error(request, "Give the key a name.")
        return redirect("integrations:settings")
    api_key, full_key = ApiKey.issue(
        organization=request.organization, name=name[:120], scopes=scopes, created_by=request.user
    )
    # Shown exactly once on the next page load, then gone.
    request.session["new_api_key"] = full_key
    record_audit(
        actor=request.user, organization=request.organization,
        action="apikey.created", target=api_key, ip=get_client_ip(request),
        metadata={"scopes": api_key.scopes},
    )
    messages.success(request, "API key created — copy it now, it will not be shown again.")
    return redirect("integrations:settings")


@org_permission_required(Perm.MANAGE_API_KEYS)
@require_http_methods(["POST"])
def api_key_revoke(request, pk):
    api_key = get_object_or_404(ApiKey, pk=pk, organization=request.organization)
    if api_key.revoked_at is None:
        api_key.revoked_at = timezone.now()
        api_key.save(update_fields=["revoked_at", "updated_at"])
        record_audit(
            actor=request.user, organization=request.organization,
            action="apikey.revoked", target=api_key, ip=get_client_ip(request),
        )
    messages.success(request, f"API key '{api_key.name}' revoked.")
    return redirect("integrations:settings")


@org_permission_required(Perm.MANAGE_WEBHOOKS)
@require_http_methods(["POST"])
def webhook_create(request):
    name = (request.POST.get("name") or "").strip()
    url = (request.POST.get("url") or "").strip()
    events = request.POST.getlist("events")
    valid_events = {value for value, _ in WebhookEventType.choices}
    events = [event for event in events if event in valid_events]
    if not name or not url.startswith(("https://", "http://")) or not events:
        messages.error(request, "Name, a valid URL, and at least one event are required.")
        return redirect("integrations:settings")
    secret = secrets.token_urlsafe(32)
    endpoint = WebhookEndpoint(
        organization=request.organization, name=name[:120], url=url, events=events,
        created_by=request.user,
    )
    endpoint.secret = secret
    endpoint.save()
    request.session["new_api_key"] = f"Webhook signing secret for '{name}': {secret}"
    record_audit(
        actor=request.user, organization=request.organization,
        action="webhook.created", target=endpoint, ip=get_client_ip(request),
        metadata={"events": events},
    )
    messages.success(request, "Webhook endpoint created — copy the signing secret now.")
    return redirect("integrations:settings")


@org_permission_required(Perm.MANAGE_WEBHOOKS)
@require_http_methods(["POST"])
def webhook_toggle(request, pk):
    endpoint = get_object_or_404(WebhookEndpoint, pk=pk, organization=request.organization)
    endpoint.is_active = not endpoint.is_active
    endpoint.save(update_fields=["is_active", "updated_at"])
    record_audit(
        actor=request.user, organization=request.organization,
        action="webhook.enabled" if endpoint.is_active else "webhook.disabled",
        target=endpoint,
    )
    messages.success(request, f"Webhook {'enabled' if endpoint.is_active else 'disabled'}.")
    return redirect("integrations:settings")


@org_permission_required(Perm.MANAGE_WEBHOOKS)
@require_http_methods(["POST"])
def webhook_delete(request, pk):
    endpoint = get_object_or_404(WebhookEndpoint, pk=pk, organization=request.organization)
    record_audit(
        actor=request.user, organization=request.organization,
        action="webhook.deleted", target=endpoint, metadata={"url": endpoint.url},
    )
    endpoint.delete()
    messages.success(request, "Webhook endpoint deleted.")
    return redirect("integrations:settings")


@org_permission_required(Perm.MANAGE_WEBHOOKS)
def webhook_deliveries(request):
    qs = (
        WebhookDelivery.objects.filter(endpoint__organization=request.organization)
        .select_related("endpoint")
    )
    delivery_status = request.GET.get("status") or ""
    if delivery_status:
        qs = qs.filter(status=delivery_status)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(
        request, "integrations/deliveries.html", {"page": page, "status": delivery_status}
    )
