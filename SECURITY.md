# Security

This document describes the security model of the orchestrator: the boundaries it refuses
to cross, the controls it implements, and — equally important — the limits of what has
actually been verified. See [Assurance and limitations](#assurance-and-limitations) before
relying on any of it.

## Compliance boundaries (what this platform will not do)

The orchestrator exists to run **approved workflows on accounts the business owns or is
explicitly authorized to operate**, exclusively through **official provider APIs** with
**approved OAuth/API credentials**. The following are out of scope by design and must not
be added:

- Browser automation of third-party platforms
- CAPTCHA solving or bypassing
- Credential harvesting of any kind
- Automated account creation
- Device/browser fingerprint spoofing
- Rate-limit evasion (429/Retry-After are honoured as hard signals)
- Proxy rotation or any egress trickery aimed at avoiding bans, restrictions, or detection
- Scraping private/undocumented APIs
- Any workflow that violates a provider's terms of service

Two features often abused elsewhere are deliberately constrained here:

- **Jitter** is a *Load Distribution Window*: it spreads job starts across a bounded
  window so bulk runs don't spike our own infrastructure or a provider's quota. It is
  labelled that way in the UI and never randomizes identity, headers, or routes.
- **Egress profiles** describe *approved company network routes* (e.g. a corporate
  gateway whose static IP a provider has allow-listed). Selection is deterministic,
  logged on every run (`WorkflowRun.egress_profile`), and auditable — the opposite of an
  anonymization feature.

## Authentication & session security

- Email-verified accounts only; verification tokens invalidate on use/password change.
- Passwords: Django validators (min length 12, common/numeric/similarity) + Argon2 hashing
  (`argon2-cffi` is an explicit dependency; `Argon2PasswordHasher` is first in
  `PASSWORD_HASHERS`).
- Login protections (Redis-backed):
  - per-IP rate limit (`LOGIN_RATE_LIMIT_PER_MINUTE`, default 10/min → HTTP 429),
  - lockout after `LOGIN_MAX_FAILURES` failures per email *and* per IP for
    `LOGIN_LOCKOUT_MINUTES` (default 5 failures / 15 min → HTTP 423), audited.
- Sessions: `HttpOnly`, `SameSite=Lax`, `Secure` in production; CSRF on all forms;
  logout is POST-only.

## Authorization (RBAC + isolation)

- Roles per organization: **Owner > Admin > Operator > Viewer** (`apps/core/rbac.py`).
  Enforced in backend code — view decorators (`org_permission_required`), DRF permission
  classes (`OrgPermission`), and services — never only in templates.
- Capability matrix highlights: only Owners manage org settings/owners; Admins manage
  accounts/workflows/schedules/keys/webhooks/egress and decide approvals; Operators
  start and control runs; Viewers read.
- **Org isolation / IDOR**: every org-scoped queryset filters by the request's bound
  organization (session active-org or API-key org). Object lookups are
  `get_object_or_404(..., organization=request.organization)` → cross-org probes return
  404. Covered by tests (`tests/test_rbac_isolation.py`, `tests/test_api.py`).
- Member management guards: cannot manage peers/seniors (except Owner), cannot demote or
  remove the last Owner, only Owners grant Owner.

## Secrets & encryption

- Provider credentials and webhook secrets are encrypted at rest with **Fernet**
  (AES-128-CBC + HMAC-SHA256) via `EncryptedTextField`, key = `FIELD_ENCRYPTION_KEY`
  (env only). Values are stored as `enc:v1:…` so a future key/algorithm rotation can
  introduce `enc:v2:` alongside without a big-bang migration. Values that are not in a
  recognised encrypted format are refused rather than guessed at.
- Secrets are **never** rendered in UI (masked `credential_hint` only), never in Django
  admin, never serialized by the API, never logged, never stored in audit metadata or
  step outputs — everything passes `apps.core.redaction.redact`, which masks sensitive
  key names *and* token-looking values (bearer tokens, long opaque strings), recursing
  through nested dicts/lists with a depth limit.
- API keys: only SHA-256 hashes are stored; the full key (`mao_<prefix>_<secret>`) is
  shown exactly once. Comparison is constant-time (`hmac.compare_digest`).
- Inbound trigger tokens and invitation tokens are high-entropy
  (`secrets.token_urlsafe(32)`). Trigger tokens are compared constant-time and an
  invalid template/token combination returns a uniform 404; invitation tokens are
  looked up by their unique indexed column.

## Secrets and configuration

All secrets and environment-specific values come from environment variables (loaded from
`.env`); nothing sensitive is hardcoded. The repository ships four settings modules, and
which one you boot is itself a security decision:

| Module | Purpose | Example secrets |
|---|---|---|
| `config.settings.dev` | Local development, SQLite fallback when `DATABASE_URL` is unset | Accepted |
| `config.settings.demo` | Local Docker demo stack (the compose default) | Accepted, warns at boot |
| `config.settings.prod` | Deployment | **Refused — will not boot** |
| `config.settings.test` | pytest (SQLite + fakeredis) | Accepted |

- **`.env.example` ships PUBLIC example values.** It exists so that
  `cp .env.example .env && docker compose up --build` works on a fresh clone. Everything
  in it — `DJANGO_SECRET_KEY=replace-with-a-secure-secret`,
  `FIELD_ENCRYPTION_KEY=replace-with-a-generated-fernet-key`, the database password — is
  published in the repository and therefore known to everyone. It is not a starting point
  to edit lightly; it is a set of values that must all be replaced before any real use.
- **`config.settings.prod` refuses every placeholder and example value.** `SECRET_KEY` and
  `FIELD_ENCRYPTION_KEY` are checked with `config.settings.env.is_placeholder`, which
  rejects the empty string, `change-me`, `replace-me`, the `replace-with-…` placeholders,
  the published example secret key, and the published example Fernet key
  (`ZXhhbXBsZS1rZXktZG8tbm90LXVzZS1pbi1wcm9kISE=`, which base64-decodes to the literal
  ASCII string `example-key-do-not-use-in-prod!!`). Each raises `ImproperlyConfigured` at
  import time with the command to generate a real value, so the failure is a refusal to
  start rather than a quietly insecure deployment. Production also requires a
  PostgreSQL `DATABASE_URL`; the SQLite fallback is unavailable there.
- **`config.settings.demo` accepts those values for local demonstration ONLY**, and
  substitutes them explicitly when the environment leaves them as placeholders. It is
  production-*shaped* (`DEBUG=False`, PostgreSQL, Redis, real workers) but is **not a
  deployment target**: it permits keys that are public knowledge. It logs a warning at
  boot saying exactly that. `config.settings.dev` likewise pins the published example
  Fernet key deliberately, so that locally seeded data still decrypts after a restart.
- The one-way door here is the encryption key. Anyone can decrypt `enc:v1:` ciphertext
  produced under the example key, so connected-account credentials stored in a demo
  database should be treated as public. Never seed or store real credentials under demo
  or dev settings.
- CI asserts the refusal rather than trusting the comment: the `lint` job boots
  `config.settings.prod` with the published example secrets and fails if `manage.py check`
  succeeds. A separate `secrets` job runs gitleaks over the repository.

## Transport & headers

- **Content-Security-Policy is nonce-based.** `apps.core.middleware.SecurityHeadersMiddleware`
  generates a fresh nonce per request (`secrets.token_urlsafe(16)`), exposes it as
  `request.csp_nonce`, and substitutes it into the `{nonce}` placeholder in
  `settings.CONTENT_SECURITY_POLICY`:

  ```
  default-src 'self';
  script-src 'self' 'nonce-<per-request>';
  style-src 'self' 'unsafe-inline';
  img-src 'self' data:;
  font-src 'self';
  connect-src 'self';
  frame-ancestors 'none';
  form-action 'self';
  base-uri 'self'
  ```

  **Why a nonce.** A handful of pages need inline `<script>` blocks to hand
  server-rendered values to the browser. The easy fix is `script-src 'unsafe-inline'`,
  but that disables the policy's main job: it re-permits *every* inline script, including
  one injected through an XSS hole. The nonce instead allow-lists those specific scripts
  individually — each carries `nonce="{{ request.csp_nonce }}"`, the value is
  unpredictable and changes every request, and injected markup cannot guess it. The
  failure mode is also the right way round: forget the nonce and the browser blocks the
  script, so the page visibly breaks rather than silently downgrading the policy.
  All JS/CSS/fonts are vendored locally, so `'self'` suffices and no third-party origin
  appears anywhere in the policy.
- `style-src` still carries `'unsafe-inline'` — inline `style=` attributes remain in the
  templates. This is a known gap, weaker than the script policy, and narrower in impact.
- `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`,
  `Permissions-Policy` disabling geolocation/microphone/camera/payment/USB, and
  `Cross-Origin-Opener-Policy: same-origin`.
- Production adds HSTS (30 days, includeSubDomains, preload), SSL redirect, secure
  cookies, and honours `X-Forwarded-Proto` from your proxy.
- Error pages (`templates/403.html`, `404.html`, `500.html`) are themed and reveal no
  stack traces or internals.

## API & webhook security

- REST API: session (CSRF-protected) or `Authorization: Api-Key …`. Keys are **scoped**
  (`read`, `accounts:write`, `groups:write`, `runs:write`, `approvals:write`) and
  organization-bound; per-key rate limiting (`API_AUTH_RATE_LIMIT_PER_MINUTE`) runs
  before any work. Errors are opaque (no stack traces — custom exception handler).
- Outbound webhooks: HMAC-SHA256 signature `X-MAO-Signature: t=<ts>,v1=<hex>` over
  `"{timestamp}.{body}"` with a per-endpoint secret; receivers should verify with
  constant-time comparison and reject stale timestamps (>5 min). Delivery has bounded
  retries with logged outcomes.
- Inbound workflow triggers: per-workflow token, rate-limited, require **explicit**
  account/group targets, support idempotency keys against replay.

## Execution safety

- Idempotency keys at run/job/step level; unique DB constraints
  (`run.idempotency_key`, `(run, account)`, `(job, step_index)`) prevent duplicate
  execution; adapters replay rather than repeat.
- Redis concurrency slots cap per-account / per-workflow / per-provider / per-org
  parallelism; circuit breaker stops hammering a failing provider; `Retry-After` is
  always respected.
- Audit log is append-only at the model and queryset layer; actor labels survive user
  deletion.

## Error monitoring

Structured JSON logs by default. `ERROR_MONITORING_DSN` is reserved for a Sentry-style
SDK — initialise it in `config/settings/prod.py` with `send_default_pii=False` (comment
placeholder included) so tokens never leave the platform.

## Assurance and limitations

Be clear about what stands behind the sections above:

- **No third-party security audit or penetration test has been performed.** None is
  planned. This is a portfolio project.
- **The application has never been run in production**, and no real provider integration
  exists — the shipped adapter is an in-process Demo Provider.
- What *is* verified is the automated test suite listed in [TESTING.md](TESTING.md):
  120 tests passing on both SQLite + fakeredis and PostgreSQL 17 + Redis 7, covering
  encryption at rest and redaction (`test_encryption_redaction.py`), the role matrix and
  cross-org IDOR 404s (`test_rbac_isolation.py`), lockout and login rate limiting
  (`test_auth.py`), API key hashing/scopes/isolation/rate limits (`test_api.py`), webhook
  signature roundtrip/tamper/staleness (`test_webhooks.py`), and audit immutability
  (`test_audit_and_health.py`). CI additionally asserts that production settings refuse
  the published example secrets, and runs gitleaks.
- The CSP has **no dedicated unit test**. `scripts/verify_pages.py` renders 58 pages
  across both themes and fails on console errors, which is what a missing or mismatched
  nonce would produce — indirect coverage, not a policy assertion.
- The 10k-job load test (10,000 jobs / 1,000 accounts, ~59 jobs/s, zero duplicate side
  effects) exercises the idempotency and concurrency machinery against the Demo Provider
  on a developer laptop. It is evidence about correctness under contention, not a
  capacity or resilience claim.
- Passing tests are not a security guarantee. Treat this document as a description of
  intent and implementation, not as an assurance report.

## Production checklist

- [ ] `DJANGO_SETTINGS_MODULE=config.settings.prod` (not `demo` — demo accepts public
      example secrets by design)
- [ ] `DJANGO_SECRET_KEY` and `FIELD_ENCRYPTION_KEY` generated fresh and unique, stored in
      a secret manager (prod refuses placeholders and the published example values)
- [ ] Every other value from `.env.example` replaced — especially `POSTGRES_PASSWORD`
- [ ] `DEBUG=false`, correct `ALLOWED_HOSTS`, `SITE_URL`, `CSRF_TRUSTED_ORIGINS`
- [ ] PostgreSQL (`DATABASE_URL` required) + Redis reachable only from the app network;
      TLS at the proxy
- [ ] Real SMTP configured; webhook endpoints use HTTPS URLs
- [ ] Backups scheduled and restore-tested (RUNBOOK.md)
- [ ] `seed_demo` never run in production
- [ ] No data carried over from a demo/dev database — credentials there were encrypted
      with a public key

## Reporting a vulnerability

Please report security issues privately through **GitHub private security advisories**:
[open a draft advisory](../../security/advisories/new). Do not open a public issue for a
vulnerability.

Helpful reports include:

- affected component or file path, and the version/commit,
- reproduction steps or a proof of concept,
- the impact you believe it has, and any suggested fix.

**No formal SLA.** This is a portfolio project maintained on a best-effort basis in spare
time — expect an acknowledgement when the maintainer next picks up the repository, not
within a fixed window. Reports are still genuinely welcome.

Please do not test against production organizations you do not own. The demo stack is the
right place to reproduce anything.
