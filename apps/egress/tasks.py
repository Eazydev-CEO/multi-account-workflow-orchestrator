"""Egress profile health checks (beat: every 5 minutes)."""
import httpx
from celery import shared_task
from django.utils import timezone

from apps.egress.models import EgressHealth, EgressProfile


def check_profile(profile: EgressProfile) -> None:
    """Probe the profile's internal health endpoint (owned infrastructure).

    No URL configured → health is 'unknown' (never guessed)."""
    now = timezone.now()
    if not profile.health_check_url:
        profile.health_status = EgressHealth.UNKNOWN
        profile.last_checked_at = now
        profile.last_check_detail = "No health check URL configured."
        profile.save(update_fields=["health_status", "last_checked_at", "last_check_detail", "updated_at"])
        return
    try:
        response = httpx.get(profile.health_check_url, timeout=5.0)
        if response.status_code < 400:
            profile.health_status = EgressHealth.HEALTHY
            profile.last_check_detail = f"HTTP {response.status_code}"
        elif response.status_code < 500:
            profile.health_status = EgressHealth.DEGRADED
            profile.last_check_detail = f"HTTP {response.status_code}"
        else:
            profile.health_status = EgressHealth.DOWN
            profile.last_check_detail = f"HTTP {response.status_code}"
    except httpx.HTTPError as exc:
        profile.health_status = EgressHealth.DOWN
        profile.last_check_detail = f"Unreachable: {exc.__class__.__name__}"
    profile.last_checked_at = now
    profile.save(update_fields=["health_status", "last_checked_at", "last_check_detail", "updated_at"])


@shared_task
def check_all_egress_profiles():
    checked = 0
    for profile in EgressProfile.objects.filter(is_active=True):
        check_profile(profile)
        checked += 1
    return {"checked": checked}
