"""Production settings: strict security, PostgreSQL and real secrets required."""
from django.core.exceptions import ImproperlyConfigured

from config.settings.base import *  # noqa: F401,F403
from config.settings.base import DATABASE_URL, FIELD_ENCRYPTION_KEY, SECRET_KEY
from config.settings.env import env_bool, is_placeholder

DEBUG = False

# Placeholder detection covers the values published in .env.example, so a demo
# configuration can never be promoted to production by accident.
if is_placeholder(SECRET_KEY):
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set to a unique secret in production. "
        'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(64))"'
    )
if is_placeholder(FIELD_ENCRYPTION_KEY):
    raise ImproperlyConfigured(
        "FIELD_ENCRYPTION_KEY must be set to a unique key in production — the "
        "example key is public and would leave connected-account credentials "
        "readable by anyone. Generate one with: "
        'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
    )
if not DATABASE_URL:
    raise ImproperlyConfigured(
        "DATABASE_URL (PostgreSQL) is required in production. "
        "SQLite is not supported for production workflow state."
    )

# --- Transport security ---------------------------------------------------------
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# --- Error monitoring placeholder -------------------------------------------------
# To enable Sentry (or similar), install the SDK and initialise it here, e.g.:
#   import sentry_sdk
#   sentry_sdk.init(dsn=ERROR_MONITORING_DSN, traces_sample_rate=0.05,
#                   send_default_pii=False)
# Keep send_default_pii=False so tokens/credentials never leave the platform.
