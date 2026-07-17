"""Redis primitives: distributed locks, concurrency slots, rate limits, circuit breaker.

A single synchronous redis-py client is shared process-wide. The AsyncIO engine
calls these helpers via ``asyncio.to_thread`` so the event loop never blocks on
network I/O. Tests run against fakeredis (REDIS_USE_FAKE) with identical
semantics for every operation used here.
"""
from __future__ import annotations

import secrets
import time

from django.conf import settings

_client = None


def get_redis():
    """Process-wide Redis client (fakeredis when settings.REDIS_USE_FAKE)."""
    global _client
    if _client is None:
        if getattr(settings, "REDIS_USE_FAKE", False):
            import fakeredis

            # server is module-level so every consumer in-process shares state.
            _client = fakeredis.FakeStrictRedis(decode_responses=True)
        else:
            import redis

            _client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    return _client


def reset_client() -> None:
    """Testing hook: drop the cached client (e.g. between fakeredis servers)."""
    global _client
    _client = None


# ---------------------------------------------------------------------------
# Distributed lock
# ---------------------------------------------------------------------------
class LockNotAcquired(Exception):
    pass


class DistributedLock:
    """Redis SET-NX lock with owner token and TTL.

    Usage:
        with DistributedLock(f"account:{pk}", ttl=300) as acquired:
            if not acquired: ...   # someone else holds it
    or strict:
        with DistributedLock(key, ttl=300, blocking_timeout=5, strict=True): ...
    """

    def __init__(
        self,
        key: str,
        ttl: int = 300,
        blocking_timeout: float = 0.0,
        strict: bool = False,
        poll_interval: float = 0.05,
    ):
        self.key = f"lock:{key}"
        self.ttl = ttl
        self.blocking_timeout = blocking_timeout
        self.strict = strict
        self.poll_interval = poll_interval
        self.token = secrets.token_hex(16)
        self.acquired = False

    def acquire(self) -> bool:
        client = get_redis()
        deadline = time.monotonic() + self.blocking_timeout
        while True:
            if client.set(self.key, self.token, nx=True, ex=self.ttl):
                self.acquired = True
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.poll_interval)

    def release(self) -> None:
        if not self.acquired:
            return
        client = get_redis()
        # Compare-and-delete: never release a lock someone else re-acquired
        # after our TTL expired.
        with client.pipeline() as pipe:
            try:
                pipe.watch(self.key)
                if pipe.get(self.key) == self.token:
                    pipe.multi()
                    pipe.delete(self.key)
                    pipe.execute()
                else:
                    pipe.unwatch()
            except Exception:
                pass
        self.acquired = False

    def refresh(self) -> bool:
        """Extend TTL while still holding the lock (long-running jobs)."""
        client = get_redis()
        if client.get(self.key) == self.token:
            client.expire(self.key, self.ttl)
            return True
        return False

    def __enter__(self):
        ok = self.acquire()
        if self.strict and not ok:
            raise LockNotAcquired(self.key)
        return ok

    def __exit__(self, *exc):
        self.release()
        return False


# ---------------------------------------------------------------------------
# Concurrency slots (bounded counters)
# ---------------------------------------------------------------------------
class ConcurrencySlot:
    """Bounded counter used to enforce per-provider / per-account / per-org /
    per-workflow concurrency limits across all workers.

    INCR first, then check the bound; on overflow DECR back and report failure.
    The key carries a TTL so crashed workers cannot leak slots forever — running
    jobs refresh it on every heartbeat.
    """

    TTL = 600  # safety valve; refreshed while work is active

    def __init__(self, key: str, limit: int):
        self.key = f"slots:{key}"
        self.limit = max(1, int(limit))
        self.held = False

    def acquire(self) -> bool:
        client = get_redis()
        current = client.incr(self.key)
        client.expire(self.key, self.TTL)
        if current > self.limit:
            client.decr(self.key)
            return False
        self.held = True
        return True

    def release(self) -> None:
        if not self.held:
            return
        client = get_redis()
        value = client.decr(self.key)
        if value is not None and int(value) < 0:
            client.set(self.key, 0, ex=self.TTL)
        self.held = False

    def refresh(self) -> None:
        if self.held:
            get_redis().expire(self.key, self.TTL)

    @staticmethod
    def current(key: str) -> int:
        value = get_redis().get(f"slots:{key}")
        return int(value) if value else 0


def acquire_slots(slots: list[ConcurrencySlot]) -> bool:
    """Acquire all-or-nothing; releases partial acquisitions on failure."""
    taken: list[ConcurrencySlot] = []
    for slot in slots:
        if slot.acquire():
            taken.append(slot)
        else:
            for held in taken:
                held.release()
            return False
    return True


def release_slots(slots: list[ConcurrencySlot]) -> None:
    for slot in slots:
        slot.release()


# ---------------------------------------------------------------------------
# Rate limiting (fixed window)
# ---------------------------------------------------------------------------
def rate_limit_check(key: str, limit: int, window_seconds: int = 60) -> bool:
    """Return True if the call is allowed, False if the limit is exhausted."""
    client = get_redis()
    bucket = f"rl:{key}:{int(time.time() // window_seconds)}"
    count = client.incr(bucket)
    client.expire(bucket, window_seconds + 5)
    return int(count) <= limit


def rate_limit_remaining(key: str, limit: int, window_seconds: int = 60) -> int:
    client = get_redis()
    bucket = f"rl:{key}:{int(time.time() // window_seconds)}"
    used = client.get(bucket)
    return max(0, limit - int(used or 0))


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
class CircuitBreaker:
    """Per-scope circuit breaker (scope is usually a provider key).

    closed  -> normal operation; failures increment a counter.
    open    -> after N consecutive failures; calls are refused until cooldown.
    half-open -> after cooldown one probe call is allowed through; success
                 closes the circuit, failure re-opens it.
    """

    def __init__(self, scope: str, threshold: int | None = None, cooldown: int | None = None):
        self.scope = scope
        self.threshold = threshold or settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD
        self.cooldown = cooldown or settings.CIRCUIT_BREAKER_COOLDOWN_SECONDS
        self._failures_key = f"cb:{scope}:failures"
        self._opened_key = f"cb:{scope}:opened_at"
        self._probe_key = f"cb:{scope}:probe"

    def state(self) -> str:
        client = get_redis()
        opened_at = client.get(self._opened_key)
        if opened_at is None:
            return "closed"
        if time.time() - float(opened_at) >= self.cooldown:
            return "half-open"
        return "open"

    def allow_request(self) -> bool:
        state = self.state()
        if state == "closed":
            return True
        if state == "open":
            return False
        # half-open: allow exactly one concurrent probe
        client = get_redis()
        return bool(client.set(self._probe_key, "1", nx=True, ex=self.cooldown))

    def record_success(self) -> None:
        client = get_redis()
        client.delete(self._failures_key, self._opened_key, self._probe_key)

    def record_failure(self) -> None:
        client = get_redis()
        failures = int(client.incr(self._failures_key))
        client.expire(self._failures_key, max(self.cooldown * 10, 300))
        if failures >= self.threshold:
            client.set(self._opened_key, str(time.time()), ex=max(self.cooldown * 10, 300))
            client.delete(self._probe_key)

    def failures(self) -> int:
        value = get_redis().get(self._failures_key)
        return int(value) if value else 0
