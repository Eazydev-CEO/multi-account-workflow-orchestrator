"""Failed-login tracking, lockout, and login rate limiting (Redis-backed).

Counters are tracked per-email AND per-IP so a distributed guessing attack on
one account and a single-source spray across accounts both trip controls.
"""
from __future__ import annotations

from django.conf import settings

from apps.core.redis import get_redis, rate_limit_check


def _keys(email: str, ip: str) -> list[str]:
    email = (email or "").strip().lower()[:200]
    ip = (ip or "unknown")[:64]
    return [f"loginfail:email:{email}", f"loginfail:ip:{ip}"]


def is_locked_out(email: str, ip: str) -> bool:
    client = get_redis()
    limit = settings.LOGIN_MAX_FAILURES
    for key in _keys(email, ip):
        value = client.get(key)
        if value is not None and int(value) >= limit:
            return True
    return False


def record_failure(email: str, ip: str) -> int:
    """Record a failed attempt; returns the max failure count seen."""
    client = get_redis()
    window = settings.LOGIN_LOCKOUT_MINUTES * 60
    worst = 0
    for key in _keys(email, ip):
        count = int(client.incr(key))
        client.expire(key, window)
        worst = max(worst, count)
    return worst


def clear_failures(email: str, ip: str) -> None:
    get_redis().delete(*_keys(email, ip))


def login_rate_allowed(ip: str) -> bool:
    return rate_limit_check(f"login:{ip or 'unknown'}", settings.LOGIN_RATE_LIMIT_PER_MINUTE, 60)
