"""Connected-account lifecycle operations (validated, audited, notified)."""
from __future__ import annotations

import asyncio

from django.utils import timezone

from apps.audits.services import record_audit
from apps.connected.models import AccountHealth, AccountStatus, ConnectedAccount
from apps.providers.registry import get_adapter


def run_connection_check(account: ConnectedAccount) -> tuple[bool, str]:
    """Synchronously validate credentials via the provider adapter and update
    health/status fields. Returns (ok, detail)."""
    adapter = get_adapter(account.provider)
    try:
        check = asyncio.run(adapter.validate_connection(account, account.get_credentials()))
    except Exception as exc:  # adapter bug or transport error — never crash the UI
        check_ok, detail = False, f"Connection check error: {exc.__class__.__name__}"
    else:
        check_ok, detail = check.ok, check.detail
        if check.ok and check.capabilities:
            account.capabilities = check.capabilities

    now = timezone.now()
    if check_ok:
        account.health = AccountHealth.HEALTHY
        account.last_synced_at = now
        account.last_error = ""
        if account.status == AccountStatus.NEEDS_ATTENTION:
            account.status = AccountStatus.ACTIVE
    else:
        account.health = AccountHealth.FAILING
        account.last_failure_at = now
        account.last_error = detail[:300]
        if account.status == AccountStatus.ACTIVE:
            account.status = AccountStatus.NEEDS_ATTENTION
    account.save()
    return check_ok, detail


def connect_account(*, organization, user, name, provider, external_id, credentials, notes="", tags=None):
    account = ConnectedAccount(
        organization=organization,
        name=name,
        provider=provider,
        external_id=external_id,
        notes=notes,
        tags=tags or [],
        created_by=user,
    )
    account.set_credentials(credentials)
    account.save()
    ok, detail = run_connection_check(account)
    record_audit(
        actor=user, organization=organization, action="account.connected",
        target=account, metadata={"provider": provider, "validated": ok},
    )
    return account, ok, detail


def reconnect_account(account: ConnectedAccount, user, credentials: dict | None = None):
    if credentials:
        account.set_credentials(credentials)
        account.save(update_fields=["credentials", "updated_at"])
    ok, detail = run_connection_check(account)
    if ok and account.status in (AccountStatus.DISCONNECTED, AccountStatus.NEEDS_ATTENTION):
        account.status = AccountStatus.ACTIVE
        account.save(update_fields=["status", "updated_at"])
    record_audit(
        actor=user, organization=account.organization, action="account.reconnected",
        target=account, metadata={"validated": ok},
    )
    return ok, detail


def disconnect_account(account: ConnectedAccount, user):
    """Deactivate: revoke on the provider side where supported, drop credentials."""
    adapter = get_adapter(account.provider)
    try:
        asyncio.run(adapter.revoke_connection(account, account.get_credentials()))
    except Exception:
        pass  # provider-side revoke is best effort; we always drop local tokens
    account.set_credentials({})
    account.status = AccountStatus.DISCONNECTED
    account.health = AccountHealth.UNKNOWN
    account.save()
    record_audit(
        actor=user, organization=account.organization, action="account.disconnected", target=account,
    )
    from apps.notifications.services import notify_account_disconnected

    notify_account_disconnected(account)


def set_account_status(account: ConnectedAccount, user, status: str):
    old = account.status
    account.status = status
    account.save(update_fields=["status", "updated_at"])
    record_audit(
        actor=user, organization=account.organization, action="account.status_changed",
        target=account, metadata={"from": old, "to": status},
    )
