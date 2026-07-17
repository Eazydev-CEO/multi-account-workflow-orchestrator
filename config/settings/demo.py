"""Settings for the local Docker demo stack (docker compose up).

Production-shaped — DEBUG off, PostgreSQL, Redis, real workers — but tolerant
of the published example secrets in .env.example so a fresh clone runs with a
single command. It is NOT a deployment target: it permits keys that are public
knowledge, and says so loudly at boot.

Deploying for real? Use config.settings.prod, which refuses those values.
See DEPLOYMENT.md.
"""
import logging

from config.settings.base import *  # noqa: F401,F403
from config.settings.base import FIELD_ENCRYPTION_KEY, SECRET_KEY
from config.settings.env import (
    EXAMPLE_FIELD_ENCRYPTION_KEY,
    EXAMPLE_SECRET_KEY,
    env_bool,
    is_placeholder,
)

DEBUG = False

if is_placeholder(SECRET_KEY):
    SECRET_KEY = EXAMPLE_SECRET_KEY
if is_placeholder(FIELD_ENCRYPTION_KEY):
    FIELD_ENCRYPTION_KEY = EXAMPLE_FIELD_ENCRYPTION_KEY

# TLS terminates at the reverse proxy in front of a real deployment; the demo
# stack serves plain HTTP on localhost.
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", False)
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

logging.getLogger("orchestrator").warning(
    "Running with config.settings.demo — example secrets are accepted and this "
    "mode is for local demonstration only. Use config.settings.prod to deploy."
)
