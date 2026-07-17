"""Inbound event/webhook trigger for workflows.

POST /webhooks/trigger/<template_id>/<token>/
Body: {"account_ids": [..] | "group_id": N, "variables": {...},
       "idempotency_key": "optional-dedupe-key"}

The per-workflow token authenticates the caller (constant-time compare) and
the endpoint is rate limited. Targets must be explicit — a webhook can never
implicitly fan out to every account.
"""
from __future__ import annotations

import hmac
import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from apps.connected.models import AccountGroup, ConnectedAccount
from apps.core.http import get_client_ip
from apps.core.redis import rate_limit_check
from apps.runs.services import RunCreationError, start_run
from apps.workflows.models import TriggerType, WorkflowTemplate

WEBHOOK_TRIGGER_RATE_LIMIT = 30  # per template per minute


@csrf_exempt
@require_http_methods(["POST"])
def trigger_workflow(request, template_id: int, token: str):
    template = (
        WorkflowTemplate.objects.select_related("organization")
        .filter(pk=template_id, trigger_type=TriggerType.WEBHOOK)
        .first()
    )
    # Uniform 404 for unknown template OR bad token — no information leak.
    if template is None or not hmac.compare_digest(template.trigger_token, token):
        return JsonResponse({"detail": "Not found."}, status=404)

    if not rate_limit_check(f"hooktrigger:{template_id}", WEBHOOK_TRIGGER_RATE_LIMIT, 60):
        return JsonResponse({"detail": "Rate limit exceeded."}, status=429)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
        if not isinstance(payload, dict):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"detail": "Body must be a JSON object."}, status=400)

    organization = template.organization
    accounts: list[ConnectedAccount] = []
    if payload.get("group_id"):
        group = AccountGroup.objects.filter(
            organization=organization, pk=payload["group_id"]
        ).first()
        if group is None:
            return JsonResponse({"detail": "Unknown group_id."}, status=400)
        accounts = list(group.resolve_accounts())
    elif payload.get("account_ids"):
        if not isinstance(payload["account_ids"], list):
            return JsonResponse({"detail": "account_ids must be a list."}, status=400)
        accounts = list(
            ConnectedAccount.objects.filter(
                organization=organization, id__in=payload["account_ids"][:500]
            )
        )
    else:
        return JsonResponse(
            {"detail": "Provide account_ids or group_id explicitly."}, status=400
        )

    variables = payload.get("variables") or {}
    if not isinstance(variables, dict):
        return JsonResponse({"detail": "variables must be an object."}, status=400)

    try:
        run = start_run(
            template=template,
            organization=organization,
            accounts=accounts,
            user=None,
            trigger="webhook",
            variables=variables,
            idempotency_key=(str(payload.get("idempotency_key"))[:64] or None)
            if payload.get("idempotency_key") else None,
        )
    except RunCreationError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)

    from apps.audits.services import record_audit

    record_audit(
        actor=None, organization=organization, action="run.webhook_triggered",
        target=run, ip=get_client_ip(request),
        metadata={"workflow": template.name, "accounts": run.total_jobs},
    )
    return JsonResponse(
        {"run_id": run.pk, "status": run.status, "total_jobs": run.total_jobs}, status=201
    )
