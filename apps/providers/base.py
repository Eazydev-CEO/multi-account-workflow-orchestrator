"""Provider adapter contract.

COMPLIANCE BOUNDARY
-------------------
Adapters may only integrate official, documented provider APIs using approved
OAuth/API credentials for accounts the business owns or is authorized to
operate. The platform does not ship — and adapters must never implement —
browser automation of third-party platforms, CAPTCHA solving/bypassing,
credential harvesting, automated account creation, fingerprint spoofing,
rate-limit evasion, detection-evasion proxying, or scraping of private APIs.
Respect each provider's terms of service and rate limits; the engine treats
HTTP 429 + Retry-After as authoritative back-off signals.

Adding a real provider = subclass ProviderAdapter, implement the five methods
with official-API calls (httpx), and register it. Core workflow logic never
changes. See ARCHITECTURE.md ("Adding a provider").
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any


class ProviderError(Exception):
    """Base error for provider calls. retryable=False → fail fast."""

    def __init__(self, message: str, *, retryable: bool = True, status_code: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


class RateLimitedError(ProviderError):
    """Provider signalled 429 / quota exhaustion. Honoured, never evaded."""

    def __init__(self, message: str = "Rate limited", *, retry_after: float = 30.0):
        super().__init__(message, retryable=True, status_code=429)
        self.retry_after = max(0.0, float(retry_after))


class PermanentProviderError(ProviderError):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message, retryable=False, status_code=status_code)


@dataclass
class ConnectionCheck:
    ok: bool
    detail: str = ""
    account_identifier: str = ""
    capabilities: list[str] = field(default_factory=list)


@dataclass
class StepResult:
    ok: bool
    output: dict[str, Any] = field(default_factory=dict)
    detail: str = ""
    idempotent_replay: bool = False


class ProviderAdapter(abc.ABC):
    """Standard interface every provider integration must implement.

    Instances are stateless; per-call context (account, credentials, step
    config) is passed in. Credentials arrive already decrypted and must never
    be logged or embedded in outputs.
    """

    key: str = ""            # stable identifier, e.g. "demo"
    name: str = ""           # human label, e.g. "Demo Provider"
    description: str = ""
    # Hard cap on concurrent in-flight calls to this provider across the fleet;
    # workflow templates may configure lower limits, never higher.
    max_concurrency: int = 10
    # Documentation link to the provider's official API terms.
    docs_url: str = ""

    @abc.abstractmethod
    async def validate_connection(self, account, credentials: dict) -> ConnectionCheck:
        """Verify credentials work (e.g. GET /me). Cheap and side-effect free."""

    @abc.abstractmethod
    def get_capabilities(self) -> list[str]:
        """Capability flags this adapter supports (action names)."""

    @abc.abstractmethod
    async def execute_workflow_step(
        self, account, credentials: dict, step: dict, context: dict, idempotency_key: str
    ) -> StepResult:
        """Execute one workflow action. MUST be idempotent per idempotency_key:
        replaying the same key must not repeat the external side effect."""

    @abc.abstractmethod
    async def fetch_status(self, account, credentials: dict) -> dict:
        """Lightweight health/status probe for the account."""

    @abc.abstractmethod
    async def revoke_connection(self, account, credentials: dict) -> bool:
        """Revoke tokens/disconnect on the provider side where supported."""
