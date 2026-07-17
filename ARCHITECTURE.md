# Architecture

## System overview

```
                    ┌────────────────────────────────────────────────┐
                    │                   Django (web)                 │
   Browser ────────▶│  UI (templates)   REST API (DRF)   Webhooks in │
                    └───────┬───────────────┬────────────────┬───────┘
                            │ ORM           │                │ start_run
                    ┌───────▼───────┐   ┌───▼────────────────▼───────┐
                    │  PostgreSQL   │   │        Redis                │
                    │  (state of    │   │ broker · locks · slots ·    │
                    │  record)      │   │ rate limits · breaker ·     │
                    └───────▲───────┘   │ idempotency ledger          │
                            │           └───┬────────────────▲───────┘
                            │ ORM (threads) │ tasks           │ slots/heartbeat
                    ┌───────┴───────────────▼─────────────────┴───────┐
                    │  Celery worker(s)  ──►  AsyncIO engine          │
                    │  (delivery, retry countdowns, recovery)         │
                    │  Celery beat: schedules · recovery · webhooks · │
                    │  egress + system health                         │
                    └────────────────────────┬────────────────────────┘
                                             │ official APIs, approved creds
                                     ┌───────▼────────┐
                                     │ Provider APIs  │  (DemoProvider locally)
                                     └────────────────┘
```

- **PostgreSQL** is the state of record (runs, jobs, steps, audit, everything).
  SQLite is permitted **only** for quick local development (documented in ENVIRONMENT.md).
- **Redis** carries the Celery broker plus all cross-worker coordination primitives.
- **Celery** coordinates *when* things run; the **AsyncIO engine** performs the actual
  provider I/O with high concurrency and strict safety rails.

## Repository layout

```
config/            settings package (base + dev/demo/prod/test + env helpers),
                   celery app, root urls
apps/              the Django apps (table below)
templates/         server-rendered UI, incl. base.html and 403/404/500 error pages
static/            css/theme.css (token system), js/theme.js, js/app.js,
                   vendor/ (Bootstrap, Chart.js, jQuery — all local, no CDN)
scripts/           verify_pages.py (renders every page in both themes and fails on
                   console errors, unreadable text or horizontal overflow),
                   capture_screenshots.py (Playwright, 1440x1000 → docs/screenshots/)
tests/             pytest suite + conftest fixtures
docker/            Dockerfile + entrypoint; docker-compose.yml lives at the root
```

## Settings modules

`config/settings/base.py` holds everything common; four modules layer on top of it.
`config/settings/env.py` provides the env readers and `is_placeholder()`, which
recognises the example secrets published in `.env.example`.

| Module | Used for | Behaviour |
|---|---|---|
| `config.settings.dev` | Local development | `DEBUG=True`; SQLite fallback when `DATABASE_URL` is unset; console email. Generates an ephemeral `SECRET_KEY` and deliberately falls back to the example `FIELD_ENCRYPTION_KEY` so locally seeded data still decrypts after a restart. |
| `config.settings.demo` | **The Docker default** | Production-shaped (`DEBUG=False`, PostgreSQL, Redis, real workers) but *accepts* the example secrets, so `cp .env.example .env && docker compose up --build` works on a fresh clone. Logs a warning at boot that it is a demonstration mode, not a deployment target. |
| `config.settings.prod` | Deployment | Strict. Raises `ImproperlyConfigured` if `DJANGO_SECRET_KEY` or `FIELD_ENCRYPTION_KEY` is a placeholder/example value, or if `DATABASE_URL` is missing. Forces secure cookies and HSTS. |
| `config.settings.test` | `pytest` | SQLite + fakeredis by default (zero services); point `DATABASE_URL`/`TEST_REDIS_URL` at real ones for a full-stack run. Eager Celery, fast hasher, compressed engine timings. |

The placeholder check is what keeps the demo configuration from being promoted to
production by accident: the same `.env` that runs the demo stack makes `prod` refuse
to boot. Deploying means generating real values — see DEPLOYMENT.md and ENVIRONMENT.md.

## Django apps

| App | Owns |
|---|---|
| `core` | Encryption field, redaction, Redis primitives, RBAC matrix, security middleware, health, HealthSnapshot, `seed_demo` / `load_test` |
| `accounts` | Custom email-login `User`, verification, password reset, lockout & login rate limit |
| `orgs` | `Organization`, `Membership` (role), `Invitation`, active-org middleware + context |
| `providers` | `ProviderAdapter` contract, registry, `DemoProvider`, provider health (breaker-backed) |
| `connected` | `ConnectedAccount` (encrypted credentials, status/health/tags/capabilities), `AccountGroup` (static + dynamic filters) |
| `egress` | `EgressProfile` (approved company routing) + health-check beat task |
| `workflows` | `WorkflowTemplate` (draft, policies), **immutable** `WorkflowVersion`, step schema/validation/rendering (`steps.py`) |
| `schedules` | `Schedule` (once/interval/cron + timezone + LDW override), dispatch beat task |
| `runs` | `WorkflowRun`, `AccountJob`, `StepExecution`, run services (create/dispatch/actions/preview), **engine.py**, tasks (execute/finalize/recover) |
| `approvals` | `ApprovalRequest` (run gates + step checkpoints), decisions, auto-resume |
| `notifications` | `Notification`, `NotificationPreference`, event fanout + dedupe |
| `audits` | Append-only `AuditLog` + `record_audit` (always redacted) |
| `integrations` | `ApiKey` (hashed+scoped), DRF authentication/permissions, REST API, `WebhookEndpoint`/`WebhookDelivery` (signed, retried), inbound triggers |
| `ui` | Dashboard, charts JSON (`dashboard/charts.json`), system health page, base layout |

## Data model (core relationships)

```
Organization ─┬─ Membership ─ User
              ├─ ConnectedAccount ─┬─ AccountGroup (M2M / dynamic filters)
              │                    └─ AccountJob
              ├─ EgressProfile
              ├─ WorkflowTemplate ─ WorkflowVersion (immutable, numbered)
              ├─ Schedule ──────────┐
              ├─ WorkflowRun ◀──────┘ (trigger: manual/scheduled/webhook)
              │      └─ AccountJob (unique per run+account)
              │             └─ StepExecution (unique per job+step_index)
              ├─ ApprovalRequest (run- or step-scoped)
              ├─ Notification / ApiKey / WebhookEndpoint / AuditLog
```

The uniqueness rules are database constraints, not conventions:
`uniq_job_run_account` on `AccountJob` and `uniq_step_job_index` on `StepExecution`,
plus unique `idempotency_key` on both `WorkflowRun` and `AccountJob`.

## Run lifecycle

1. **Create** (`runs.services.create_run`) — validates org/provider/status of targets,
   snapshots the published version, assigns the egress profile
   (`egress.models.select_profile_for`, recorded on the run), creates one `AccountJob`
   per account (`bulk_create`) with per-job **Load Distribution Window** offsets
   (`_job_delays`: even spacing + small random component).
   - Requires-approval workflows start `WAITING_APPROVAL` (auto-approved if the
     initiator holds `approve_runs`).
2. **Dispatch** (`dispatch_run`) — enqueues `execute_account_job(job_id)` per job with
   `countdown = scheduled_for offset + jitter delay`.
3. **Execute** (`runs.engine.run_job`) — see below.
4. **Finalize** (`runs.tasks.finalize_run`) — one aggregate query per finished job; when
   no non-terminal jobs remain, a guarded UPDATE (excluding already-terminal runs)
   transitions the run exactly once, then audit + notifications + outbound webhooks fire.
   A concurrent finalizer sees zero rows updated and returns without re-firing anything.

## The engine (`apps/runs/engine.py`)

A plain asyncio coroutine, callable two ways with identical semantics:

- **Production**: Celery task `execute_account_job` → `asyncio.run(run_job(job_id))`.
  Worker concurrency = Celery processes × 1 loop each.
- **Batch** (`execute_jobs_batch`): many jobs in ONE event loop behind a semaphore —
  used by the load test and available for dedicated async workers.

Order of operations per job:

1. Load env (job+run+template+version+account, one query). Skip unless status is
   runnable (`queued/scheduled/retrying`). Atomic claim via guarded UPDATE
   (`_mark_running`) defeats duplicate deliveries.
2. **Circuit breaker** per provider — open circuit → REQUEUE after cooldown.
3. **Concurrency slots** (all-or-nothing, Redis bounded counters with TTL):
   `acct:{account}:wf:{template}` (per-account, default 1 = serialized),
   `wf:{template}` (workflow global, default 10), `provider:{key}` (adapter cap ∧
   platform cap), `org:{id}` (org cap ∧ platform cap). Busy → REQUEUE with a small
   randomized delay.
4. Step loop (with goto support for conditions, loop-guarded):
   - heartbeat + fresh statuses each step → cooperative pause/cancel between steps;
   - `provider_action` → render params → adapter call under `asyncio.wait_for`
     timeout; retries with exponential backoff ×(1+jitter), capped by template policy;
     `RateLimitedError.retry_after` honoured exactly (sleep in-process ≤75s, else park
     job `RETRYING` and REQUEUE with that countdown); permanent errors fail fast;
     breaker + provider stats updated on every outcome;
   - `transform` / `condition` / `notification` / `mark` as documented in `steps.py`;
   - `delay` ≤60s sleeps cooperatively (heartbeats continue), longer delays REQUEUE;
   - `approval` creates a step `ApprovalRequest`, parks the job (`WAITING_APPROVAL`)
     and exits; the approval decision re-enqueues past the checkpoint.
5. Persist per step: one step upsert, then a step UPDATE plus a combined job
   UPDATE (context, index, heartbeat) — a small constant number of queries per step,
   independent of how many accounts the run targets, with no N+1 fan-out.
6. `finally:` release slots. Slot TTLs (~stale-window+60s) mean a crashed worker can
   never leak capacity for long.

**Idempotency chain** — `run.idempotency_key` (unique, client-suppliable) →
`job.idempotency_key = run_key:account_id` (unique) → step key `job_key:step_id` handed
to the adapter, which must replay rather than repeat (DemoProvider keeps a Redis result
ledger; real adapters use provider idempotency tokens).

**Crash recovery** — running jobs heartbeat every step, and every 15s
(`HEARTBEAT_CHUNK`) while sleeping cooperatively. Beat task `recover_stale_jobs` (60s):
stale heartbeat → attempt++ and re-enqueue (cap `MAX_JOB_ATTEMPTS = 5` → FAILED);
long-untouched queued/retrying jobs → redelivered (safe: atomic claim + idempotent
steps); missed `SCHEDULED` runs → dispatched. Underneath that, `execute_account_job`
and `deliver_webhook` are declared `acks_late=True`, so the broker only drops a message
once the task returns — a worker killed mid-job has its message redelivered rather than
lost, and the atomic claim decides who actually runs it.

## Scheduling

`dispatch_due_schedules` (beat, 30s) selects due enabled schedules with
`select_for_update(skip_locked)` inside a per-schedule Redis lock (multi-beat safe),
computes the next occurrence (croniter for cron, in the schedule's timezone), creates
the run via `start_run(trigger="scheduled")`, and disables one-time schedules after
firing. Job start offsets inside the run implement the Load Distribution Window.

## Adding a provider adapter

1. `apps/providers/yourprovider.py`:

```python
from apps.providers.base import ProviderAdapter, ConnectionCheck, StepResult, RateLimitedError
from apps.providers.registry import register

@register
class AcmeCRM(ProviderAdapter):
    key = "acmecrm"
    name = "Acme CRM"
    max_concurrency = 8            # respect the provider's documented limits
    docs_url = "https://developer.acmecrm.example/terms"

    async def validate_connection(self, account, credentials):
        # GET /v1/me with httpx using credentials["api_token"]; never log the token
        ...
        return ConnectionCheck(ok=True, capabilities=self.get_capabilities())

    def get_capabilities(self):
        return ["send_message", "fetch_metrics"]

    async def execute_workflow_step(self, account, credentials, step, context, idempotency_key):
        # Use the provider's official idempotency mechanism with idempotency_key.
        # Raise RateLimitedError(retry_after=…) on 429 — the engine handles the rest.
        ...
        return StepResult(ok=True, output={...})   # output is redacted before storage

    async def fetch_status(self, account, credentials): ...
    async def revoke_connection(self, account, credentials): ...
```

2. Import it in `providers/apps.py::ready()`. Done — workflows, runs, health, and the UI
   pick it up automatically. **Core workflow logic never changes.**

Only `DemoProvider` ships today; it runs in-process and exists so the engine, the tests
and the load test have something deterministic to drive. No real provider integration
exists yet.

## Redis key map

| Prefix | Purpose |
|---|---|
| `lock:*` | Distributed locks (schedule dispatch) |
| `slots:*` | Concurrency slot counters (account/workflow/provider/org) |
| `rl:*` | Fixed-window rate limits (login, API keys, webhook triggers) |
| `cb:*` | Circuit breaker state per provider (`failures` / `opened_at` / `probe`) |
| `stats:provider:*` | Provider ok/fail counters |
| `loginfail:*` | Failed-login lockout counters (per email and per IP) |
| `notifydedupe:*` | Notification dedupe windows |
| `demo:*` | DemoProvider idempotency ledger / side-effect + attempt counters (test & load-test) |
| (Celery) `default`, `jobs`, `webhooks` | Task queues (`execute_account_job` → `jobs`, `deliver_webhook` → `webhooks`) |

## Frontend

Server-rendered Django templates, Bootstrap 5, Chart.js dashboards and jQuery
interactions (`static/js/app.js`: CSRF-aware AJAX, `data-confirm` modals for dangerous
actions, select-all, loading buttons, toasts, tooltips). Bootstrap, Chart.js and jQuery
are vendored under `static/vendor/` — nothing is fetched from a CDN at runtime.

**Dual theme (dark + light).** Every colour comes from a `--mao-*` design token in
`static/css/theme.css`. The tokens are declared once per theme under
`[data-theme="light"]` (also the `:root` default) and `[data-theme="dark"]`; components
only ever reference tokens, so adding or retuning a theme is a change to one file.

**No-flash bootstrap.** `static/js/theme.js` is loaded synchronously from `<head>`
before any markup is parsed. It resolves *saved preference → OS `prefers-color-scheme`
→ light*, and stamps `data-theme` (plus `data-bs-theme`, keeping Bootstrap's own
components in step) onto `<html>` before first paint, so there is no flash of the wrong
theme. The nav toggle (`[data-theme-toggle]`) flips the attribute, persists the choice
to `localStorage`, and keeps `aria-pressed`/`aria-label` accurate. While no explicit
preference is stored, the page continues to follow the OS. Colour transitions are only
enabled after first paint (`body.mao-theme-ready`) so the initial render is instant.

**Charts follow the theme.** `theme.js` exposes `window.maoThemeColors()`, which reads
the live `--mao-chart-*` / status tokens off the document. Toggling the theme dispatches
a `mao:themechange` event; the dashboard re-renders its charts from cached data, so a
theme switch repaints charts without refetching.

**CSP with a per-request nonce.** `SecurityHeadersMiddleware` (`apps/core/middleware.py`)
generates `request.csp_nonce` per request and substitutes it into the
`CONTENT_SECURITY_POLICY` template from settings, yielding `script-src 'self'
'nonce-…'` — no `'unsafe-inline'` for scripts. The handful of templates that need
server-rendered values in an inline script carry `nonce="{{ request.csp_nonce }}"` and
publish values as `window.MAO_*` globals for the external scripts to read. A missing
nonce shows up as a visibly broken page rather than a silent security downgrade.
(`style-src` still allows `'unsafe-inline'` for Bootstrap's inline styles.) The same
middleware sets `Permissions-Policy`, `X-Content-Type-Options: nosniff` and
`Cross-Origin-Opener-Policy: same-origin`.

**Error pages.** `templates/403.html`, `404.html` and `500.html` are themed and load
`theme.js` themselves, so they render correctly even when the request never reached a
view.

**Verification.** `scripts/verify_pages.py` drives a real browser over every page in both
themes and fails on console errors, unreadable text (text and background resolving to the
same colour) or horizontal overflow. Its most recent run covered 58 page renders across
both themes with zero problems.
