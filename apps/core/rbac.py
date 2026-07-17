"""Role-based access control.

Roles are per-organization (a user can be Owner in one org and Viewer in
another). Permissions are enforced in backend code — views, API, and services —
never only in templates.
"""
from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from rest_framework.permissions import BasePermission


class Role:
    OWNER = "owner"
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"

    CHOICES = [
        (OWNER, "Owner"),
        (ADMIN, "Admin"),
        (OPERATOR, "Operator"),
        (VIEWER, "Viewer"),
    ]
    ALL = [OWNER, ADMIN, OPERATOR, VIEWER]
    # Order matters: index = seniority (used for "cannot manage above you").
    SENIORITY = {OWNER: 3, ADMIN: 2, OPERATOR: 1, VIEWER: 0}


class Perm:
    """Named capabilities checked throughout the platform."""

    VIEW_DASHBOARD = "view_dashboard"
    VIEW_ACCOUNTS = "view_accounts"
    MANAGE_ACCOUNTS = "manage_accounts"
    MANAGE_GROUPS = "manage_groups"
    VIEW_WORKFLOWS = "view_workflows"
    MANAGE_WORKFLOWS = "manage_workflows"
    RUN_WORKFLOWS = "run_workflows"
    CONTROL_RUNS = "control_runs"
    APPROVE_RUNS = "approve_runs"
    MANAGE_SCHEDULES = "manage_schedules"
    VIEW_AUDIT = "view_audit"
    MANAGE_EGRESS = "manage_egress"
    MANAGE_API_KEYS = "manage_api_keys"
    MANAGE_WEBHOOKS = "manage_webhooks"
    MANAGE_MEMBERS = "manage_members"
    MANAGE_ORG = "manage_org"


_VIEW_ONLY = {
    Perm.VIEW_DASHBOARD,
    Perm.VIEW_ACCOUNTS,
    Perm.VIEW_WORKFLOWS,
}

_OPERATOR_EXTRA = {
    Perm.RUN_WORKFLOWS,
    Perm.CONTROL_RUNS,
}

_ADMIN_EXTRA = {
    Perm.MANAGE_ACCOUNTS,
    Perm.MANAGE_GROUPS,
    Perm.MANAGE_WORKFLOWS,
    Perm.APPROVE_RUNS,
    Perm.MANAGE_SCHEDULES,
    Perm.VIEW_AUDIT,
    Perm.MANAGE_EGRESS,
    Perm.MANAGE_API_KEYS,
    Perm.MANAGE_WEBHOOKS,
    Perm.MANAGE_MEMBERS,
}

_OWNER_EXTRA = {
    Perm.MANAGE_ORG,
}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    Role.VIEWER: frozenset(_VIEW_ONLY),
    Role.OPERATOR: frozenset(_VIEW_ONLY | _OPERATOR_EXTRA),
    Role.ADMIN: frozenset(_VIEW_ONLY | _OPERATOR_EXTRA | _ADMIN_EXTRA),
    Role.OWNER: frozenset(_VIEW_ONLY | _OPERATOR_EXTRA | _ADMIN_EXTRA | _OWNER_EXTRA),
}


def role_has_perm(role: str, perm: str) -> bool:
    return perm in ROLE_PERMISSIONS.get(role, frozenset())


def require_membership_perm(membership, perm: str) -> None:
    """Raise PermissionDenied unless *membership* grants *perm*."""
    if membership is None or not role_has_perm(membership.role, perm):
        raise PermissionDenied(f"Missing permission: {perm}")


def org_permission_required(perm: str):
    """View decorator: requires login, an active organization, and *perm*.

    Relies on ActiveOrganizationMiddleware having set request.organization and
    request.membership.
    """

    def decorator(view_func):
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("accounts:login")
            if getattr(request, "organization", None) is None:
                return redirect("orgs:switch")
            require_membership_perm(getattr(request, "membership", None), perm)
            return view_func(request, *args, **kwargs)

        wrapped.__name__ = getattr(view_func, "__name__", "wrapped")
        wrapped.__doc__ = view_func.__doc__
        return wrapped

    return decorator


def OrgPermission(perm: str):  # noqa: N802 - factory that looks like a class
    """DRF permission class factory bound to a named capability."""

    class _OrgPermission(BasePermission):
        message = f"Missing permission: {perm}"

        def has_permission(self, request, view):
            membership = getattr(request, "membership", None)
            return membership is not None and role_has_perm(membership.role, perm)

    _OrgPermission.__name__ = f"OrgPermission_{perm}"
    return _OrgPermission
