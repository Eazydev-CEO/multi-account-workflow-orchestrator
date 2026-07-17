from django.db import models

from apps.core.models import TimeStampedModel
from apps.orgs.models import Organization


class RouteType(models.TextChoices):
    DIRECT = "direct", "Direct"
    COMPANY_GATEWAY = "company_gateway", "Company Gateway"
    SITE_VPN = "site_vpn", "Site-to-Site VPN"
    CLOUD_NAT = "cloud_nat", "Cloud NAT"


class EgressHealth(models.TextChoices):
    HEALTHY = "healthy", "Healthy"
    DEGRADED = "degraded", "Degraded"
    DOWN = "down", "Down"
    UNKNOWN = "unknown", "Unknown"


class EgressProfile(TimeStampedModel):
    """Approved network routing for infrastructure the company owns/operates.

    COMPLIANCE: Egress profiles exist for policy-controlled, auditable routing
    of outbound API traffic through the organization's own network
    infrastructure (e.g. a fixed corporate gateway whose IP is allow-listed
    with a provider). They are NOT an anonymization, anti-detection, or
    ban-evasion mechanism, and the platform records which profile served each
    run precisely so traffic stays attributable.
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="egress_profiles")
    name = models.CharField(max_length=120)
    region = models.CharField(max_length=64, blank=True)
    route_type = models.CharField(max_length=24, choices=RouteType.choices, default=RouteType.DIRECT)
    health_status = models.CharField(
        max_length=16, choices=EgressHealth.choices, default=EgressHealth.UNKNOWN
    )
    # Provider keys this profile is approved for.
    assigned_providers = models.JSONField(default=list, blank=True)
    # Optional internal health endpoint (owned infrastructure only).
    health_check_url = models.URLField(blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_check_detail = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "name"], name="uniq_egress_org_name")
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_route_type_display()})"


def select_profile_for(organization, provider_key: str) -> EgressProfile | None:
    """Deterministic profile selection for a run: the first active, healthy(ish)
    profile assigned to this provider. Recorded on the run for auditability."""
    candidates = (
        EgressProfile.objects.filter(organization=organization, is_active=True)
        .exclude(health_status=EgressHealth.DOWN)
        .order_by("name")
    )
    for profile in candidates:
        if provider_key in (profile.assigned_providers or []):
            return profile
    return None
