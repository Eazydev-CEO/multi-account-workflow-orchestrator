# Environment variables

All configuration is environment-driven. `config/settings/base.py` calls
`load_dotenv(BASE_DIR / ".env")` at import time, so values come from `.env` — but note
that **real environment variables win over `.env`** (python-dotenv does not override
what is already exported). Copy `.env.example` → `.env` to get started.
**Never commit `.env`** — it is git-ignored.

> Every value in `.env.example` is a **public example**, committed to the repository and
> therefore known to everyone. They exist so that `cp .env.example .env && docker compose
> up --build` works on a fresh clone. `config.settings.prod` **refuses to boot** with any
> of them — see [Settings modules](#settings-modules) and [Secrets](#secrets).

## Settings modules

Pick one via `DJANGO_SETTINGS_MODULE`. `manage.py`, `config/wsgi.py`, `config/asgi.py`
and `config/celery.py` all `setdefault` to `config.settings.dev`; `docker-compose.yml`
sets `config.settings.demo`.

| Module | Use it for | DB | Secrets | Notes |
|---|---|---|---|---|
| `config.settings.dev` | Local development on the host | Postgres via `DATABASE_URL`, **SQLite fallback** when unset | Tolerant — generates an ephemeral `SECRET_KEY`, falls back to the example encryption key | `DEBUG=True`, console email, non-secure cookies |
| `config.settings.demo` | **The Docker default.** Local demonstration of the full stack | Postgres (required in practice — compose provides it) | Tolerant — substitutes the published example secrets | Production-shaped (`DEBUG=False`, real workers) but **not a deployment target**; logs a warning at boot |
| `config.settings.prod` | Real deployments | Postgres — `DATABASE_URL` **required** | **Strict** — raises `ImproperlyConfigured` on any placeholder/example secret | HSTS, secure cookies, SSL redirect on by default |
| `config.settings.test` | `pytest` | SQLite (file-backed) unless `DATABASE_URL` is set | Fixed test values | fakeredis unless `TEST_REDIS_URL` is set; eager Celery; locmem email |

Two details worth knowing about the tolerant modules:

- **`dev` deliberately reuses the published example encryption key** rather than
  generating a random one. Data encrypted before a restart must still decrypt after it,
  otherwise seeded demo accounts break. Its `SECRET_KEY`, by contrast, *is* random per
  boot — so sessions reset on restart until you set `DJANGO_SECRET_KEY` in `.env`.
- **`demo` accepts public secrets by design.** Anything it stores should be treated as
  readable by anyone.

### What `prod` actually rejects

`config/settings/env.py::is_placeholder` treats a value as a placeholder when it is
unset/empty or one of: `change-me`, `replace-me`, `replace-with-a-secure-secret`,
`replace-with-a-generated-fernet-key`, the example secret key, or the example Fernet key.

`config.settings.prod` applies that check to **`DJANGO_SECRET_KEY` and
`FIELD_ENCRYPTION_KEY`**, and separately requires **`DATABASE_URL`** to be set. It does
*not* placeholder-check `POSTGRES_PASSWORD`, `EMAIL_HOST_PASSWORD`, or anything else —
change those yourself.

## Secrets

| Variable | Default | Notes |
|---|---|---|
| `DJANGO_SECRET_KEY` | `""` | **Required in prod.** Generate: `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `FIELD_ENCRYPTION_KEY` | `""` | **Required in prod.** Fernet key encrypting connected-account credentials at rest. Generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Rotation procedure in RUNBOOK.md |

## Core

| Variable | Default | Notes |
|---|---|---|
| `DJANGO_SETTINGS_MODULE` | `config.settings.dev` (compose: `config.settings.demo`) | See the table above |
| `DEBUG` | `false` | **Read in `base.py`, then overridden unconditionally by every settings module** (`dev`→`True`, `demo`/`prod`/`test`→`False`). Setting it in `.env` has no effect; choose a settings module instead |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated |
| `SITE_URL` | `http://localhost:8100` | Public origin used in emails and webhook links — **port 8100**. Trailing slash stripped |
| `CSRF_TRUSTED_ORIGINS` | value of `SITE_URL` | Comma-separated origins |

## Database

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `""` | Must be a `postgres://` or `postgresql://` URL — any other scheme raises `ValueError` at startup. In Docker: `postgresql://app_user:change-me@db:5432/orchestrator` (`db` is the compose service name). **Unset → SQLite** (`db.sqlite3`), which is acceptable **only** in `dev`/`test`: SQLite serialises writers, so engine concurrency, the load test and multi-worker setups all need Postgres. `prod` refuses to start without this |
| `DB_CONN_MAX_AGE` | `60` | Seconds. Postgres only (ignored on the SQLite fallback) |
| `DB_CONNECT_TIMEOUT` | `10` | Seconds, passed as libpq `connect_timeout`. Fails fast instead of hanging forever when the DB — or a port proxy in front of it — stops accepting connections. Postgres only |

## Redis

| Variable | Default | Notes |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker + result backend, cache, distributed locks, concurrency slots, rate limits, circuit breaker. In Docker: `redis://redis:6379/0` |
| `TEST_REDIS_URL` | *(unset)* | **`config.settings.test` only.** Set it to run the suite against a real Redis (CI does); when unset the suite uses in-process fakeredis |

## Email

| Variable | Default | Notes |
|---|---|---|
| `EMAIL_BACKEND` | `django.core.mail.backends.console.EmailBackend` | Forced to console in `dev`, to locmem in `test` |
| `EMAIL_HOST` | `""` | |
| `EMAIL_PORT` | `587` | |
| `EMAIL_HOST_USER` | `""` | |
| `EMAIL_HOST_PASSWORD` | `""` | |
| `EMAIL_USE_TLS` | `true` | |
| `DEFAULT_FROM_EMAIL` | `orchestrator@example.com` | |

## Security & rate limiting

| Variable | Default | Notes |
|---|---|---|
| `LOGIN_MAX_FAILURES` | `5` | Failures per email/IP before lockout |
| `LOGIN_LOCKOUT_MINUTES` | `15` | Lockout window |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | `10` | Per-IP login attempts |
| `API_AUTH_RATE_LIMIT_PER_MINUTE` | `120` | Per API key |
| `SECURE_SSL_REDIRECT` | `true` in `prod`, `false` in `demo` | Only read by those two modules. Set `false` when TLS terminates upstream (compose does) |
| `SESSION_COOKIE_SECURE` | `false` in `demo` | **Only read by `demo`.** `prod` hardcodes `True`, `dev` hardcodes `False` |
| `CSRF_COOKIE_SECURE` | `false` in `demo` | **Only read by `demo`.** Same as above |

Not configurable by environment (set in `base.py`): the CSP, `X_FRAME_OPTIONS`,
SameSite cookie policy, referrer policy, and Argon2 password hashing. The CSP uses a
**per-request nonce** — `script-src 'self' {nonce}`, substituted by
`apps.core.middleware.SecurityHeadersMiddleware`. Inline `<script>` tags must carry
`nonce="{{ request.csp_nonce }}"`; there is no `'unsafe-inline'` for scripts. `prod`
additionally sets HSTS (30 days, includeSubDomains, preload) and
`SECURE_PROXY_SSL_HEADER`.

## Engine & workers

| Variable | Default | Notes |
|---|---|---|
| `MAX_CONCURRENCY_PER_PROVIDER` | `25` | Platform ceiling; adapters/templates may set lower, never higher |
| `MAX_CONCURRENCY_PER_ORG` | `50` | Platform ceiling over org settings |
| `PROVIDER_REQUEST_TIMEOUT_SECONDS` | `30` | Per provider call (`test` overrides to `5`) |
| `JOB_STALE_AFTER_SECONDS` | `120` | Heartbeat silence before crash recovery (`test` overrides to `2`) |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD` | `5` | Consecutive failures to open (`test` overrides to `3`) |
| `CIRCUIT_BREAKER_COOLDOWN_SECONDS` | `60` | Open → half-open probe delay (`test` overrides to `1`) |
| `ERROR_MONITORING_DSN` | `""` | Read into settings, but **nothing consumes it by default** — no vendor SDK is bundled. `config/settings/prod.py` carries a commented Sentry-style `init` to wire up; keep `send_default_pii=False` so tokens never leave the platform |

The `test` overrides above are applied in `config/settings/test.py` regardless of the
environment, so exporting these has no effect under pytest.

## Container & compose

Read by `docker/entrypoint.sh` and `docker-compose.yml` — **not** by Django settings.

| Variable | Default | Notes |
|---|---|---|
| `GUNICORN_WORKERS` | `3` | web container |
| `CELERY_CONCURRENCY` | `8` | worker container |
| `CELERY_QUEUES` | `default,jobs,webhooks` | worker container `-Q` |
| `POSTGRES_DB` | `orchestrator` | `db` service |
| `POSTGRES_USER` | `app_user` | `db` service |
| `POSTGRES_PASSWORD` | `change-me` | `db` service — **change this for anything but a local demo** |
| `DB_WAIT_HOST` / `DB_WAIT_PORT` | `db` / `5432` | Entrypoint readiness probe target |
| `REDIS_WAIT_HOST` / `REDIS_WAIT_PORT` | `redis` / `6379` | Entrypoint readiness probe target |

### Host port mapping

These affect **only** the host-side mapping; containers always talk to each other on the
standard ports, so `DATABASE_URL`/`REDIS_URL` inside compose do not change.

| Variable | Default | Notes |
|---|---|---|
| `WEB_HOST_PORT` | `8100` | Host port for the app |
| `POSTGRES_HOST_PORT` | `5432` | Bound to `127.0.0.1` only |
| `REDIS_HOST_PORT` | `6379` | Bound to `127.0.0.1` only |

Override `POSTGRES_HOST_PORT` / `REDIS_HOST_PORT` when 5432/6379 are already taken or
reserved on your machine. If you then connect **from the host** (running `manage.py`
outside Docker, say), point `DATABASE_URL`/`REDIS_URL` at the port you chose.

## Demo data

| Variable | Default | Notes |
|---|---|---|
| `DEMO_SEED_PASSWORD` | `DemoPass123!` | Password given to every user created by `manage.py seed_demo` — change it if the instance is reachable by anyone else |

## Value parsing

Helpers live in `config/settings/env.py`:

- **Booleans** are true only for `1`, `true`, `yes`, `on` (case-insensitive, trimmed);
  every other non-empty value is false. Unset → the documented default.
- **Integers** fall back to the default when unset or empty; a non-numeric value raises
  `ValueError` at startup rather than silently degrading.
- **Lists** are comma-separated, with surrounding whitespace stripped and empty items
  dropped. Unset or empty → the documented default.
