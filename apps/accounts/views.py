import logging

from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.http import require_http_methods

from apps.accounts import lockout
from apps.accounts.forms import LoginForm, ProfileForm, RegistrationForm
from apps.accounts.models import User
from apps.accounts.services import send_verification_email
from apps.accounts.tokens import email_verification_token
from apps.audits.services import record_audit
from apps.core.http import get_client_ip

logger = logging.getLogger("orchestrator.auth")


@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("ui:dashboard")
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        from apps.orgs.services import create_organization

        with transaction.atomic():
            user = User.objects.create_user(
                email=form.cleaned_data["email"],
                password=form.cleaned_data["password1"],
                display_name=form.cleaned_data["display_name"],
            )
            create_organization(name=form.cleaned_data["organization_name"], owner=user)
        send_verification_email(user)
        record_audit(
            actor=user, organization=None, action="user.registered",
            target=user, ip=get_client_ip(request),
        )
        return render(request, "accounts/verification_sent.html", {"email": user.email})
    return render(request, "accounts/register.html", {"form": form})


@require_http_methods(["GET"])
def verify_email(request, uidb64, token):
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None
    if user is not None and email_verification_token.check_token(user, token):
        if not user.email_verified:
            user.email_verified = True
            user.email_verified_at = timezone.now()
            user.save(update_fields=["email_verified", "email_verified_at"])
            record_audit(
                actor=user, organization=None, action="user.email_verified",
                target=user, ip=get_client_ip(request),
            )
        messages.success(request, "Email verified. You can sign in now.")
        return redirect("accounts:login")
    return render(request, "accounts/verification_invalid.html", status=400)


@require_http_methods(["GET", "POST"])
def resend_verification(request):
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        # Same response whether or not the account exists (no user enumeration).
        try:
            user = User.objects.get(email__iexact=email, email_verified=False)
            send_verification_email(user)
        except User.DoesNotExist:
            pass
        return render(request, "accounts/verification_sent.html", {"email": email})
    return render(request, "accounts/resend_verification.html")


@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return redirect("ui:dashboard")
    form = LoginForm(request.POST or None)
    ip = get_client_ip(request)

    if request.method == "POST":
        if not lockout.login_rate_allowed(ip):
            messages.error(request, "Too many attempts. Please wait a minute and try again.")
            return render(request, "accounts/login.html", {"form": form}, status=429)

        if form.is_valid():
            email = form.cleaned_data["email"].lower().strip()
            if lockout.is_locked_out(email, ip):
                record_audit(
                    actor=None, organization=None, action="auth.login_blocked_lockout",
                    target=None, ip=ip, metadata={"email": email},
                )
                messages.error(
                    request,
                    "This account is temporarily locked after repeated failed sign-ins. "
                    "Try again later or reset your password.",
                )
                return render(request, "accounts/login.html", {"form": form}, status=423)

            user = authenticate(request, username=email, password=form.cleaned_data["password"])
            if user is None:
                failures = lockout.record_failure(email, ip)
                record_audit(
                    actor=None, organization=None, action="auth.login_failed",
                    target=None, ip=ip, metadata={"email": email, "failures": failures},
                )
                messages.error(request, "Invalid email or password.")
            elif not user.email_verified:
                messages.warning(request, "Please verify your email first. Check your inbox.")
                return redirect("accounts:resend_verification")
            elif not user.is_active:
                messages.error(request, "This account is disabled.")
            else:
                lockout.clear_failures(email, ip)
                auth_login(request, user)
                record_audit(
                    actor=user, organization=None, action="auth.login",
                    target=user, ip=ip,
                )
                next_url = request.GET.get("next")
                if next_url and next_url.startswith("/"):
                    return redirect(next_url)
                return redirect("ui:dashboard")
    return render(request, "accounts/login.html", {"form": form})


@login_required
@require_http_methods(["POST"])
def logout_view(request):
    record_audit(
        actor=request.user, organization=getattr(request, "organization", None),
        action="auth.logout", target=request.user, ip=get_client_ip(request),
    )
    auth_logout(request)
    return redirect("accounts:login")


@login_required
@require_http_methods(["GET", "POST"])
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile updated.")
        return redirect("accounts:profile")
    return render(request, "accounts/profile.html", {"form": form})


class PasswordResetView(auth_views.PasswordResetView):
    template_name = "accounts/password_reset.html"
    email_template_name = "accounts/password_reset_email.txt"
    subject_template_name = "accounts/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")


class PasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = "accounts/password_reset_done.html"


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"
