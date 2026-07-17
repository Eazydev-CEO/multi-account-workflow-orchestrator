"""Outbound webhook emission and delivery with retry + delivery logs."""
from __future__ import annotations

import json
import logging
from datetime import timedelta

import httpx
from django.conf import settings
from django.utils import timezone

from apps.integrations.models import DeliveryStatus, WebhookDelivery, WebhookEndpoint
from apps.integrations.signing import sign_payload

logger = logging.getLogger("orchestrator.webhooks")

DELIVERY_TIMEOUT_SECONDS = 10.0


def emit_event(organization, event: str, payload: dict) -> int:
    """Fan an event out to all subscribed endpoints. Returns deliveries created."""
    endpoints = WebhookEndpoint.objects.filter(organization=organization, is_active=True)
    created = 0
    for endpoint in endpoints:
        if not endpoint.subscribes_to(event):
            continue
        delivery = WebhookDelivery.objects.create(
            endpoint=endpoint, event=event, payload=payload
        )
        from apps.integrations.tasks import deliver_webhook

        deliver_webhook.apply_async(args=[delivery.id])
        created += 1
    return created


def attempt_delivery(delivery: WebhookDelivery) -> bool:
    """One delivery attempt. Schedules the next retry on failure."""
    endpoint = delivery.endpoint
    body = json.dumps(
        {
            "id": delivery.pk,
            "event": delivery.event,
            "created_at": delivery.created_at.isoformat(),
            "data": delivery.payload,
        },
        separators=(",", ":"),
    )
    signature, _ = sign_payload(endpoint.secret, body)
    delivery.status = DeliveryStatus.DELIVERING
    delivery.attempts += 1
    delivery.last_attempt_at = timezone.now()
    delivery.save(update_fields=["status", "attempts", "last_attempt_at", "updated_at"])

    try:
        response = httpx.post(
            endpoint.url,
            content=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "MultiAccountOrchestrator-Webhook/1.0",
                "X-MAO-Event": delivery.event,
                "X-MAO-Delivery": str(delivery.pk),
                "X-MAO-Signature": signature,
            },
            timeout=DELIVERY_TIMEOUT_SECONDS,
        )
        delivery.response_status = response.status_code
        delivery.response_snippet = response.text[:300]
        success = 200 <= response.status_code < 300
    except httpx.HTTPError as exc:
        delivery.response_status = None
        delivery.response_snippet = f"{exc.__class__.__name__}: {exc}"[:300]
        success = False

    if success:
        delivery.status = DeliveryStatus.DELIVERED
        delivery.delivered_at = timezone.now()
        delivery.next_attempt_at = None
    else:
        schedule = settings.WEBHOOK_RETRY_SCHEDULE
        if delivery.attempts <= len(schedule):
            delay = schedule[delivery.attempts - 1]
            delivery.status = DeliveryStatus.RETRYING
            delivery.next_attempt_at = timezone.now() + timedelta(seconds=delay)
        else:
            delivery.status = DeliveryStatus.EXHAUSTED
            delivery.next_attempt_at = None
            logger.warning("Webhook delivery %s exhausted after %s attempts", delivery.pk, delivery.attempts)
    delivery.save(
        update_fields=[
            "status", "response_status", "response_snippet",
            "delivered_at", "next_attempt_at", "updated_at",
        ]
    )
    return success
