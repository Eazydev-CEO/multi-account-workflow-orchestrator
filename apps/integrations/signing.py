"""Webhook payload signing / verification.

Signature header:  X-MAO-Signature: t=<unix_ts>,v1=<hex hmac>
Signed content:    f"{timestamp}.{raw_body}"  with HMAC-SHA256(endpoint secret)

Receivers should recompute the HMAC over the exact raw body and compare with
hmac.compare_digest, and reject stale timestamps (default tolerance 5 min).
"""
from __future__ import annotations

import hashlib
import hmac
import time


def sign_payload(secret: str, body: str, timestamp: int | None = None) -> tuple[str, int]:
    ts = int(timestamp if timestamp is not None else time.time())
    mac = hmac.new(secret.encode("utf-8"), f"{ts}.{body}".encode(), hashlib.sha256)
    return f"t={ts},v1={mac.hexdigest()}", ts


def verify_signature(secret: str, body: str, header: str, tolerance_seconds: int = 300) -> bool:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        ts = int(parts["t"])
        provided = parts["v1"]
    except (ValueError, KeyError, AttributeError):
        return False
    if abs(time.time() - ts) > tolerance_seconds:
        return False
    expected, _ = sign_payload(secret, body, timestamp=ts)
    expected_v1 = expected.split("v1=", 1)[1]
    return hmac.compare_digest(expected_v1, provided)
