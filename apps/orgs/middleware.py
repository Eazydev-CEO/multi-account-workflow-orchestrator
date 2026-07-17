"""Resolves the active organization for the current request.

Sets:
    request.organization  — active Organization or None
    request.membership    — the user's Membership in it (with role) or None

The active org id lives in the session; if missing/invalid the first
membership becomes active. All org-scoped queries MUST filter through
request.organization (see apps.core docs) to prevent cross-org access.
"""
SESSION_KEY = "active_org_id"


class ActiveOrganizationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.organization = None
        request.membership = None

        if request.user.is_authenticated:
            memberships = request.user.memberships.select_related("organization").filter(
                organization__is_active=True
            )
            active_id = request.session.get(SESSION_KEY)
            membership = None
            if active_id:
                membership = next(
                    (m for m in memberships if m.organization_id == active_id), None
                )
            if membership is None:
                membership = memberships.first()
                if membership is not None:
                    request.session[SESSION_KEY] = membership.organization_id
            if membership is not None:
                request.organization = membership.organization
                request.membership = membership

        return self.get_response(request)
