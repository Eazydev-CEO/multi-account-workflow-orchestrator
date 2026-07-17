# Changelog

All notable changes to Multi-Account Workflow Orchestrator.
Format: [Keep a Changelog](https://keepachangelog.com) · versioning: SemVer.

## [1.0.0] — 2026-07-05

First public release. The platform is feature-complete and covered by an automated test
suite; it has not yet been operated in production, and no real provider integration
exists beyond the built-in Demo Provider.

### Added
- **Auth & organizations** — email-verified registration, login lockout + rate limiting,
  password reset, multi-org membership with Owner/Admin/Operator/Viewer roles, org
  switcher, invitations, backend-enforced RBAC and full org data isolation.
- **Connected accounts** — Fernet-encrypted credentials, status
  (Active/Paused/Needs Attention/Disconnected/Archived) + health tracking, tags,
  capabilities, connect/reconnect/test/pause/archive/disconnect lifecycle with audit.
  Static and dynamic (tag-matched) account groups.
- **Provider adapter layer** — 5-method contract (`validate_connection`,
  `get_capabilities`, `execute_workflow_step`, `fetch_status`, `revoke_connection`),
  registry, circuit-breaker-backed health, safe built-in **Demo Provider** (latency,
  transient/permanent failures, 429+Retry-After, idempotent replay ledger).
- **Workflows** — step builder UI (provider action, transform, condition, delay,
  approval checkpoint, notification, mark), variables with per-run overrides, retry
  policy, per-account/global concurrency, **Load Distribution Window**, draft →
  **immutable published versions** → paused/archived lifecycle, clone.
- **Runs & jobs** — account/group targeting with pre-flight preview (count, estimated
  duration, concurrency, approval, warnings), full state machine, pause/resume/cancel/
  retry/clone, per-job context and step execution records (redacted outputs).
- **AsyncIO engine + Celery coordination** — Redis concurrency slots (account/workflow/
  provider/org), request timeouts, exponential backoff, honoured Retry-After, provider
  circuit breaker, cooperative pause/cancel, heartbeats with automatic stale-job recovery
  and bounded redelivery, idempotency keys end-to-end, graceful shutdown via acks-late
  redelivery. Waits longer than ~60s requeue rather than holding a worker.
- **Scheduling** — one-time / interval / cron (timezone-aware) schedules, preview of
  upcoming occurrences, multi-replica-safe dispatcher, per-schedule Load Distribution
  Window override.
- **Approval Center** — run-level gates and step checkpoints, approve/reject (reason
  required)/request changes, automatic resume, notifications, full audit.
- **Notifications** — in-app center + per-user email preferences for failed runs,
  provider failures, disconnects, approvals, worker-offline, queue backlog (deduped).
- **Audit & monitoring** — immutable append-only audit log with automatic secret
  redaction, structured JSON logs, minute-level health snapshots, System Health page.
- **API & webhooks** — scoped SHA-256-hashed API keys with per-key rate limits, REST
  API v1 (accounts, groups, workflows+publish, runs+control, approvals+decide, health),
  HMAC-SHA256-signed outbound webhooks with retry schedule + delivery log, inbound
  token-authenticated workflow triggers with explicit targeting + idempotency.
- **Egress profiles** — approved company routing metadata with health checks; every run
  records the profile that served it.
- **Interface** — dashboard (Chart.js success-rate + account-health charts, live stats,
  activity feed), 15+ pages, sticky sidebar, mobile offcanvas nav, status chips, confirm
  dialogs, empty/loading states, search/filter/sort/pagination, keyboard-accessible,
  themed 403/404/500 error pages. **Dual dark/light theme** driven entirely by `--mao-*`
  tokens in `static/css/theme.css`: nav toggle, OS preference on first visit, choice
  saved to `localStorage` and applied before first paint by `static/js/theme.js`; charts
  read live token values via `window.maoThemeColors()`. All assets are vendored, so the
  CSP needs no external origins.
- **Four settings modules** — `config.settings.dev` (SQLite fallback when `DATABASE_URL`
  is unset), `config.settings.demo` (the Docker default: production-shaped with
  `DEBUG=False`, Postgres and Redis, but it accepts the published example secrets and
  logs a warning, so `cp .env.example .env && docker compose up --build` works
  immediately), `config.settings.prod` (strict — see Security), and
  `config.settings.test` (SQLite + fakeredis).
- **Tooling** — `seed_demo` (fictional "Northstar Operations" org, 28 connected accounts,
  four published workflows plus a draft, two weeks of runs, approvals, notifications,
  audit), `load_test` (1,000 accounts / 10,000 jobs through the real engine with
  duplicate-execution verification and a throughput report), `scripts/verify_pages.py`
  (renders every page in both themes and fails on console errors, unreadable text, or
  horizontal overflow), `scripts/capture_screenshots.py` (Playwright, 1440x1000),
  Docker Compose stack (web/worker/beat/postgres/redis on port 8100, host ports
  overridable via `WEB_HOST_PORT` / `POSTGRES_HOST_PORT` / `REDIS_HOST_PORT`).
- **Tests & CI** — 120-test pytest suite, green on both SQLite + fakeredis and
  PostgreSQL 17 + Redis 7. GitHub Actions runs five jobs: `lint` (ruff check, Django
  system check, and an assertion that prod settings refuse the example secrets),
  `migrations` (`makemigrations --check`), `test` (pytest + a reduced load test on
  Postgres 17 + Redis 7), `secrets` (gitleaks), and `docker` (compose config, build,
  boot check).
- **Project docs** — ARCHITECTURE, API, ENVIRONMENT, SECURITY, RUNBOOK, CONTRIBUTING and
  CODE_OF_CONDUCT. The LICENSE is source-available, not open source: reading, evaluating
  and running locally are permitted; production use, redistribution and derivative works
  require written permission.

### Security
- **Encryption at rest** — provider credentials and tokens are stored in Fernet-backed
  `EncryptedTextField` columns; only a non-reversible `credential_hint` is ever
  displayed. Values entering audit metadata, logs or step output pass through
  `apps.core.redaction.redact`.
- **API keys** — scoped and stored only as SHA-256 hashes, shown once at creation, with
  per-key rate limits.
- **Content Security Policy** — `script-src 'self' 'nonce-…'` with **no
  `'unsafe-inline'`**. `SecurityHeadersMiddleware` mints a fresh per-request nonce
  (`request.csp_nonce`) and substitutes it into the header; inline scripts must carry it.
  Shipped alongside the other standard security headers, secure session/CSRF cookies and
  HSTS in production.
- **Passwords** — Argon2 hashing (`argon2-cffi` is an explicit dependency), plus login
  lockout and rate limiting on authentication endpoints.
- **Org isolation** — every org-scoped query filters on the active organization and
  detail views resolve objects by `(pk, organization)`, so cross-org IDs 404 rather than
  leak. Every mutation checks permissions in the backend; templates only hide UI.
- **Immutability** — `WorkflowVersion` and `AuditLog` reject updates and deletes at the
  model layer; the audit log is append-only and covers accounts, workflows, run control,
  approvals, roles, keys, egress and schedules.
- **Production settings refuse published secrets** — `config.settings.prod` raises
  `ImproperlyConfigured` at import if `DJANGO_SECRET_KEY` or `FIELD_ENCRYPTION_KEY` is
  unset or still holds an example value from `.env.example` (checked via
  `config.settings.env.is_placeholder`), and requires an explicit `DATABASE_URL`.
  Deploying means generating real values and using `config.settings.prod`; the example
  secrets are public and only usable under `demo`.
- **Compliance boundary, enforced and documented** — official documented provider APIs
  with approved credentials only. No browser automation of third-party platforms, no
  CAPTCHA solving, no credential harvesting, no account-creation automation, no
  fingerprint spoofing, no rate-limit evasion, no detection-evasion proxying, no
  private-API scraping. Adapters honour 429/Retry-After; "Load Distribution Window" is
  internal workload smoothing, and egress profiles are approved, logged company routing.
  See SECURITY.md.

### Notes on measured claims
- The load test completed 10,000/10,000 jobs across 1,000 accounts at concurrency 200 in
  169.5s (~59 jobs/s) with zero duplicate side effects, on Postgres + Redis in Docker on
  a developer laptop, against the in-process Demo Provider. This exercises the engine's
  coordination and idempotency; it is not a production capacity claim.
- `scripts/verify_pages.py` reported 58 page renders across both themes with zero
  problems.
