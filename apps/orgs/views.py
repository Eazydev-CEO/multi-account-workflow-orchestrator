from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.audits.services import record_audit
from apps.core.http import get_client_ip
from apps.core.rbac import Perm, Role, org_permission_required, require_membership_perm
from apps.orgs import services
from apps.orgs.middleware import SESSION_KEY
from apps.orgs.models import Invitation, Membership


@login_required
@require_http_methods(["GET", "POST"])
def switch(request):
    """Organization switcher. GET lists orgs; POST activates one."""
    memberships = request.user.memberships.select_related("organization").filter(
        organization__is_active=True
    )
    if request.method == "POST":
        org_id = request.POST.get("organization_id")
        membership = memberships.filter(organization_id=org_id).first()
        if membership is None:
            raise PermissionDenied("You are not a member of that organization.")
        request.session[SESSION_KEY] = membership.organization_id
        messages.success(request, f"Switched to {membership.organization.name}.")
        return redirect("ui:dashboard")
    return render(request, "orgs/switch.html", {"memberships": memberships})


@login_required
@require_http_methods(["GET", "POST"])
def create(request):
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        if not (2 <= len(name) <= 120):
            messages.error(request, "Organization name must be 2–120 characters.")
        else:
            org = services.create_organization(name=name, owner=request.user)
            request.session[SESSION_KEY] = org.id
            messages.success(request, f"Organization '{org.name}' created.")
            return redirect("ui:dashboard")
    return render(request, "orgs/create.html")


@org_permission_required(Perm.VIEW_DASHBOARD)
def team(request):
    org = request.organization
    members = org.memberships.select_related("user").order_by("user__email")
    invitations = org.invitations.filter(accepted_at__isnull=True).order_by("-created_at")
    can_manage = request.membership.role in (Role.OWNER, Role.ADMIN)
    return render(
        request,
        "orgs/team.html",
        {
            "members": members,
            "invitations": [i for i in invitations if i.is_pending],
            "roles": Role.CHOICES,
            "can_manage": can_manage,
        },
    )


@org_permission_required(Perm.MANAGE_MEMBERS)
@require_http_methods(["POST"])
def invite(request):
    email = (request.POST.get("email") or "").strip().lower()
    role = request.POST.get("role", Role.VIEWER)
    if role not in Role.ALL:
        messages.error(request, "Invalid role.")
        return redirect("orgs:team")
    if role == Role.OWNER and request.membership.role != Role.OWNER:
        raise PermissionDenied("Only an Owner can invite another Owner.")
    if not email or "@" not in email:
        messages.error(request, "Enter a valid email address.")
        return redirect("orgs:team")
    if Membership.objects.filter(organization=request.organization, user__email__iexact=email).exists():
        messages.info(request, "That person is already a member.")
        return redirect("orgs:team")
    services.invite_member(request.organization, email, role, request.user)
    messages.success(request, f"Invitation sent to {email}.")
    return redirect("orgs:team")


@login_required
@require_http_methods(["GET", "POST"])
def accept_invite(request, token):
    invitation = get_object_or_404(Invitation, token=token)
    if not invitation.is_pending:
        return render(request, "orgs/invite_invalid.html", status=410)
    if request.user.email.lower() != invitation.email.lower():
        return render(
            request, "orgs/invite_wrong_account.html",
            {"invitation": invitation}, status=403,
        )
    if request.method == "POST":
        membership = services.accept_invitation(invitation, request.user)
        request.session[SESSION_KEY] = membership.organization_id
        messages.success(request, f"Welcome to {invitation.organization.name}!")
        return redirect("ui:dashboard")
    return render(request, "orgs/invite_accept.html", {"invitation": invitation})


def _guard_member_change(actor_membership: Membership, target: Membership) -> None:
    """No one may manage a member senior to themselves; only owners manage owners."""
    if Role.SENIORITY[target.role] >= Role.SENIORITY[actor_membership.role] and (
        actor_membership.user_id != target.user_id
    ):
        if actor_membership.role != Role.OWNER:
            raise PermissionDenied("You cannot manage a member with an equal or higher role.")


def _is_last_owner(membership: Membership) -> bool:
    return (
        membership.role == Role.OWNER
        and not Membership.objects.filter(organization=membership.organization, role=Role.OWNER)
        .exclude(pk=membership.pk)
        .exists()
    )


@org_permission_required(Perm.MANAGE_MEMBERS)
@require_http_methods(["POST"])
def change_role(request, membership_id):
    target = get_object_or_404(
        Membership.objects.select_related("user"),
        pk=membership_id, organization=request.organization,
    )
    new_role = request.POST.get("role")
    if new_role not in Role.ALL:
        messages.error(request, "Invalid role.")
        return redirect("orgs:team")
    _guard_member_change(request.membership, target)
    if new_role == Role.OWNER and request.membership.role != Role.OWNER:
        raise PermissionDenied("Only an Owner can grant the Owner role.")
    if _is_last_owner(target) and new_role != Role.OWNER:
        messages.error(request, "You cannot demote the last Owner.")
        return redirect("orgs:team")
    old_role = target.role
    target.role = new_role
    target.save(update_fields=["role", "updated_at"])
    record_audit(
        actor=request.user, organization=request.organization, action="org.role_changed",
        target=target, ip=get_client_ip(request),
        metadata={"member": target.user.email, "from": old_role, "to": new_role},
    )
    messages.success(request, f"{target.user.short_name} is now {new_role}.")
    return redirect("orgs:team")


@org_permission_required(Perm.MANAGE_MEMBERS)
@require_http_methods(["POST"])
def remove_member(request, membership_id):
    target = get_object_or_404(
        Membership.objects.select_related("user"),
        pk=membership_id, organization=request.organization,
    )
    _guard_member_change(request.membership, target)
    if _is_last_owner(target):
        messages.error(request, "You cannot remove the last Owner.")
        return redirect("orgs:team")
    record_audit(
        actor=request.user, organization=request.organization, action="org.member_removed",
        target=target, ip=get_client_ip(request), metadata={"member": target.user.email},
    )
    target.delete()
    messages.success(request, "Member removed.")
    return redirect("orgs:team")


@org_permission_required(Perm.MANAGE_MEMBERS)
@require_http_methods(["POST"])
def revoke_invite(request, invitation_id):
    invitation = get_object_or_404(
        Invitation, pk=invitation_id, organization=request.organization, accepted_at__isnull=True
    )
    record_audit(
        actor=request.user, organization=request.organization, action="org.invite_revoked",
        target=invitation, metadata={"email": invitation.email},
    )
    invitation.delete()
    messages.success(request, "Invitation revoked.")
    return redirect("orgs:team")


@org_permission_required(Perm.VIEW_DASHBOARD)
@require_http_methods(["GET", "POST"])
def settings_view(request):
    org = request.organization
    if request.method == "POST":
        require_membership_perm(request.membership, Perm.MANAGE_ORG)
        name = (request.POST.get("name") or "").strip()
        notes = request.POST.get("notes") or ""
        try:
            max_jobs = max(1, min(500, int(request.POST.get("max_concurrent_jobs") or 50)))
        except ValueError:
            max_jobs = org.max_concurrent_jobs
        if not (2 <= len(name) <= 120):
            messages.error(request, "Organization name must be 2–120 characters.")
        else:
            changed = {
                "name": [org.name, name],
                "max_concurrent_jobs": [org.max_concurrent_jobs, max_jobs],
            }
            org.name, org.notes, org.max_concurrent_jobs = name, notes, max_jobs
            org.save()
            record_audit(
                actor=request.user, organization=org, action="org.settings_updated",
                target=org, ip=get_client_ip(request),
                metadata={k: v for k, v in changed.items() if v[0] != v[1]},
            )
            messages.success(request, "Organization settings saved.")
            return redirect("orgs:settings")
    return render(request, "orgs/settings.html", {"org": org})
