# Testing

## Running the suite

```bash
git clone <repository-url>
cd multi-account-workflow-orchestrator
pip install -r requirements-dev.txt

pytest                          # whole suite — 120 tests
pytest tests/test_engine.py     # one file
pytest -k approval              # one topic
```

Default test settings (`config.settings.test`) need **no services**: SQLite (a file-based
test DB, so the engine's worker threads share it) + in-process fakeredis + eager Celery +
locmem email. Password hashing drops to MD5 for speed, and engine timings are shortened so
recovery/breaker tests stay deterministic.

The same 120 tests also pass against **PostgreSQL 17 + Redis 7**, which is what CI runs.
Point the suite at real services with two environment variables:

```bash
docker compose up -d db redis

# macOS/Linux
export DATABASE_URL=postgresql://app_user:change-me@localhost:5432/orchestrator
export TEST_REDIS_URL=redis://localhost:6379/1
pytest
```

Use the credentials from your `.env` (`.env.example` ships `app_user` / `change-me` for the
local demo stack). On Windows PowerShell, set them with `$env:DATABASE_URL = "..."`. If
5432 or 6379 are already taken on your machine, set `POSTGRES_HOST_PORT` / `REDIS_HOST_PORT`
in `.env` and use the ports you chose — the containers always listen on the standard ports
internally.

`TEST_REDIS_URL` is the switch: unset means fakeredis, set means a real Redis.

## Layout & coverage

| File | Tests | Covers |
|---|---|---|
| `tests/conftest.py` | — | Org-with-4-roles fixture, account/workflow factories, Redis flush between tests |
| `test_auth.py` | 8 | Registration→owner org, weak-password rejection, email verification, unverified block, login/logout audit, **lockout**, **login rate limit**, password reset |
| `test_rbac_isolation.py` | 10 | Role matrix, backend permission checks per role, **cross-org IDOR 404s**, org switcher guard, org-scoped list filtering, last-owner protection, admin cannot grant owner, role-change audit |
| `test_encryption_redaction.py` | 6 | **Fernet at rest** (raw DB bytes), decrypt roundtrip, masked hints, redaction of keys + token-like values, audit metadata redaction, identifier masking |
| `test_workflows.py` | 8 | Step-schema validation errors, step-id normalisation, publish rules, **version immutability**, pause/resume/archive, draft can't run, clone, runs pin their version |
| `test_engine.py` | 17 | Completion, **idempotent replay (single side effect)**, duplicate-run prevention (unique keys + (run,account)), retry/backoff, retries-exhausted, permanent-fail-fast, **429 Retry-After honoured**, long 429 requeues, **circuit breaker**, transform/condition/delay/mark, goto-loop guard, inactive targets skipped, cooperative cancel, **slot-contention requeue**, batch driver, **slot release (no leaks)** |
| `test_concurrency_primitives.py` | 8 | Slot bounds, all-or-nothing acquisition, distributed-lock exclusivity + owner-safe release + thread contention, rate-limit window, breaker lifecycle incl. half-open probe |
| `test_recovery.py` | 5 | **Stale-heartbeat recovery**, give-up after max attempts, healthy jobs untouched, lost-delivery redelivery, missed scheduled runs dispatched |
| `test_approvals.py` | 9 | Run gates for operators, auto-approve for approvers, approve→auto-resume, **reject requires reason** + fails run, re-decide blocked, operator 403 on decide, **step checkpoints park & resume**, checkpoint rejection, notification fanout |
| `test_schedules.py` | 11 | once/interval/**cron with timezone** next-run math, invalid cron, preview, dispatcher fires+advances+one-time-disable, no-runnable-targets error, **LDW spread within window**, zero-window immediacy, run records its LDW |
| `test_webhooks.py` | 11 | **Signature roundtrip/tamper/stale**, subscription filtering, signed delivery, **retry schedule → exhausted**, retry beat, run-failure→webhook end-to-end, inbound trigger token 404, explicit-targets requirement, **inbound replay rejected**, manual workflows not webhook-triggerable |
| `test_api.py` | 11 | Key auth + hashing, malformed/revoked keys, unauthenticated 401, **scope enforcement**, **cross-org isolation via API**, run start/control/clone, **duplicate idempotency key → 400**, session-role enforcement, approval decide scope, health endpoint, **per-key rate limit** |
| `test_audit_and_health.py` | 9 | **Audit immutability** (save/update/delete refused), actor-label survival, lifecycle audit trail, DB/Redis checks, provider health transitions, health snapshot task, failure notifications + email prefs, backlog dedupe |
| `test_run_actions.py` | 7 | Pause/resume/cancel/retry/clone, **pre-flight preview warnings**, egress profile recording, missing-profile fallback |

Engine-driving tests use `django_db(transaction=True)` because the engine's DB helpers run
in worker threads and must see committed rows.

## Load test

```bash
docker compose up -d db redis     # strongly recommended (SQLite serialises writers)
python manage.py load_test        # defaults: 1,000 accounts, 10,000 jobs, concurrency 200
python manage.py load_test --accounts 200 --jobs 1000 --concurrency 100 --fail-rate 0.02
```

The command seeds an isolated org, publishes a 1-step demo workflow, drives every job
through the **real engine** (`execute_jobs_batch`), then verifies and reports:

- `duplicate side effects` **must be 0** (DemoProvider idempotency ledger),
- unique idempotency keys == jobs created,
- all jobs terminal; failures only when injected via `--fail-rate`,
- throughput (jobs/s), step retries, engine requeues, queue depth.

Non-zero duplicates or non-terminal jobs make the command exit non-zero.

### Measured result

At default scale against PostgreSQL + Redis in Docker, on a developer laptop:

| Metric | Value |
|---|---|
| Jobs completed | 10,000 / 10,000 |
| Accounts | 1,000 |
| Concurrency | 200 |
| Wall time | 169.5s |
| Throughput | ~59 jobs/s |
| Duplicate side effects | 0 |

**Read this narrowly.** Every provider call went to the in-process **Demo Provider**, so
the number measures the orchestrator's own overhead — scheduling, locking, slot accounting,
and DB writes — with no network I/O. It is **not** a production capacity claim: real
throughput is bounded by whatever provider you integrate and its rate limits. The zero
duplicates figure is the load-relevant correctness result: no side effect fired twice
under 200-way concurrency.

## Interface checks

Two Playwright scripts exercise the running app. Both need the stack up and
`python manage.py seed_demo` run first, and both accept `--base-url` (default
`http://localhost:8100`) and `--password` (default `DemoPass123!`).

```bash
pip install playwright && playwright install chromium
python manage.py seed_demo --flush

python scripts/verify_pages.py
python scripts/capture_screenshots.py
```

**`scripts/verify_pages.py`** — the release gate for the UI. It visits 4 public pages
signed out and 25 authenticated pages signed in as the seeded demo owner (**29 pages**),
in **both themes** = 58 page renders. Each render fails on:

- an unexpected HTTP status (the 404 page is expected to actually 404),
- any browser console error or uncaught page error,
- **unreadable text** — a leaf text node whose colour contrasts with its own resolved
  background at less than 2.0:1 (this catches a token that only works in one theme;
  it is a smoke test, not a WCAG audit),
- **horizontal overflow** — `scrollWidth` exceeding the 1440px viewport.

It then checks the theme toggle itself: that clicking it flips `data-theme`, that the
choice persists to `localStorage`, and that it survives a reload. Exits non-zero on any
problem. Latest run: **58 renders, zero problems.**

**`scripts/capture_screenshots.py`** — regenerates the documentation screenshots. Signs in,
visits 4 pages in both themes at a fixed 1440x1000 viewport, waits for fonts/charts/spinners
to settle, strips time-based toasts for deterministic output, and writes PNGs to
`docs/screenshots/`. It also fails on console errors, so a broken page fails the capture
instead of producing a broken screenshot. Session state is kept in memory only.

## CI

`.github/workflows/ci.yml` runs five jobs on every push to `main`, every pull request, and
on manual dispatch:

| Job | What it does |
|---|---|
| **lint** | `ruff check`, `manage.py check`, and a guard asserting **`config.settings.prod` refuses to boot with the published example secrets** (it feeds the `.env.example` placeholders in and fails if the check passes) |
| **migrations** | `makemigrations --check --dry-run` — model changes must ship with their migration |
| **test** | Full `pytest` against **PostgreSQL 17 + Redis 7** services, then a reduced load test (50 accounts / 200 jobs / concurrency 40) as an engine smoke check |
| **secrets** | `gitleaks` scan over the full history |
| **docker** | `docker compose config`, builds the `web` image, boots `db`+`redis`+`web` from `.env.example`, and polls until `/auth/login/` returns 200 |

Two things CI deliberately does **not** do:

- **There is no `ruff format` gate.** Only `ruff check` (lint) runs. Formatting is not
  enforced in CI, so a differently formatted patch will not fail the build.
- The interface checks above are **not** in CI — they need a seeded, running stack and a
  browser. Run them locally before a release.

## What is not covered

Worth being explicit about, because the suite's green tick does not mean these are settled:

- **No production run.** The application has never been deployed or operated in production.
- **No real provider.** Every test and the load test run against the in-process Demo
  Provider. No integration with a real provider API exists, so nothing here validates real
  auth flows, real rate limits, or real error taxonomies.
- **No security audit.** There are tests for specific security behaviours — encryption at
  rest, redaction, RBAC, org isolation, lockout, rate limits, webhook signatures — but
  passing them is not the same as a review of the system's security.
- **No browser-level test of the app under load**, and no performance baseline for anything
  other than the Demo-Provider path described above.
