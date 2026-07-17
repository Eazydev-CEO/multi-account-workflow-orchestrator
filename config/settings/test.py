"""Test settings.

Defaults to SQLite + fakeredis so the suite runs anywhere with zero services.
CI and local full-stack runs can point DATABASE_URL/REDIS_URL at real services
(see .github/workflows/ci.yml) — the suite passes against both.
"""
import os

from config.settings.base import *  # noqa: F401,F403

SECRET_KEY = "test-secret-key-not-for-production"
FIELD_ENCRYPTION_KEY = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
DEBUG = False

# The async engine touches the DB from worker threads; an in-memory SQLite
# test database is per-connection and would be invisible to them. Use a file.
from config.settings.base import BASE_DIR, DATABASES  # noqa: E402

if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    DATABASES["default"]["TEST"] = {"NAME": BASE_DIR / "test_db.sqlite3"}
    DATABASES["default"].setdefault("OPTIONS", {})["timeout"] = 30

# In-process Redis substitute unless a real one is provided.
REDIS_USE_FAKE = os.environ.get("TEST_REDIS_URL", "") == ""
if not REDIS_USE_FAKE:
    REDIS_URL = os.environ["TEST_REDIS_URL"]

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
SESSION_ENGINE = "django.contrib.sessions.backends.db"

# Execute Celery tasks inline; the engine's own concurrency logic is tested
# directly against asyncio, not through a live broker.
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True

# Pin the broker to kombu's in-memory transport. Eager tasks need no broker, but
# control-plane calls (app.control.ping in apps.core.health.workers_online) still
# open a connection — and would otherwise talk to whatever Redis happens to be
# listening on the developer's machine, making the suite depend on the host.
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"
CELERY_BROKER_TRANSPORT_OPTIONS = {"polling_interval": 0.01}

# No workers exist under test; keep the (bounded) liveness probe snappy.
WORKER_PING_TIMEOUT_SECONDS = 0.1

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # speed only

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

LOGGING = {}  # keep test output clean

# Deterministic, fast engine timings for tests.
PROVIDER_REQUEST_TIMEOUT_SECONDS = 5
JOB_STALE_AFTER_SECONDS = 2
CIRCUIT_BREAKER_FAILURE_THRESHOLD = 3
CIRCUIT_BREAKER_COOLDOWN_SECONDS = 1
