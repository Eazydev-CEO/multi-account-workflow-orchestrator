"""Authentication: registration, verification, login controls, lockout."""
import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.orgs.models import Membership
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db


def test_registration_creates_user_and_owner_org(client):
    response = client.post(reverse("accounts:register"), {
        "display_name": "Ada",
        "email": "ada@example.test",
        "password1": "V3ry-Secure-Passphrase!",
        "password2": "V3ry-Secure-Passphrase!",
        "organization_name": "Ada Corp",
    })
    assert response.status_code == 200
    user = User.objects.get(email="ada@example.test")
    assert not user.email_verified
    membership = Membership.objects.get(user=user)
    assert membership.role == "owner"
    assert membership.organization.name == "Ada Corp"
    assert any("Verify your email" in message.subject for message in mail.outbox)


def test_weak_password_rejected(client):
    response = client.post(reverse("accounts:register"), {
        "display_name": "Bob", "email": "bob@example.test",
        "password1": "short", "password2": "short",
        "organization_name": "Bob Inc",
    })
    assert response.status_code == 200
    assert not User.objects.filter(email="bob@example.test").exists()


def test_unverified_user_cannot_login(org_ctx):
    user = org_ctx.owner
    user.email_verified = False
    user.save()
    client = Client()
    response = client.post(reverse("accounts:login"),
                           {"email": user.email, "password": PASSWORD})
    assert response.status_code == 302
    assert reverse("accounts:resend_verification") in response.url


def test_login_and_logout_audited(org_ctx):
    from apps.audits.models import AuditLog

    client = Client()
    response = client.post(reverse("accounts:login"),
                           {"email": org_ctx.owner.email, "password": PASSWORD})
    assert response.status_code == 302
    assert AuditLog.objects.filter(action="auth.login").exists()
    response = client.post(reverse("accounts:logout"))
    assert response.status_code == 302
    assert AuditLog.objects.filter(action="auth.logout").exists()


def test_failed_login_lockout(org_ctx, settings):
    settings.LOGIN_MAX_FAILURES = 3
    client = Client()
    url = reverse("accounts:login")
    for _ in range(3):
        client.post(url, {"email": org_ctx.owner.email, "password": "wrong-pass"})
    # correct password now blocked by lockout
    response = client.post(url, {"email": org_ctx.owner.email, "password": PASSWORD})
    assert response.status_code == 423
    from apps.audits.models import AuditLog

    assert AuditLog.objects.filter(action="auth.login_blocked_lockout").exists()


def test_login_rate_limit(org_ctx, settings):
    settings.LOGIN_RATE_LIMIT_PER_MINUTE = 2
    settings.LOGIN_MAX_FAILURES = 100
    client = Client()
    url = reverse("accounts:login")
    client.post(url, {"email": "x@x.test", "password": "nope"})
    client.post(url, {"email": "x@x.test", "password": "nope"})
    response = client.post(url, {"email": "x@x.test", "password": "nope"})
    assert response.status_code == 429


def test_email_verification_flow(client):
    client.post(reverse("accounts:register"), {
        "display_name": "Eve", "email": "eve@example.test",
        "password1": "V3ry-Secure-Passphrase!", "password2": "V3ry-Secure-Passphrase!",
        "organization_name": "Eve LLC",
    })
    body = mail.outbox[-1].body
    link = next(line for line in body.splitlines() if "/auth/verify/" in line).strip()
    path = link[link.index("/auth/verify/"):]
    response = client.get(path)
    assert response.status_code == 302
    user = User.objects.get(email="eve@example.test")
    assert user.email_verified


def test_password_reset_flow(org_ctx, client):
    client.post(reverse("accounts:password_reset"), {"email": org_ctx.owner.email})
    assert mail.outbox
    body = mail.outbox[-1].body
    link = next(line for line in body.splitlines() if "/auth/password-reset/" in line).strip()
    path = link[link.index("/auth/password-reset/"):]
    # GET redirects to the set-password form
    response = client.get(path, follow=True)
    assert response.status_code == 200
