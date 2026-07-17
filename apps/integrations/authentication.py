"""API-key authentication for the REST API.

Header:  Authorization: Api-Key mao_<prefix>_<secret>

Only the SHA-256 hash of the full key is stored. Lookup is by prefix, then a
constant-time hash comparison. Successful authentication binds the request to
the key's organization; per-key rate limiting applies before any work happens.
"""
from __future__ import annotations

import hmac

from django.conf import settings
from django.utils import timezone
from rest_framework import authentication, exceptions

from apps.core.redis import rate_limit_check
from apps.integrations.models import ApiKey


class ApiKeyPrincipal:
    """Request principal for API-key calls (no human user attached)."""

    is_active = True
    is_authenticated = True
    is_anonymous = False
    is_staff = False
    is_superuser = False

    def __init__(self, api_key: ApiKey):
        self.api_key = api_key
        self.organization = api_key.organization
        self.pk = None
        self.email = f"apikey:{api_key.prefix}"

    def __str__(self) -> str:
        return f"ApiKey({self.api_key.name})"


class ApiKeyAuthentication(authentication.BaseAuthentication):
    keyword = "Api-Key"

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).decode("utf-8", errors="ignore")
        if not header or not header.lower().startswith(self.keyword.lower() + " "):
            return None
        raw_key = header[len(self.keyword) + 1:].strip()
        # Secrets are token_urlsafe and may themselves contain underscores.
        parts = raw_key.split("_", 2)
        if len(parts) != 3 or parts[0] != "mao" or not parts[2]:
            raise exceptions.AuthenticationFailed("Malformed API key.")
        prefix = parts[1]

        if not rate_limit_check(
            f"apikey:{prefix}", settings.API_AUTH_RATE_LIMIT_PER_MINUTE, 60
        ):
            raise exceptions.Throttled(detail="API key rate limit exceeded.")

        api_key = ApiKey.objects.select_related("organization").filter(prefix=prefix).first()
        if api_key is None or not hmac.compare_digest(api_key.key_hash, ApiKey.hash_secret(raw_key)):
            raise exceptions.AuthenticationFailed("Invalid API key.")
        if not api_key.is_active:
            raise exceptions.AuthenticationFailed("API key revoked or expired.")
        if not api_key.organization.is_active:
            raise exceptions.AuthenticationFailed("Organization is inactive.")

        ApiKey.objects.filter(pk=api_key.pk).update(last_used_at=timezone.now())
        principal = ApiKeyPrincipal(api_key)
        # Bind org for downstream org-scoped queryset filtering.
        request._request.organization = api_key.organization
        request._request.membership = None
        request._request.api_key = api_key
        return (principal, api_key)

    def authenticate_header(self, request):
        return self.keyword
