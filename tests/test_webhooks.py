"""Outbound webhook signing/delivery/retry + inbound workflow triggers."""
import json
from unittest import mock

import httpx
import pytest
from django.test import Client
from django.utils import timezone

from apps.integrations.models import DeliveryStatus, WebhookDelivery, WebhookEndpoint
from apps.integrations.services import attempt_delivery, emit_event
from apps.integrations.signing import sign_payload, verify_signature
from apps.integrations.tasks import retry_pending_webhooks
from apps.workflows.models import TriggerType
from tests.conftest import make_workflow

pytestmark = pytest.mark.django_db


# --------------------------------------------------------------- signatures
def test_signature_roundtrip():
    header, ts = sign_payload("secret", '{"a":1}')
    assert verify_signature("secret", '{"a":1}', header)


def test_signature_rejects_tampered_body_or_wrong_secret():
    header, _ = sign_payload("secret", '{"a":1}')
    assert not verify_signature("secret", '{"a":2}', header)
    assert not verify_signature("other-secret", '{"a":1}', header)
    assert not verify_signature("secret", '{"a":1}', "garbage")


def test_signature_rejects_stale_timestamp():
    import time

    header, _ = sign_payload("secret", "{}", timestamp=int(time.time()) - 4000)
    assert not verify_signature("secret", "{}", header, tolerance_seconds=300)


# ----------------------------------------------------------------- delivery
@pytest.fixture
def endpoint(org_ctx):
    ep = WebhookEndpoint(
        organization=org_ctx.org, name="Ops", url="https://ops.example.test/hook",
        events=["run.completed", "run.failed"], created_by=org_ctx.owner,
    )
    ep.secret = "endpoint-secret"
    ep.save()
    return ep


def test_emit_event_only_for_subscribed_endpoints(org_ctx, endpoint):
    created = emit_event(org_ctx.org, "run.completed", {"run_id": 1})
    assert created == 1
    assert emit_event(org_ctx.org, "approval.required", {"x": 1}) == 0
    endpoint.is_active = False
    endpoint.save()
    assert emit_event(org_ctx.org, "run.completed", {"run_id": 2}) == 0


def test_successful_delivery_is_signed_and_logged(org_ctx, endpoint):
    delivery = WebhookDelivery.objects.create(
        endpoint=endpoint, event="run.completed", payload={"run_id": 7}
    )
    captured = {}

    def fake_post(url, content=None, headers=None, timeout=None):
        captured.update(url=url, content=content, headers=headers)
        return httpx.Response(200, text="ok", request=httpx.Request("POST", url))

    with mock.patch("apps.integrations.services.httpx.post", side_effect=fake_post):
        assert attempt_delivery(delivery)

    delivery.refresh_from_db()
    assert delivery.status == DeliveryStatus.DELIVERED
    assert delivery.response_status == 200
    assert delivery.attempts == 1
    # receiver-side verification succeeds with the endpoint secret
    assert verify_signature("endpoint-secret", captured["content"],
                            captured["headers"]["X-MAO-Signature"])
    body = json.loads(captured["content"])
    assert body["event"] == "run.completed"
    assert body["data"] == {"run_id": 7}


def test_failed_delivery_schedules_retry_then_exhausts(org_ctx, endpoint, settings):
    settings.WEBHOOK_RETRY_SCHEDULE = [1, 1]
    delivery = WebhookDelivery.objects.create(
        endpoint=endpoint, event="run.failed", payload={}
    )

    def failing_post(url, **kwargs):
        return httpx.Response(500, text="boom", request=httpx.Request("POST", url))

    with mock.patch("apps.integrations.services.httpx.post", side_effect=failing_post):
        assert not attempt_delivery(delivery)
        delivery.refresh_from_db()
        assert delivery.status == DeliveryStatus.RETRYING
        assert delivery.next_attempt_at is not None

        assert not attempt_delivery(delivery)
        assert not attempt_delivery(delivery)

    delivery.refresh_from_db()
    assert delivery.status == DeliveryStatus.EXHAUSTED
    assert delivery.attempts == 3


def test_retry_beat_requeues_due_deliveries(org_ctx, endpoint):
    delivery = WebhookDelivery.objects.create(
        endpoint=endpoint, event="run.failed", payload={},
        status=DeliveryStatus.RETRYING, next_attempt_at=timezone.now(),
    )
    with mock.patch("apps.integrations.services.httpx.post") as fake_post:
        fake_post.return_value = httpx.Response(
            200, text="ok", request=httpx.Request("POST", endpoint.url)
        )
        summary = retry_pending_webhooks()
    assert summary["requeued"] == 1
    delivery.refresh_from_db()
    assert delivery.status == DeliveryStatus.DELIVERED


@pytest.mark.django_db(transaction=True)
def test_run_failure_emits_webhook(org_ctx, endpoint, account):
    """End to end: a failing run produces a signed run.failed delivery record."""
    import asyncio

    from apps.core.rbac import Role
    from apps.runs.engine import run_job
    from apps.runs.services import create_run

    workflow = make_workflow(org_ctx.org, org_ctx.admin, steps=[
        {"id": "s1", "type": "provider_action", "name": "always fails",
         "config": {"action": "noop", "simulate": {"permanent_error": True}}},
    ])
    with mock.patch("apps.integrations.services.httpx.post") as fake_post:
        fake_post.return_value = httpx.Response(
            200, text="ok", request=httpx.Request("POST", endpoint.url)
        )
        run = create_run(template=workflow, organization=org_ctx.org, accounts=[account],
                         user=org_ctx.admin, membership_role=Role.ADMIN)
        asyncio.run(run_job(run.jobs.get().id))
    delivery = WebhookDelivery.objects.filter(event="run.failed").first()
    assert delivery is not None


# ---------------------------------------------------------- inbound trigger
def test_inbound_trigger_requires_valid_token(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, trigger_type=TriggerType.WEBHOOK)
    client = Client()
    url = f"/webhooks/trigger/{workflow.pk}/WRONG-TOKEN/"
    response = client.post(url, data="{}", content_type="application/json")
    assert response.status_code == 404


def test_inbound_trigger_starts_run_with_explicit_targets(org_ctx, account):
    workflow = make_workflow(org_ctx.org, org_ctx.admin, trigger_type=TriggerType.WEBHOOK)
    client = Client()
    url = f"/webhooks/trigger/{workflow.pk}/{workflow.trigger_token}/"

    # explicit targets are mandatory
    response = client.post(url, data="{}", content_type="application/json")
    assert response.status_code == 400

    response = client.post(
        url,
        data=json.dumps({"account_ids": [account.id], "variables": {"x": 1},
                         "idempotency_key": "hook-1"}),
        content_type="application/json",
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["total_jobs"] == 1

    # replay with the same idempotency key is rejected
    response = client.post(
        url,
        data=json.dumps({"account_ids": [account.id], "idempotency_key": "hook-1"}),
        content_type="application/json",
    )
    assert response.status_code == 400


def test_manual_workflow_not_triggerable_via_webhook(org_ctx, workflow, account):
    client = Client()
    url = f"/webhooks/trigger/{workflow.pk}/{workflow.trigger_token}/"
    response = client.post(
        url, data=json.dumps({"account_ids": [account.id]}), content_type="application/json"
    )
    assert response.status_code == 404
