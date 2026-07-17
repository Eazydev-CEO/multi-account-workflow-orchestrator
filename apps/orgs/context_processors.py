from apps.core.rbac import ROLE_PERMISSIONS


def active_organization(request):
    """Expose the active org, the user's other orgs, and their permission set
    so templates can hide (never solely enforce) unauthorized actions."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    memberships = request.user.memberships.select_related("organization").filter(
        organization__is_active=True
    )
    membership = getattr(request, "membership", None)
    perms = ROLE_PERMISSIONS.get(membership.role, frozenset()) if membership else frozenset()
    return {
        "active_org": getattr(request, "organization", None),
        "active_membership": membership,
        "org_memberships": memberships,
        "org_perms": perms,
    }
