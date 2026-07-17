"""RBAC matrix + cross-organization isolation (IDOR prevention)."""
import pytest
from django.urls import reverse

from apps.core.rbac import Perm, Role, role_has_perm
from tests.conftest import make_account

pytestmark = pytest.mark.django_db


def test_role_permission_matrix():
    assert role_has_perm(Role.OWNER, Perm.MANAGE_ORG)
    assert role_has_perm(Role.OWNER, Perm.APPROVE_RUNS)
    assert role_has_perm(Role.ADMIN, Perm.MANAGE_ACCOUNTS)
    assert role_has_perm(Role.ADMIN, Perm.APPROVE_RUNS)
    assert not role_has_perm(Role.ADMIN, Perm.MANAGE_ORG)
    assert role_has_perm(Role.OPERATOR, Perm.RUN_WORKFLOWS)
    assert not role_has_perm(Role.OPERATOR, Perm.MANAGE_ACCOUNTS)
    assert not role_has_perm(Role.OPERATOR, Perm.APPROVE_RUNS)
    assert role_has_perm(Role.VIEWER, Perm.VIEW_DASHBOARD)
    assert not role_has_perm(Role.VIEWER, Perm.RUN_WORKFLOWS)


def test_viewer_cannot_open_manage_pages(org_ctx):
    client = org_ctx.client_for(Role.VIEWER)
    assert client.get(reverse("connected:create")).status_code == 403
    assert client.get(reverse("workflows:create")).status_code == 403
    assert client.get(reverse("runs:start")).status_code == 403


def test_operator_cannot_manage_accounts_or_decide_approvals(org_ctx, account):
    client = org_ctx.client_for(Role.OPERATOR)
    assert client.get(reverse("connected:create")).status_code == 403
    response = client.post(reverse("connected:disconnect", args=[account.pk]))
    assert response.status_code == 403


def test_admin_can_open_manage_pages(org_ctx):
    client = org_ctx.client_for(Role.ADMIN)
    assert client.get(reverse("connected:create")).status_code == 200
    assert client.get(reverse("workflows:create")).status_code == 200


def test_cross_org_object_access_denied(org_ctx, other_org):
    """A member of org A must get 404 (not 200, not 403-leak) for org B objects."""
    foreign_account = make_account(other_org.org, name="Foreign")
    client = org_ctx.client_for(Role.OWNER)
    assert client.get(reverse("connected:detail", args=[foreign_account.pk])).status_code == 404
    assert client.post(reverse("connected:disconnect", args=[foreign_account.pk])).status_code == 404


def test_org_switcher_rejects_non_member(org_ctx, other_org):
    client = org_ctx.client_for(Role.OWNER)
    response = client.post(reverse("orgs:switch"), {"organization_id": other_org.org.id})
    assert response.status_code == 403


def test_account_list_only_shows_own_org(org_ctx, other_org):
    make_account(org_ctx.org, name="Mine")
    make_account(other_org.org, name="Theirs")
    client = org_ctx.client_for(Role.VIEWER)
    response = client.get(reverse("connected:list"))
    content = response.content.decode()
    assert "Mine" in content
    assert "Theirs" not in content


def test_last_owner_cannot_be_demoted_or_removed(org_ctx):
    from apps.orgs.models import Membership

    owner_membership = Membership.objects.get(organization=org_ctx.org, user=org_ctx.owner)
    client = org_ctx.client_for(Role.OWNER)
    client.post(reverse("orgs:change_role", args=[owner_membership.pk]), {"role": "admin"})
    owner_membership.refresh_from_db()
    assert owner_membership.role == Role.OWNER

    client.post(reverse("orgs:remove_member", args=[owner_membership.pk]))
    assert Membership.objects.filter(pk=owner_membership.pk).exists()


def test_admin_cannot_grant_owner(org_ctx):
    from apps.orgs.models import Membership

    viewer_membership = Membership.objects.get(organization=org_ctx.org, user=org_ctx.viewer)
    client = org_ctx.client_for(Role.ADMIN)
    response = client.post(
        reverse("orgs:change_role", args=[viewer_membership.pk]), {"role": "owner"}
    )
    assert response.status_code == 403
    viewer_membership.refresh_from_db()
    assert viewer_membership.role == Role.VIEWER


def test_role_change_is_audited(org_ctx):
    from apps.audits.models import AuditLog
    from apps.orgs.models import Membership

    viewer_membership = Membership.objects.get(organization=org_ctx.org, user=org_ctx.viewer)
    client = org_ctx.client_for(Role.OWNER)
    client.post(reverse("orgs:change_role", args=[viewer_membership.pk]), {"role": "operator"})
    entry = AuditLog.objects.filter(action="org.role_changed").first()
    assert entry is not None
    assert entry.metadata["to"] == "operator"
