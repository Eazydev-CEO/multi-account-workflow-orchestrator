"""Provider health, derived from the circuit breaker + rolling failure stats."""
from __future__ import annotations

from apps.core.redis import CircuitBreaker, get_redis


def provider_breaker(provider_key: str) -> CircuitBreaker:
    return CircuitBreaker(f"provider:{provider_key}")


def record_provider_result(provider_key: str, ok: bool) -> None:
    breaker = provider_breaker(provider_key)
    client = get_redis()
    if ok:
        breaker.record_success()
        client.incr(f"stats:provider:{provider_key}:ok")
    else:
        breaker.record_failure()
        client.incr(f"stats:provider:{provider_key}:fail")


def provider_health(provider_key: str) -> dict:
    breaker = provider_breaker(provider_key)
    client = get_redis()
    state = breaker.state()
    ok_count = int(client.get(f"stats:provider:{provider_key}:ok") or 0)
    fail_count = int(client.get(f"stats:provider:{provider_key}:fail") or 0)
    status = {"closed": "healthy", "half-open": "degraded", "open": "failing"}[state]
    if ok_count == 0 and fail_count == 0:
        status = "unknown"
    return {
        "provider": provider_key,
        "status": status,
        "circuit": state,
        "consecutive_failures": breaker.failures(),
        "total_ok": ok_count,
        "total_failed": fail_count,
    }
