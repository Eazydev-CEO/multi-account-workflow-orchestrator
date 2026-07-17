from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.core.rbac import Role
from apps.orgs.models import Invitation, Membership, Organization


@transaction.atomic
def create_organization(name: str, owner) -> Organization:
    org = Organization.objects.create(name=name)
    Membership.objects.create(organization=org, user=owner, role=Role.OWNER)
    from apps.audits.services import record_audit

    record_audit(actor=owner, organization=org, action="org.created", target=org)
    return org


def invite_member(organization, email: str, role: str, invited_by) -> Invitation:
    invitation = Invitation.objects.create(
        organization=organization,
        email=email.lower().strip(),
        role=role,
        invited_by=invited_by,
        expires_at=timezone.now() + timedelta(days=7),
    )
    path = reverse("orgs:accept_invite", kwargs={"token": invitation.token})
    send_mail(
        subject=f"You're invited to {organization.name} — Multi-Account Orchestrator",
        message=(
            f"{invited_by.short_name} invited you to join '{organization.name}' as {role}.\n\n"
            f"Accept: {settings.SITE_URL}{path}\n\n"
            "The invitation expires in 7 days."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[invitation.email],
        fail_silently=True,
    )
    from apps.audits.services import record_audit

    record_audit(
        actor=invited_by, organization=organization, action="org.member_invited",
        target=invitation, metadata={"email": invitation.email, "role": role},
    )
    return invitation


@transaction.atomic
def accept_invitation(invitation: Invitation, user) -> Membership:
    membership, created = Membership.objects.get_or_create(
        organization=invitation.organization,
        user=user,
        defaults={"role": invitation.role},
    )
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["accepted_at"])
    from apps.audits.services import record_audit

    record_audit(
        actor=user, organization=invitation.organization, action="org.member_joined",
        target=membership, metadata={"role": membership.role, "via_invitation": invitation.pk},
    )
    return membership
