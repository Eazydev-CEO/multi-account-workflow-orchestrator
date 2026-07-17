"""REST API permissions: session users need the mapped role permission;
API keys need the mapped scope. Enforced on the backend for every endpoint."""
from __future__ import annotations

from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.core.rbac import role_has_perm
from apps.integrations.models import ApiKey


def ScopedOrgPermission(*, read_perm: str, write_perm: str, write_scope: str):  # noqa: N802
    """Permission factory. Reads require `read` scope (API key) or read_perm
    (session role); writes require write_scope / write_perm."""

    class _Permission(BasePermission):
        def has_permission(self, request, view):
            organization = getattr(request._request, "organization", None)
            if organization is None:
                return False
            api_key = getattr(request._request, "api_key", None)
            if isinstance(request.auth, ApiKey) or api_key is not None:
                key = api_key or request.auth
                if request.method in SAFE_METHODS:
                    return key.has_scope("read") or key.has_scope(write_scope)
                return key.has_scope(write_scope)
            membership = getattr(request._request, "membership", None)
            if membership is None:
                return False
            needed = read_perm if request.method in SAFE_METHODS else write_perm
            return role_has_perm(membership.role, needed)

    _Permission.__name__ = f"ScopedOrgPermission_{write_scope.replace(':', '_')}"
    return _Permission
