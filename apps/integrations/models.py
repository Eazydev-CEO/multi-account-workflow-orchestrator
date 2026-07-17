import hashlib
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.encryption import EncryptedTextField
from apps.core.models import TimeStampedModel
from apps.orgs.models import Organization

API_KEY_PREFIX = "mao"

# Scopes an API key can hold. "read" covers all GETs; write scopes are
# resource-specific. Keys never grant more than the platform RBAC would allow
# an Admin — destructive org management is UI/owner-only by design.
API_SCOPES = [
    ("read", "Read all resources"),
    ("accounts:write", "Manage connected accounts"),
    ("groups:write", "Manage account groups"),
    ("runs:write", "Start and control runs"),
    ("approvals:write", "Decide approvals"),
]
VALID_SCOPES = {scope for scope, _ in API_SCOPES}


class ApiKey(TimeStampedModel):
    """Scoped API key. Only the SHA-256 hash is stored; the full key
    (mao_<prefix>_<secret>) is shown exactly once at creation."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="api_keys")
    name = models.CharField(max_length=120)
    prefix = models.CharField(max_length=12, unique=True)
    key_hash = models.CharField(max_length=64, editable=False)
    scopes = models.JSONField(default=list)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.name} ({API_KEY_PREFIX}_{self.prefix}_…)"

    # ------------------------------------------------------------- lifecycle
    @staticmethod
    def hash_secret(full_key: str) -> str:
        return hashlib.sha256(full_key.encode("utf-8")).hexdigest()

    @classmethod
    def issue(cls, *, organization, name: str, scopes: list[str], created_by=None,
              expires_at=None) -> tuple["ApiKey", str]:
        scopes = [s for s in scopes if s in VALID_SCOPES]
        prefix = secrets.token_hex(4)
        secret = secrets.token_urlsafe(32)
        full_key = f"{API_KEY_PREFIX}_{prefix}_{secret}"
        instance = cls.objects.create(
            organization=organization,
            name=name,
            prefix=prefix,
            key_hash=cls.hash_secret(full_key),
            scopes=scopes or ["read"],
            created_by=created_by,
            expires_at=expires_at,
        )
        return instance, full_key

    @property
    def is_active(self) -> bool:
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None and self.expires_at <= timezone.now():
            return False
        return True

    def has_scope(self, scope: str) -> bool:
        return scope in (self.scopes or [])

    @property
    def masked(self) -> str:
        return f"{API_KEY_PREFIX}_{self.prefix}_{'•' * 8}"


class WebhookEventType(models.TextChoices):
    RUN_COMPLETED = "run.completed", "Run completed"
    RUN_FAILED = "run.failed", "Run failed"
    ACCOUNT_DISCONNECTED = "account.disconnected", "Account disconnected"
    APPROVAL_REQUIRED = "approval.required", "Approval required"


class WebhookEndpoint(TimeStampedModel):
    """Outbound webhook destination. Payloads are HMAC-SHA256 signed with the
    endpoint secret (encrypted at rest)."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="webhooks")
    name = models.CharField(max_length=120)
    url = models.URLField()
    secret = EncryptedTextField()
    events = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} → {self.url}"

    def subscribes_to(self, event: str) -> bool:
        return event in (self.events or [])


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    DELIVERING = "delivering", "Delivering"
    DELIVERED = "delivered", "Delivered"
    RETRYING = "retrying", "Retrying"
    EXHAUSTED = "exhausted", "Exhausted"


class WebhookDelivery(TimeStampedModel):
    endpoint = models.ForeignKey(WebhookEndpoint, on_delete=models.CASCADE, related_name="deliveries")
    event = models.CharField(max_length=48, db_index=True)
    payload = models.JSONField()
    status = models.CharField(
        max_length=16, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING, db_index=True
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    response_status = models.IntegerField(null=True, blank=True)
    response_snippet = models.CharField(max_length=300, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "webhook deliveries"

    def __str__(self) -> str:
        return f"{self.event} → {self.endpoint.url} [{self.status}]"
