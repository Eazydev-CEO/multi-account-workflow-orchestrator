"""Local development settings.

SQLite fallback (when DATABASE_URL is unset) is allowed HERE ONLY, for quick
local hacking. Run `docker compose up -d db redis` and set DATABASE_URL /
REDIS_URL for a production-like environment. See ENVIRONMENT.md.
"""
import secrets

from config.settings.base import *  # noqa: F401,F403
from config.settings.base import FIELD_ENCRYPTION_KEY, SECRET_KEY
from config.settings.env import EXAMPLE_FIELD_ENCRYPTION_KEY, is_placeholder

DEBUG = True

if is_placeholder(SECRET_KEY):
    # Ephemeral, so `manage.py` works out of the box. Sessions reset between
    # restarts until DJANGO_SECRET_KEY is set in .env.
    SECRET_KEY = "dev-" + secrets.token_urlsafe(48)

if is_placeholder(FIELD_ENCRYPTION_KEY):
    # Deliberately the published example key rather than a random one: local
    # data encrypted before a restart must still decrypt afterwards, otherwise
    # seeded demo accounts break. Production refuses this key outright.
    FIELD_ENCRYPTION_KEY = EXAMPLE_FIELD_ENCRYPTION_KEY

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Relaxed cookies over plain http in dev
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
