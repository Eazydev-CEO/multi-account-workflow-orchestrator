import json

from django.conf import settings
from django.db import models

from apps.core.encryption import EncryptedTextField
from apps.core.models import TimeStampedModel
from apps.core.redaction import mask_identifier
from apps.orgs.models import Organization


class AccountStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    PAUSED = "paused", "Paused"
    NEEDS_ATTENTION = "needs_attention", "Needs Attention"
    DISCONNECTED = "disconnected", "Disconnected"
    ARCHIVED = "archived", "Archived"


class AccountHealth(models.TextChoices):
    HEALTHY = "healthy", "Healthy"
    DEGRADED = "degraded", "Degraded"
    FAILING = "failing", "Failing"
    UNKNOWN = "unknown", "Unknown"


class ConnectedAccount(TimeStampedModel):
    """A business account the organization owns/controls, connected through an
    approved provider integration with OAuth/API credentials.

    Credentials are encrypted at rest (Fernet) and are NEVER exposed through
    the UI, API serializers, logs, or audit metadata — only a masked hint.
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="accounts")
    name = models.CharField(max_length=160)
    provider = models.CharField(max_length=64, db_index=True)
    external_id = models.CharField(
        max_length=190,
        help_text="Account identifier on the provider side (e.g. workspace id).",
    )
    status = models.CharField(
        max_length=24, choices=AccountStatus.choices, default=AccountStatus.ACTIVE, db_index=True
    )
    health = models.CharField(
        max_length=16, choices=AccountHealth.choices, default=AccountHealth.UNKNOWN, db_index=True
    )
    capabilities = models.JSONField(default=list, blank=True)
    tags = models.JSONField(default=list, blank=True)
    # Encrypted JSON blob: {"api_token": ..., "refresh_token": ..., ...}
    credentials = EncryptedTextField(blank=True, default="")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "provider", "external_id"],
                name="uniq_account_org_provider_external",
            )
        ]
        indexes = [models.Index(fields=["organization", "status"])]

    def __str__(self) -> str:
        return f"{self.name} ({self.provider})"

    # ------------------------------------------------------------- credentials
    def set_credentials(self, data: dict) -> None:
        self.credentials = json.dumps(data or {})

    def get_credentials(self) -> dict:
        if not self.credentials:
            return {}
        try:
            return json.loads(self.credentials)
        except (TypeError, ValueError):
            return {}

    @property
    def credential_hint(self) -> str:
        """Safe display hint, e.g. ****abcd — never the secret itself."""
        token = self.get_credentials().get("api_token", "")
        return mask_identifier(token) if token else ""

    @property
    def is_runnable(self) -> bool:
        return self.status == AccountStatus.ACTIVE


class AccountGroup(TimeStampedModel):
    """Named targeting group. Static members plus optional dynamic filters
    (provider/status/health/tags/capability) resolved at run time."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="account_groups")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    accounts = models.ManyToManyField(ConnectedAccount, blank=True, related_name="groups")
    is_dynamic = models.BooleanField(default=False)
    # {"provider": "demo", "status": ["active"], "health": ["healthy"],
    #  "tags": ["premium"], "capability": "send_message"}
    filters = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="uniq_group_org_name")
        ]

    def __str__(self) -> str:
        return self.name

    def resolve_accounts(self):
        """Return the queryset of accounts this group currently targets."""
        if not self.is_dynamic:
            return self.accounts.all()
        qs = ConnectedAccount.objects.filter(organization=self.organization)
        spec = self.filters or {}
        if spec.get("provider"):
            qs = qs.filter(provider=spec["provider"])
        if spec.get("status"):
            qs = qs.filter(status__in=spec["status"])
        if spec.get("health"):
            qs = qs.filter(health__in=spec["health"])
        tags = spec.get("tags") or []
        capability = spec.get("capability") or ""
        if tags or capability:
            # JSON containment lookups are PostgreSQL-only; filter in Python so
            # the same code runs on the SQLite dev fallback.
            ids = [
                account.id
                for account in qs.only("id", "tags", "capabilities")
                if all(tag in (account.tags or []) for tag in tags)
                and (not capability or capability in (account.capabilities or []))
            ]
            qs = ConnectedAccount.objects.filter(id__in=ids)
        return qs
