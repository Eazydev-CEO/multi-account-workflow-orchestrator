# Contributing

Thanks for taking an interest in the project. This document covers how to get
a working environment, the conventions the codebase follows, and what a change
needs before it can be merged.

## Getting set up

```bash
git clone <repository-url>
cd multi-account-workflow-orchestrator
cp .env.example .env
docker compose up --build
docker compose exec web python manage.py seed_demo
```

Prefer running Django on the host? See [README.md](README.md#local-installation).
The application always serves on **port 8100**.

## Ground rules

These are not style preferences — a change that breaks one of them will be
asked for revision.

### 1. The compliance boundary is not negotiable

The platform automates accounts an organization owns or is authorized to
operate, using **official provider APIs with approved credentials**. Pull
requests introducing any of the following will be closed:

- browser automation of third-party platforms
- CAPTCHA solving or bypassing
- credential harvesting
- automated account creation
- device or browser fingerprint spoofing
- rate-limit evasion (429 and `Retry-After` are honoured as hard signals)
- proxy rotation intended to avoid bans, restrictions, or detection
- scraping of private or undocumented APIs

Two features are deliberately named to keep this clear: "jitter" is a **Load
Distribution Window** for smoothing internal load, and **egress profiles**
describe approved, logged company network routes. Neither may be repurposed
for evasion. See [SECURITY.md](SECURITY.md).

### 2. Secrets never leak

Credentials live in `EncryptedTextField`; the UI shows only
`credential_hint`. Anything entering an audit record, log line, step output, or
API response passes through `apps.core.redaction.redact`. Never add a secret
value to a template, fixture, test, or docstring.

### 3. Authorization is enforced in the backend

Every mutating view and API endpoint checks permissions through
`org_permission_required(Perm.X)` or a DRF permission class. Templates only
*hide* controls — hiding is not enforcement.

### 4. Organization isolation on every query

Org-scoped querysets filter by `request.organization`; detail lookups use
`get_object_or_404(Model, pk=..., organization=request.organization)` so a
cross-organization probe returns 404 rather than leaking existence.

### 5. Immutability is real

`WorkflowVersion` and `AuditLog` refuse updates and deletes at the model and
queryset layer. Don't work around them — publish a new version, or write a new
audit record.

### 6. Audit anything sensitive

Call `apps.audits.services.record_audit` when accounts, workflows, run control,
approvals, roles, API keys, egress profiles, or schedules change.

## Code layout

```
config/            settings (base/dev/demo/prod/test), Celery app, root URLs
apps/core/         encryption, redaction, Redis primitives, RBAC, middleware,
                   health checks, seed_demo + load_test commands
apps/accounts/     custom user (email login), verification, login lockout
apps/orgs/         organizations, memberships/roles, invitations, active-org
apps/providers/    adapter contract, registry, demo provider, provider health
apps/connected/    connected accounts (encrypted credentials), account groups
apps/egress/       egress profiles and health checks
apps/workflows/    templates, immutable versions, step schema (steps.py)
apps/schedules/    one-time/interval/cron schedules, dispatch task
apps/runs/         runs, jobs, step executions, services, ASYNC ENGINE
                   (engine.py), Celery tasks incl. recovery and finalize
apps/approvals/    approval requests, decisions, resume logic
apps/notifications/ notification center, email preferences, fanout
apps/audits/       immutable audit log
apps/integrations/ API keys, DRF auth/permissions, REST API, webhooks
apps/ui/           dashboard and system health
templates/, static/ interface (Bootstrap 5 vendored, Chart.js, jQuery)
tests/             pytest suite (fixtures in conftest.py)
```

## Conventions

- **Services over fat views.** Mutations live in `apps/<app>/services.py`;
  views stay thin.
- **Engine changes** (`apps/runs/engine.py`) — a plain asyncio coroutine driven
  by Celery (`execute_account_job`) or in-loop batches (`execute_jobs_batch`).
  Database access goes through the `_db`-wrapped helpers. Keep per-step work at
  roughly two ORM round trips. **Any wait longer than ~60s must requeue** rather
  than occupy a worker.
- **Tests that drive the engine** need `pytest.mark.django_db(transaction=True)`,
  because worker threads must observe committed rows — see `tests/test_engine.py`.
- **Adding a provider** — subclass `ProviderAdapter`, decorate with `@register`,
  import it from `apps/providers/apps.py::ready()`. Core workflow logic must not
  change. See [ARCHITECTURE.md](ARCHITECTURE.md#adding-a-provider-adapter).
- **New periodic job** — add the task, then register its cadence in
  `config/settings/base.py::CELERY_BEAT_SCHEDULE`.
- **Templates** — extend `base.html`; status chips use `chip chip-<status>`;
  dangerous actions carry `data-confirm="…"`.
- **Interface colours come from tokens.** Never hardcode a colour in a rule or
  an inline style — add or reuse a `--mao-*` token in `static/css/theme.css` so
  both themes stay correct.
- **Inline `<script>` needs `nonce="{{ request.csp_nonce }}"`.** The Content
  Security Policy has no `'unsafe-inline'`; a script without the nonce is
  blocked by the browser.

## Before opening a pull request

```bash
ruff check .
python manage.py check
python manage.py makemigrations --check --dry-run
pytest
```

All four must pass; CI runs the same checks plus a Docker build. Update the
documentation that matches your change:

| Change | Update |
|---|---|
| Models or engine behaviour | `ARCHITECTURE.md` |
| Endpoints | `API.md` |
| Environment variables | `ENVIRONMENT.md` and `.env.example` |
| Security-relevant behaviour | `SECURITY.md` |
| Operational behaviour | `RUNBOOK.md` |
| Anything user-visible | `CHANGELOG.md` |

## Reporting bugs and requesting features

Open an issue using the relevant template. For anything security-sensitive,
follow [SECURITY.md](SECURITY.md#reporting-a-vulnerability) instead of filing a
public issue.

## Code of conduct

Participation is governed by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
