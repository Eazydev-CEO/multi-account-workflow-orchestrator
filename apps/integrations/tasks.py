from celery import shared_task
from django.utils import timezone

from apps.integrations.models import DeliveryStatus, WebhookDelivery


@shared_task(bind=True, acks_late=True)
def deliver_webhook(self, delivery_id: int):
    from apps.integrations.services import attempt_delivery

    delivery = (
        WebhookDelivery.objects.select_related("endpoint")
        .filter(pk=delivery_id)
        .exclude(status__in=[DeliveryStatus.DELIVERED, DeliveryStatus.EXHAUSTED])
        .first()
    )
    if delivery is None:
        return {"delivery": delivery_id, "skipped": True}
    ok = attempt_delivery(delivery)
    return {"delivery": delivery_id, "ok": ok, "attempts": delivery.attempts}


@shared_task
def retry_pending_webhooks():
    """Beat task: re-enqueue deliveries whose retry time has come."""
    due = WebhookDelivery.objects.filter(
        status=DeliveryStatus.RETRYING, next_attempt_at__lte=timezone.now()
    ).values_list("id", flat=True)[:200]
    for delivery_id in due:
        deliver_webhook.apply_async(args=[delivery_id])
    return {"requeued": len(due)}
