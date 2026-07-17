"""Built-in Demo Provider.

A fully safe, local-only adapter used for development, tests, and the load
test. It talks to nothing external — "API calls" are simulated latency plus
Redis bookkeeping — but it faithfully reproduces the behaviours the engine
must handle: latency, transient failures, permanent failures, HTTP 429 with
Retry-After, and idempotent replay.

Simulation knobs (per step, under ``step["config"]["simulate"]``):
    latency_ms        int | [min, max]     default [2, 10]
    fail_times        int                  fail the first N attempts per idempotency key
    fail_rate         float 0..1           random transient failure probability
    rate_limit_times  int                  return 429 for the first N attempts per key
    retry_after       float seconds        Retry-After value used with 429s (default 0.5)
    permanent_error   bool                 non-retryable failure
"""
from __future__ import annotations

import asyncio
import json
import random

from apps.core.redis import get_redis
from apps.providers.base import (
    ConnectionCheck,
    PermanentProviderError,
    ProviderAdapter,
    ProviderError,
    RateLimitedError,
    StepResult,
)
from apps.providers.registry import register

SIDE_EFFECTS_HASH = "demo:sideeffects"   # idempotency_key -> times actually executed
IDEMPOTENCY_PREFIX = "demo:idem:"        # cached results for replay
ATTEMPTS_PREFIX = "demo:attempts:"       # per-key attempt counters for fail_times


@register
class DemoProvider(ProviderAdapter):
    key = "demo"
    name = "Demo Provider"
    description = (
        "Safe built-in provider for local testing and load tests. Simulates an "
        "official API (latency, failures, rate limits) without any external calls."
    )
    max_concurrency = 200
    docs_url = ""

    CAPABILITIES = [
        "send_message",
        "fetch_metrics",
        "update_profile",
        "list_items",
        "noop",
    ]

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _simulate_config(step: dict) -> dict:
        return (step.get("config") or {}).get("simulate") or {}

    @staticmethod
    async def _sleep_latency(sim: dict) -> float:
        latency = sim.get("latency_ms", [2, 10])
        if isinstance(latency, (list, tuple)) and len(latency) == 2:
            ms = random.uniform(float(latency[0]), float(latency[1]))
        else:
            ms = float(latency)
        ms = max(0.0, min(ms, 10_000.0))
        await asyncio.sleep(ms / 1000.0)
        return ms

    # ---------------------------------------------------------------- interface
    async def validate_connection(self, account, credentials: dict) -> ConnectionCheck:
        await asyncio.sleep(random.uniform(0.002, 0.01))
        token = (credentials or {}).get("api_token", "")
        if not token or token == "invalid":
            return ConnectionCheck(ok=False, detail="Invalid or missing demo API token.")
        return ConnectionCheck(
            ok=True,
            detail="Demo connection OK.",
            account_identifier=getattr(account, "external_id", "") or "demo-account",
            capabilities=self.CAPABILITIES,
        )

    def get_capabilities(self) -> list[str]:
        return list(self.CAPABILITIES)

    async def execute_workflow_step(
        self, account, credentials: dict, step: dict, context: dict, idempotency_key: str
    ) -> StepResult:
        client = get_redis()
        sim = self._simulate_config(step)

        # Idempotent replay: if this key already produced a side effect, return
        # the cached result without executing again.
        cached = client.get(f"{IDEMPOTENCY_PREFIX}{idempotency_key}")
        if cached:
            result = json.loads(cached)
            return StepResult(ok=True, output=result, idempotent_replay=True)

        attempt = int(client.incr(f"{ATTEMPTS_PREFIX}{idempotency_key}"))
        client.expire(f"{ATTEMPTS_PREFIX}{idempotency_key}", 3600)

        await self._sleep_latency(sim)

        if sim.get("permanent_error"):
            raise PermanentProviderError("Demo permanent error (simulated).", status_code=400)

        rate_limit_times = int(sim.get("rate_limit_times", 0))
        if attempt <= rate_limit_times:
            raise RateLimitedError(
                "Demo rate limit (simulated 429).",
                retry_after=float(sim.get("retry_after", 0.5)),
            )

        fail_times = int(sim.get("fail_times", 0))
        if attempt <= fail_times:
            raise ProviderError(f"Demo transient failure (attempt {attempt}).", retryable=True)

        fail_rate = float(sim.get("fail_rate", 0.0))
        if fail_rate > 0 and random.random() < fail_rate:
            raise ProviderError("Demo random transient failure.", retryable=True)

        # The "side effect" — recorded exactly once per idempotency key.
        executed_times = client.hincrby(SIDE_EFFECTS_HASH, idempotency_key, 1)
        action = step.get("config", {}).get("action", "noop")
        output = {
            "action": action,
            "account": getattr(account, "external_id", ""),
            "attempt": attempt,
            "executed_times": int(executed_times),
            "echo": step.get("config", {}).get("params", {}),
        }
        client.set(f"{IDEMPOTENCY_PREFIX}{idempotency_key}", json.dumps(output), ex=3600)
        return StepResult(ok=True, output=output, detail=f"Executed {action}.")

    async def fetch_status(self, account, credentials: dict) -> dict:
        latency = random.uniform(0.002, 0.01)
        await asyncio.sleep(latency)
        return {"ok": True, "latency_ms": round(latency * 1000, 2)}

    async def revoke_connection(self, account, credentials: dict) -> bool:
        await asyncio.sleep(random.uniform(0.002, 0.008))
        return True

    # --------------------------------------------------------------- test hooks
    @staticmethod
    def duplicate_side_effects() -> dict[str, int]:
        """Idempotency keys whose side effect ran more than once (should be empty)."""
        client = get_redis()
        raw = client.hgetall(SIDE_EFFECTS_HASH) or {}
        return {k: int(v) for k, v in raw.items() if int(v) > 1}

    @staticmethod
    def total_side_effects() -> int:
        client = get_redis()
        raw = client.hgetall(SIDE_EFFECTS_HASH) or {}
        return sum(int(v) for v in raw.values())

    @staticmethod
    def reset_side_effects() -> None:
        client = get_redis()
        client.delete(SIDE_EFFECTS_HASH)
