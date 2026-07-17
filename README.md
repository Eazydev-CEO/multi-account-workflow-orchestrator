# Multi-Account Workflow Orchestrator

[![CI](https://github.com/Eazydev-CEO/multi-account-workflow-orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/Eazydev-CEO/multi-account-workflow-orchestrator/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-5.2-0C4B33?logo=django&logoColor=white)
![DRF](https://img.shields.io/badge/DRF-3.16-a30000)
![Celery](https://img.shields.io/badge/Celery-5.5-37814A?logo=celery&logoColor=white)
![License](https://img.shields.io/badge/license-Source--Available-orange)

A production-minded control platform for running approved workflows across many
business accounts at once. Organizations connect the accounts they own through
official provider APIs, compose workflows from typed steps (API call, transform,
conditional branch, delay, approval checkpoint, notification), and dispatch them
against hundreds of accounts under real operational controls: per-account and
per-provider concurrency limits, exponential backoff that honours `Retry-After`,
a circuit breaker per provider, idempotency keys at every level, approval gates,
crash recovery, and an immutable audit trail. Celery coordinates *when* work
runs; a dedicated AsyncIO engine performs the provider I/O.

**Status:** feature-complete v1.0.0, published as a portfolio project. It runs
end to end — the screenshots below are the real interface, and the numbers in
[Testing](#testing) come from actual runs on this codebase. It has not been
operated in production, and no third-party provider integrations ship with it
(a built-in Demo Provider stands in). See
[Compliance boundary](#compliance-boundary) for what it deliberately will not do.

---

## Interface

### Dark theme

![Dashboard, dark theme](docs/screenshots/dashboard-dark.png)

### Light theme

![Dashboard, light theme](docs/screenshots/dashboard-light.png)

Both themes are first-class: a toggle in the navigation, the operating-system
preference honoured on first visit, the choice persisted in `localStorage`, and
the theme applied before first paint so there is no flash. Charts, tables,
forms, modals, scrollbars, code blocks, and error pages all follow.

<details>
<summary><b>More screens</b> — Accounts, Workflows, Workflow Runs</summary>

#### Connected accounts

| Dark | Light |
|---|---|
| ![Accounts, dark theme](docs/screenshots/accounts-dark.png) | ![Accounts, light theme](docs/screenshots/accounts-light.png) |

#### Workflows

| Dark | Light |
|---|---|
| ![Workflows, dark theme](docs/screenshots/workflows-dark.png) | ![Workflows, light theme](docs/screenshots/workflows-light.png) |

#### Workflow runs

| Dark | Light |
|---|---|
| ![Workflow runs, dark theme](docs/screenshots/workflow-runs-dark.png) | ![Workflow runs, light theme](docs/screenshots/workflow-runs-light.png) |

</details>

---

## Features

- **Organizations and RBAC** — Owner / Admin / Operator / Viewer per
  organization, enforced in backend code (views, API, and services), with an
  organization switcher, invitations, and strict data isolation between tenants.
- **Connected accounts** — credentials encrypted at rest, status
  (Active / Paused / Needs Attention / Disconnected / Archived), health
  tracking, tags, capability flags, and a full connect → validate → reconnect →
  disconnect lifecycle.
- **Provider adapters** — one small interface (`validate_connection`,
  `get_capabilities`, `execute_workflow_step`, `fetch_status`,
  `revoke_connection`). A safe **Demo Provider** ships for development, tests,
  and the load test.
- **Workflow builder** — a visual step editor, workflow variables with per-run
  overrides, retry policy, concurrency limits, and a Load Distribution Window.
  Publishing freezes an **immutable version**; runs always execute a version.
- **Runs, jobs, and steps** — target accounts or a group, see a pre-flight
  preview (account count, estimated duration, concurrency, warnings), then
  pause / resume / cancel / retry / clone. Every step execution is recorded.
- **AsyncIO engine** — Redis-backed concurrency slots (account, workflow,
  provider, organization), request timeouts, exponential backoff, honoured
  `Retry-After`, per-provider circuit breaker, heartbeats, and automatic
  recovery of jobs interrupted by a worker crash.
- **Scheduling** — one-time, interval, and cron schedules (timezone-aware) with
  a preview of upcoming occurrences before activation.
- **Approval Center** — gate a whole run, or checkpoint mid-workflow. Approve,
  reject with a reason, or request changes; approved work resumes automatically.
- **Notifications** — in-app centre plus per-user email preferences for failures,
  provider trouble, disconnects, approvals, and worker/queue alerts.
- **Audit and monitoring** — append-only audit log with automatic secret
  redaction, structured JSON logs, health snapshots, and a System Health page.
- **REST API and webhooks** — scoped, hashed API keys; HMAC-signed outbound
  webhooks with retries and a delivery log; token-authenticated inbound triggers.

---

## Architecture

```
                    ┌────────────────────────────────────────────────┐
   Browser ────────▶│  Django: UI · REST API · inbound webhooks       │
                    └───────┬───────────────┬────────────────┬───────┘
                            │ ORM           │                │ start_run
                    ┌───────▼───────┐   ┌───▼────────────────▼───────┐
                    │  PostgreSQL   │   │           Redis            │
                    │  state of     │   │  broker · locks · slots ·  │
                    │  record       │   │  rate limits · breaker     │
                    └───────▲───────┘   └───┬────────────────▲───────┘
                            │ ORM (threads) │ tasks           │ slots/heartbeat
                    ┌───────┴───────────────▼─────────────────┴───────┐
                    │  Celery worker(s)  ──►  AsyncIO engine          │
                    │  Celery beat: schedules · recovery · webhooks · │
                    │  egress and system health                       │
                    └────────────────────────┬────────────────────────┘
                                             │ official APIs, approved creds
                                     ┌───────▼────────┐
                                     │ Provider APIs  │  (Demo Provider locally)
                                     └────────────────┘
```

PostgreSQL is the state of record. Redis carries the Celery broker plus every
cross-worker coordination primitive. Celery decides *when* work runs; the
AsyncIO engine (`apps/runs/engine.py`) performs provider I/O with the safety
rails. Full detail — including the run lifecycle and the engine's ordering
guarantees — is in [ARCHITECTURE.md](ARCHITECTURE.md).

### Technology stack

| Layer | Choice |
|---|---|
| Application | Python 3.12+, Django 5.2, Django REST Framework |
| Async execution | AsyncIO engine driven by Celery 5.5 |
| Data | PostgreSQL 17 (SQLite for quick local work only) |
| Coordination | Redis 7 — broker, locks, concurrency slots, rate limits, breaker |
| Interface | Bootstrap 5, Chart.js, jQuery (all vendored — CSP stays `'self'`) |
| Crypto | Fernet (`cryptography`) for credentials at rest, Argon2 for passwords |
| Tooling | pytest, ruff, Docker Compose, GitHub Actions, Playwright |

### Core modules

| App | Responsibility |
|---|---|
| `apps/core` | Encryption, redaction, Redis primitives, RBAC, security middleware, health, seed/load-test commands |
| `apps/accounts` | Email-login user, verification, password reset, login lockout |
| `apps/orgs` | Organizations, memberships and roles, invitations, active-org resolution |
| `apps/providers` | Adapter contract, registry, Demo Provider, provider health |
| `apps/connected` | Connected accounts (encrypted credentials), account groups |
| `apps/egress` | Egress profiles and their health checks |
| `apps/workflows` | Templates, immutable versions, step schema and validation |
| `apps/schedules` | One-time / interval / cron schedules, dispatch |
| `apps/runs` | Runs, jobs, step executions, run services, **the AsyncIO engine** |
| `apps/approvals` | Approval requests, decisions, automatic resume |
| `apps/notifications` | Notification centre, email preferences, fanout |
| `apps/audits` | Immutable audit log |
| `apps/integrations` | API keys, DRF auth, REST API, outbound/inbound webhooks |
| `apps/ui` | Dashboard, charts, system health |

### Provider adapter concept

A provider integration implements five methods and registers itself. Core
workflow logic never changes:

```python
from apps.providers.base import ConnectionCheck, ProviderAdapter, StepResult
from apps.providers.registry import register

@register
class AcmeCRM(ProviderAdapter):
    key = "acmecrm"
    name = "Acme CRM"
    max_concurrency = 8          # respect the provider's documented limits

    async def validate_connection(self, account, credentials) -> ConnectionCheck: ...
    def get_capabilities(self) -> list[str]: ...
    async def execute_workflow_step(self, account, credentials, step, context,
                                    idempotency_key) -> StepResult: ...
    async def fetch_status(self, account, credentials) -> dict: ...
    async def revoke_connection(self, account, credentials) -> bool: ...
```

The engine handles retries, backoff, concurrency, and the circuit breaker; the
adapter raises `RateLimitedError(retry_after=…)` on a 429 and stays out of the
way. See [ARCHITECTURE.md](ARCHITECTURE.md#adding-a-provider-adapter).

### Workflow execution lifecycle

```
start_run()
  ├─ validate: workflow published? accounts Active, same provider, same org?
  ├─ create run (unique idempotency key; egress profile recorded)
  ├─ create one job per account (unique per run+account)
  │    └─ stagger starts across the Load Distribution Window
  ├─ requires approval? → WAITING_APPROVAL → Approval Center
  └─ dispatch one Celery task per job

engine.run_job(job)
  ├─ atomically claim the job (defeats duplicate delivery)
  ├─ provider circuit closed? else requeue after cooldown
  ├─ acquire slots: account ∧ workflow ∧ provider ∧ org — else requeue
  ├─ per step: heartbeat, honour pause/cancel, execute, persist
  │    · provider call → timeout, retry with backoff, obey Retry-After
  │    · approval → park the job; the decision resumes it
  │    · delay > 60s → requeue rather than hold a worker
  └─ finalize: counters, terminal transition, audit, notifications, webhooks

worker dies → heartbeat stops → recovery task requeues the job, which
resumes at its last completed step (provider steps replay idempotently)
```

---

## Security model

- Credentials and webhook secrets are **encrypted at rest** (Fernet); the
  interface shows only a masked hint, and everything entering a log, audit
  record, step output, or API response passes a redaction layer.
- API keys are stored as **SHA-256 hashes**, are scoped, and are rate limited.
- **RBAC is enforced in backend code**, never only in templates. Every
  org-scoped query filters by the request's organization, so cross-organization
  access returns 404 rather than leaking existence.
- Passwords use **Argon2**; login is rate limited and locks out after repeated
  failures, per email and per IP.
- Strict **Content-Security-Policy with no `'unsafe-inline'`** — inline scripts
  carry a per-request nonce. Plus HSTS, `nosniff`, `frame-ancestors 'none'`, and
  a restrictive `Permissions-Policy`.
- `WorkflowVersion` and `AuditLog` are **immutable** at the model and queryset
  layer.
- **Secrets come only from the environment.** The values in `.env.example` are
  public examples, and `config.settings.prod` refuses to start with any of them.

Full detail in [SECURITY.md](SECURITY.md).

### Compliance boundary

This platform automates accounts an organization **owns or is authorized to
operate**, exclusively through **official provider APIs** with **approved
credentials**. It does not include, and will not accept contributions adding:

browser automation of third-party platforms · CAPTCHA solving or bypassing ·
credential harvesting · automated account creation · fingerprint spoofing ·
rate-limit evasion · proxy rotation to avoid bans, restrictions, or detection ·
scraping of private APIs

Two features are named to keep the line clear. **Jitter is a Load Distribution
Window** — it spreads job starts to smooth internal load and respect provider
quotas; it never varies identity, headers, or routing. **Egress profiles**
describe *approved company network routes* (for example a corporate gateway
whose address a provider has allow-listed); selection is deterministic and every
run records the profile it used, which is the opposite of an anonymity feature.

---

## Getting started

### Docker installation (recommended)

```bash
git clone <repository-url>
cd multi-account-workflow-orchestrator
cp .env.example .env
docker compose up --build
```

Then seed the demo organization and sign in:

```bash
docker compose exec web python manage.py seed_demo
```

Open **http://localhost:8100** and sign in as `owner@northstar.example.com`
with the password printed by the seed command (`DemoPass123!` by default).
Other demo users — `admin@`, `operator@`, and `viewer@northstar.example.com` —
show how the interface changes by role.

This starts five services: `web` (:8100), `worker`, `beat`, `db` (PostgreSQL),
and `redis`. Migrations run automatically on boot.

> The demo stack uses `config.settings.demo`, which accepts the public example
> secrets in `.env.example`. Generate real secrets and switch to
> `config.settings.prod` before deploying anywhere — see
> [DEPLOYMENT.md](DEPLOYMENT.md).

### Local installation

Requires Python 3.12+ (3.13 recommended).

```bash
git clone <repository-url>
cd multi-account-workflow-orchestrator

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

cp .env.example .env
```

Set `DJANGO_SETTINGS_MODULE=config.settings.dev` in `.env`, then:

```bash
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 8100
```

With `DATABASE_URL` unset, dev settings fall back to SQLite — fine for browsing
the interface, but SQLite serialises writers, so use PostgreSQL for anything
involving the engine. The quickest path is to borrow the containers:

```bash
docker compose up -d db redis
# in .env:
#   DATABASE_URL=postgresql://app_user:change-me@localhost:5432/orchestrator
#   REDIS_URL=redis://localhost:6379/0
```

### Environment configuration

Every setting is environment-driven; `.env.example` documents all of them, and
[ENVIRONMENT.md](ENVIRONMENT.md) explains each one. The two that always need
real values outside the demo:

```bash
# Django secret key
python -c "import secrets; print(secrets.token_urlsafe(64))"

# Field encryption key (protects connected-account credentials)
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### Database migrations

```bash
python manage.py migrate                            # apply
python manage.py makemigrations --check --dry-run   # verify none are missing
# Docker: docker compose exec web python manage.py migrate
```

### Demo data

```bash
python manage.py seed_demo            # create the demo organization
python manage.py seed_demo --flush    # rebuild it from scratch
```

Seeds a fictional organization (Northstar Operations) with four users covering
every role, 28 connected accounts, account groups, egress profiles, five
workflows, schedules, and two weeks of run history. All of it is invented — no
real customer, provider, or credential. Never run it against production data.

### Workers and scheduler

The Docker stack runs both already. Standalone:

```bash
# Worker — executes account jobs
celery -A config worker -Q default,jobs,webhooks -l INFO
# On Windows add: --pool=solo

# Scheduler — schedules, crash recovery, webhook retries, health snapshots
celery -A config beat -l INFO
```

---

## Testing

```bash
pytest                    # full suite; no services needed (SQLite + fakeredis)
ruff check .              # lint
python manage.py check    # Django system checks
```

To run against real services the way CI does:

```bash
docker compose up -d db redis
DATABASE_URL=postgresql://app_user:change-me@localhost:5432/orchestrator \
TEST_REDIS_URL=redis://localhost:6379/1 pytest
```

**Results on this codebase:** 120 tests pass on SQLite + fakeredis, and the same
suite passes against PostgreSQL 17 + Redis 7. Coverage spans authentication and
lockout, the RBAC matrix, cross-organization isolation, encryption and
redaction, workflow version immutability, idempotent execution, duplicate-run
prevention, concurrency limits, retry/backoff, `Retry-After` handling, the
circuit breaker, approval flows, crash recovery, schedule and jitter behaviour,
webhook signatures, API key scopes, and audit generation. Details in
[TESTING.md](TESTING.md).

### Load test

```bash
docker compose up -d db redis        # PostgreSQL strongly recommended
python manage.py load_test           # 1,000 accounts, 10,000 jobs
```

Drives every job through the real engine, then verifies no duplicate side
effects occurred and reports throughput, retries, requeues, and queue depth.
**Measured on this codebase** (10,000 jobs, concurrency 200, PostgreSQL + Redis
in Docker on a developer laptop): 10,000/10,000 completed in 169.5s ≈ **59
jobs/s with zero duplicate executions**. That figure characterises the engine
against the in-process Demo Provider — it is not a claim about production
capacity with a real provider's latency and rate limits.

### Interface checks

```bash
python scripts/verify_pages.py        # every page, both themes
python scripts/capture_screenshots.py # regenerate docs/screenshots
```

`verify_pages.py` visits 29 pages in both themes and fails on any console
error, unreadable text, or horizontal overflow.

---

## API

The REST API lives under `/api/v1/` and covers accounts, groups, workflows,
runs (including pause/resume/cancel/retry/clone), approvals, and health.
Authenticate with a session or a scoped API key:

```bash
curl -H "Authorization: Api-Key mao_<prefix>_<secret>" \
     http://localhost:8100/api/v1/health/
```

Full reference — endpoints, scopes, webhook signature verification, and inbound
triggers — in **[API.md](API.md)**.

---

## Project structure

```
config/              settings (base/dev/demo/prod/test), Celery app, root URLs
apps/                14 Django apps — see "Core modules" above
  runs/engine.py     the AsyncIO execution engine
templates/           server-rendered interface
static/              theme tokens, theme bootstrap, vendored libraries
scripts/             screenshot capture and page verification
tests/               pytest suite
docker/              Dockerfile and entrypoint
docs/screenshots/    interface screenshots used above
```

---

## Documentation

| Document | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Apps, data model, engine design, adding a provider |
| [API.md](API.md) | REST API, API keys, webhooks in and out |
| [SECURITY.md](SECURITY.md) | Security model, RBAC, encryption, compliance boundary |
| [ENVIRONMENT.md](ENVIRONMENT.md) | Every environment variable |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Docker, scaling, TLS, backups |
| [TESTING.md](TESTING.md) | Test layout, load test, CI |
| [RUNBOOK.md](RUNBOOK.md) | Operations: recovery, rotation, backup and restore |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Setup, conventions, review expectations |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | Community standards |
| [CHANGELOG.md](CHANGELOG.md) | Release history |

---

## Contributing

Contributions are welcome — please read [CONTRIBUTING.md](CONTRIBUTING.md)
first for the environment setup, the conventions the codebase follows, and the
checks a change needs to pass. The
[compliance boundary](#compliance-boundary) is not negotiable.

## Reporting a security issue

Please do not open a public issue for security problems. Report privately
through GitHub's [security advisories](../../security/advisories/new); see
[SECURITY.md](SECURITY.md#reporting-a-vulnerability) for what to include and
what to expect.

## License

Source-available — see [LICENSE](LICENSE). The code is published to be read and
evaluated; it may be run locally for evaluation, but production use,
redistribution, and derivative works require written permission. Third-party
dependencies keep their own licenses.
