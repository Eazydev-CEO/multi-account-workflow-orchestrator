"""Security headers, including a nonce-based Content Security Policy."""
import secrets

from django.conf import settings

NONCE_PLACEHOLDER = "{nonce}"


class SecurityHeadersMiddleware:
    """Adds CSP and hardening headers to every response.

    The policy keeps ``script-src`` free of ``'unsafe-inline'``: each request
    gets a fresh nonce (``request.csp_nonce``) which templates attach to the
    few inline scripts that need server-rendered values. Without the nonce
    those scripts are blocked by the browser, so a missing nonce shows up as a
    broken page rather than a silent security downgrade.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)

        policy = settings.CONTENT_SECURITY_POLICY.replace(
            NONCE_PLACEHOLDER, f"'nonce-{request.csp_nonce}'"
        )
        response.headers.setdefault("Content-Security-Policy", policy)
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=(), payment=(), usb=()",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return response
