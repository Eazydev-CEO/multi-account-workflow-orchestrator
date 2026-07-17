"""Audit recording. Import `record_audit` — the only way audits are written.

Metadata passes through the redaction layer, so even a mistaken call like
record_audit(..., metadata={"api_token": "..."} ) stores "[REDACTED]".
"""
from __future__ import annotations

import logging

from apps.core.redaction import redact

logger = logging.getLogger("orchestrator.audit")


def record_audit(
    *, actor, organization, action: str, target=None, ip: str = "", metadata: dict | None = None
):
    from apps.audits.models import AuditLog

    target_type = ""
    target_id = ""
    target_label = ""
    if target is not None:
        target_type = target.__class__.__name__
        target_id = str(getattr(target, "pk", "") or "")
        target_label = str(target)[:200]

    entry = AuditLog.objects.create(
        organization=organization,
        actor=actor if getattr(actor, "pk", None) else None,
        actor_label=(getattr(actor, "email", "") or str(actor or ""))[:200],
        action=action[:100],
        target_type=target_type,
        target_id=target_id,
        target_label=target_label,
        ip_address=ip[:64],
        metadata=redact(metadata or {}),
    )
    logger.info("audit action=%s actor=%s org=%s target=%s", action,
                entry.actor_label or "system", getattr(organization, "pk", None), target_label)
    return entry
