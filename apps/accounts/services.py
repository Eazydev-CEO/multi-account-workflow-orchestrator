"""Account email flows (verification). Password reset uses Django's built-ins."""
from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts.tokens import email_verification_token


def send_verification_email(user) -> None:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = email_verification_token.make_token(user)
    path = reverse("accounts:verify_email", kwargs={"uidb64": uid, "token": token})
    url = f"{settings.SITE_URL}{path}"
    send_mail(
        subject="Verify your email — Multi-Account Orchestrator",
        message=(
            f"Hi {user.short_name},\n\n"
            f"Confirm your email address to activate your account:\n\n{url}\n\n"
            "If you did not create this account, you can ignore this message."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )
