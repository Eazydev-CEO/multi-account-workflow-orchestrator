# REST API & Webhooks

Base URL: `http://localhost:8100/api/v1/` · JSON only (the JSON renderer is the only one
registered — there is no browsable API) · list endpoints are paginated (`?page=N`, 25/page,
`{"count", "next", "previous", "results": [...]}`).

## Authentication

**API key (recommended for integrations)**

```
Authorization: Api-Key mao_<prefix>_<secret>
```

Keys are issued on *API & Webhooks* (`/settings/api/`, Admin/Owner), scoped,
organization-bound, and stored only as a SHA-256 hash of the full key — the key itself is
shown exactly once at creation. Lookup is by prefix, then a constant-time hash compare.
Rate limiting is per key prefix and runs *before* the key is validated
(`API_AUTH_RATE_LIMIT_PER_MINUTE`, default 120/min → 429). Revoke instantly from the same
page; revoked or expired keys fail authentication immediately.

| Scope | Grants |
|---|---|
| `read` | GET on every resource below |
| `accounts:write` | create/update/delete connected accounts |
| `groups:write` | create/update/delete account groups |
| `runs:write` | create/update/delete workflows, publish, start runs, run control |
| `approvals:write` | decide approvals |

A read accepts either `read` **or** that resource's write scope, so a key holding only
`runs:write` can still `GET /runs/`. Write scopes never imply each other. Keys have no
membership attached: they authenticate as a key principal bound to one organization, and
audit records written through them carry no actor.

**Session** — the same endpoints work with a logged-in session (CSRF required). The
organization comes from the active-org middleware and role permissions apply instead of
scopes:

| Role | API surface |
|---|---|
| Viewer | GET on everything below |
| Operator | + start runs, run control (pause/resume/cancel/retry/clone) |
| Admin | + manage accounts, groups, workflows, publish, decide approvals |
| Owner | everything Admin has |

Note the deliberate asymmetry: the `runs:write` **scope** covers both workflow authoring and
run execution, but for **session** users those are separate permissions — an Operator can
start a run yet cannot create or publish a workflow.

## Endpoints

| Method & path | Purpose | Scope |
|---|---|---|
| `GET /health/` | DB/Redis/queue depths/workers + provider health | `read` |
| `GET /accounts/` `?provider=&status=` | List connected accounts | `read` |
| `POST /accounts/` | Connect an account (`api_token` write-only) | `accounts:write` |
| `GET /accounts/{id}/` | Retrieve | `read` |
| `PUT/PATCH/DELETE /accounts/{id}/` | Update (`provider` is immutable) / remove | `accounts:write` |
| `GET /groups/` · `GET /groups/{id}/` | Account groups | `read` |
| `POST/PUT/PATCH/DELETE /groups/` `/groups/{id}/` | Static (`account_ids`) or dynamic (`is_dynamic` + `filters`) | `groups:write` |
| `GET /workflows/` · `GET /workflows/{id}/` | Templates incl. `draft_definition` | `read` |
| `POST/PUT/PATCH/DELETE /workflows/` `/workflows/{id}/` | Author templates | `runs:write` |
| `POST /workflows/{id}/publish/` | Validate draft → immutable version | `runs:write` |
| `GET /runs/` `?status=&workflow=` | List runs | `read` |
| `POST /runs/` | Start a run (below) | `runs:write` |
| `GET /runs/{id}/` · `GET /runs/{id}/jobs/` | Run detail / its jobs (paginated) | `read` |
| `POST /runs/{id}/pause\|resume\|cancel\|retry\|clone/` | Run control | `runs:write` |
| `GET /approvals/` `?status=pending` | Approval queue | `read` |
| `GET /approvals/{id}/` | Approval detail | `read` |
| `POST /approvals/{id}/decide/` | `{"action": "approve\|reject\|request_changes", "reason": "…"}` | `approvals:write` |

Runs and approvals are read-only resources: runs are created by `POST /runs/` and changed
only through the explicit control actions; approvals only through `decide`. Every queryset
is filtered by the request's bound organization, and detail lookups are org-scoped — a valid
key cannot reach another organization's objects by id.

### Start a run

```http
POST /api/v1/runs/
Authorization: Api-Key mao_<prefix>_<secret>
Content-Type: application/json

{
  "workflow_id": 12,
  "account_ids": [3, 5, 9],          // or "group_id": 4
  "variables": {"batch": "nightly"},
  "idempotency_key": "inventory-2026-07-17",   // optional, ≤64 chars, replay-safe
  "scheduled_for": "2026-07-18T09:00:00Z"      // optional, must be timezone-aware
}
```

```json
201 {
  "id": 87,
  "template": 12,
  "workflow_name": "Scheduled Inventory Update",
  "version_number": 1,
  "trigger": "manual",
  "status": "scheduled",
  "idempotency_key": "inventory-2026-07-17",
  "variables": {"batch": "nightly"},
  "scheduled_for": "2026-07-18T09:00:00Z",
  "jitter_seconds": 300,
  "egress_profile_name": "Primary Company Gateway",
  "total_jobs": 3, "completed_jobs": 0, "failed_jobs": 0, "cancelled_jobs": 0,
  "progress_percent": 0, "error": "",
  "started_at": null, "finished_at": null, "created_at": "2026-07-17T08:59:41Z"
}
```

Targeting: supply `account_ids` **or** `group_id` — neither means `400`; if both are given
`group_id` wins. Targets are filtered to accounts that are `active` and whose `provider`
matches the workflow's; if nothing survives the filter you get `400`, so `total_jobs` may be
smaller than the number of ids you sent. The workflow must be published.

Resulting `status`: `waiting_approval` if the workflow sets `requires_approval` and the
caller cannot approve (**always** the case for API keys — they carry no role); `scheduled`
if `scheduled_for` is in the future; otherwise `queued`. Run `variables` are merged over the
version's declared defaults (run wins).

`400` also covers a reused `idempotency_key` — the column is unique, so replaying the same
trigger can never create a second run. Credentials never appear in responses; only
`credential_hint` (`****abcd`).

### Other response shapes

| Action | Success | Failure |
|---|---|---|
| `publish` | `200 {"published_version": 2}` | `400 {"detail": "Validation failed.", "problems": [...]}` · `409 {"detail": "…"}` |
| `pause`/`resume`/`cancel` | `200 {"detail": "Run paused.", "status": "paused"}` | `409 {"detail": "…"}` |
| `retry` | `200 {"detail": "Retrying 2 failed job(s)."}` | `409 {"detail": "No failed jobs to retry."}` |
| `clone` | `201` + full run object | `409 {"detail": "…"}` |
| `decide` | `200` + full approval object | `409 {"detail": "…"}` |

`401` invalid/revoked key · `403` authenticated but missing scope or role permission ·
`429` rate limited · `500` returns an opaque `{"detail": "Internal server error."}` while the
real traceback is logged server-side.

### Health

```json
GET /api/v1/health/ →
{
  "db_ok": true, "redis_ok": true,
  "queue_depths": {"default": 0, "jobs": 4, "webhooks": 0},
  "queue_depth": 4,
  "workers_online": 1,
  "providers": [
    {"provider": "demo", "status": "healthy", "circuit": "closed",
     "consecutive_failures": 0, "total_ok": 1284, "total_failed": 7}
  ],
  "status": "ok"
}
```

`status` is `ok` only when both `db_ok` and `redis_ok` are true, otherwise `degraded`.
Provider `status` is derived from the circuit breaker (`closed`→healthy, `half-open`→
degraded, `open`→failing, no traffic yet→`unknown`). Queue depths report `-1` when Redis is
unreachable.

## Outbound webhooks

Configure endpoints (URL + events + auto-generated signing secret, shown once) on
*API & Webhooks*. Events: `run.completed`, `run.failed`, `account.disconnected`,
`approval.required`.

Delivery: `POST` the JSON body with headers

```
Content-Type:     application/json
User-Agent:       MultiAccountOrchestrator-Webhook/1.0
X-MAO-Event:      run.completed
X-MAO-Delivery:   184
X-MAO-Signature:  t=1751712345,v1=hex(hmac_sha256(secret, "{t}.{raw_body}"))
```

Body: `{"id": 184, "event": "run.completed", "created_at": "...", "data": {...}}`
serialized compactly — sign and verify the **exact raw bytes**, never a re-serialization.

A 2xx marks the delivery `delivered`. Anything else (including network errors and a 10s
timeout) schedules the next attempt after 30s, 2m, 10m, 1h, 4h — six attempts in all, then
`exhausted`. Every attempt, its response status and a 300-char response snippet are visible
in the delivery log.

**Verify (Python)**

```python
import hmac, hashlib, time

def verify(secret: str, body: bytes, header: str, tolerance=300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    if abs(time.time() - int(parts["t"])) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + body,
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts["v1"])
```

## Inbound workflow triggers

Workflows whose trigger type is *Event/Webhook* (the seeded **Customer Data Synchronization**
is one) expose a per-workflow trigger URL, shown on the workflow page and on
*API & Webhooks*:

```http
POST /webhooks/trigger/{workflow_id}/{trigger_token}/
Content-Type: application/json

{"account_ids": [1, 2],            // or "group_id": 3 — group_id wins if both are sent
 "variables": {"scope": "incremental"},
 "idempotency_key": "sync-9812"}   // optional, truncated to 64 chars
```

```json
201 {"run_id": 88, "status": "queued", "total_jobs": 2}
```

Rules: the token is compared constant-time and an unknown workflow id, a workflow that isn't
webhook-triggered, and a bad token all return the same `404 {"detail": "Not found."}` — no
enumeration signal. 30 requests/min per workflow → `429`. No API key or session is involved;
the token *is* the credential. Targets must be explicit — there is no implicit fan-out to
every account — and `account_ids` is capped at 500 per call. Malformed bodies, an unknown
`group_id`, non-list `account_ids` or non-object `variables` return `400`. Idempotency keys
deduplicate replays exactly as on `POST /runs/`. The trigger has no user, so a workflow
requiring approval lands in `waiting_approval`. Every accepted trigger is audited with the
source IP.
