from django.shortcuts import render

from apps.core.rbac import Perm, org_permission_required
from apps.providers.health import provider_health
from apps.providers.registry import all_adapters


@org_permission_required(Perm.VIEW_DASHBOARD)
def integrations(request):
    """Provider Integrations page: registered adapters, capabilities, health."""
    from apps.connected.models import AccountStatus, ConnectedAccount

    rows = []
    for key, adapter in sorted(all_adapters().items()):
        accounts = ConnectedAccount.objects.filter(organization=request.organization, provider=key)
        rows.append(
            {
                "adapter": adapter,
                "health": provider_health(key),
                "account_count": accounts.count(),
                "active_count": accounts.filter(status=AccountStatus.ACTIVE).count(),
                "capabilities": adapter.get_capabilities(),
            }
        )
    return render(request, "providers/integrations.html", {"rows": rows})
