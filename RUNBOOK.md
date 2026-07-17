# Runbook

Operational procedures. Commands assume the Docker stack (`docker compose exec web …`);
drop the prefix for bare-metal.

Settings module matters for everything below:

| Module | Where it runs | Secrets |
| --- | --- | --- |
| `config.settings.demo` | the Docker default (`docker compose up`) | accepts the public example values from `.env.example`, warns at boot |
| `config.settings.prod` | real deployments | refuses to boot on any placeholder/example secret, requires `DATABASE_URL` |
| `config.settings.dev` | local development | SQLite fallback when `DATABASE_URL` is unset |

If a container exits immediately with `ImproperlyConfigured`, check that first: `prod`
rejects `DJANGO_SECRET_KEY`/`FIELD_ENCRYPTION_KEY` values still copied from
`.env.example`. That is the intended behaviour, not a bug — generate real ones
(see DEPLOYMENT.md).

## Daily signals

- Dashboard: *Needs attention* accounts, failed runs today, queue depth, workers online.
- System Health page: DB/Redis, provider circuits, minute-level snapshots.
- Notifications: worker-offline and queue-backlog alerts go to org Owners (email per
  preferences).

## Incidents

### Workers offline / jobs stuck in "Queued"

1. `docker compose ps` → is `worker` running? Logs: `docker compose logs --tail 100 worker`.
2. Restart: `docker compose restart worker` (safe — see "Worker crash recovery").
3. Verify System Health shows workers > 0 and queue depth draining.
4. Jobs queued during the outage are picked up automatically; anything stranded is
   re-enqueued by `recover-stale-jobs` within ~5 minutes.

The worker count itself is a live broker ping (`apps/core/health.py::workers_online`).
The broker connection attempt is deliberately bounded (`max_retries=1`, short interval,
2s connect timeout) instead of using kombu's default retry policy, which keeps trying for
minutes when the broker is down. So a dead Redis makes the probe return `0` quickly rather
than hanging the System Health page and `/api/v1/health`. Read "workers: 0" alongside
`redis_ok` — if Redis is down, `0` means "cannot ask", not "no workers".

### Worker crashed mid-run (or host died)

Nothing to do — this is the designed path:

- Celery redelivers un-acked tasks (`acks_late` + `reject_on_worker_lost`).
- Running jobs heartbeat every step/15s; the `recover-stale-jobs` beat (60s) flips
  silent jobs (> `JOB_STALE_AFTER_SECONDS`, default 120s) to `RETRYING`, increments
  `attempt`, and re-enqueues. After 5 lost attempts a job is failed loudly.
- The same beat re-enqueues `QUEUED`/`RETRYING` jobs untouched for far too long (a lost
  broker delivery), and dispatches `SCHEDULED` runs whose time passed while beat was down.
- Jobs resume **from their last completed step**; provider steps are idempotent per
  step key, so replays don't duplicate side effects.

Manual nudge if you can't wait for beat:
`docker compose exec web python manage.py shell -c "from apps.runs.tasks import recover_stale_jobs; print(recover_stale_jobs())"`

It returns a counter dict (`recovered` / `failed` / `redelivered` / `dispatched_runs`) —
handy for confirming it actually found work.

### Provider circuit open ("failing" on Providers page)

1. Jobs targeting the provider requeue automatically every cooldown (60s default) and
   flow again once a probe call succeeds — usually no action.
2. Investigate the underlying failures: Runs → failed jobs → step errors; check account
   credentials (Accounts → Test connection).
3. Repeated auth failures usually mean a revoked/expired token → *Reconnect* the
   account with fresh approved credentials.

### Queue backlog warning

1. System Health → which queue is deep (`jobs` vs `webhooks`)?
2. Scale workers: `docker compose up -d --scale worker=4`.
3. Look for a stuck run (Runs → Running, sorted oldest) — a workflow with huge delays
   parks jobs politely (requeues), but a misconfigured schedule can flood; disable it on
   Schedule Calendar.

### Run misbehaving

- **Pause** (jobs stop after their current step) → inspect job detail (steps, context,
  attempts) → **Resume**.
- **Cancel** is terminal for pending/running jobs.
- **Retry** re-queues only failed jobs of a finished run, resuming at the failed step.
- Full re-execution on the same targets: **Clone run**.

### Rejected-approval questions

Approval Center → decided entries keep the reason, decider, and timestamp; the run/job
error carries `Rejected: <reason>`. Everything is also in Activity Logs
(`approval.rejected`).

## Maintenance

### Backup & restore

Backup (schedule daily + before upgrades). `app_user` / `orchestrator` are the
`POSTGRES_USER` / `POSTGRES_DB` defaults — substitute your own if you changed them:

```bash
docker compose exec -T db pg_dump -U app_user orchestrator | gzip > mao-$(date +%F).sql.gz
# plus: keep FIELD_ENCRYPTION_KEY / DJANGO_SECRET_KEY in your secret manager
```

A dump is useless without the key that encrypted the credential columns. Back them up
together; verify the pair restores before you need it.

Restore:

```bash
docker compose stop web worker beat
gunzip -c mao-2026-07-05.sql.gz | docker compose exec -T db psql -U app_user orchestrator
docker compose start web worker beat     # web re-runs migrate on boot
```

Redis needs no restore: queues drain/rebuild, `recover-stale-jobs` re-enqueues
interrupted work from Postgres state, schedule dispatch catches up on next beat.

### Rotate FIELD_ENCRYPTION_KEY

Values are versioned (`enc:v1:`), decrypted with the configured key.

Before starting, know which key you are leaving. The example key that
`config.settings.demo` and `config.settings.dev` fall back to when the environment still
holds the `.env.example` placeholder — `EXAMPLE_FIELD_ENCRYPTION_KEY` in
`config/settings/env.py` — is **public: it is in the repository**. It is for local
demo/dev only, and `config.settings.prod` refuses to start with it, so it cannot be
silently carried into a real deployment. If you are moving demo data to a real
deployment, this isn't a rotation — regenerate the key and re-enter credentials from
their source of truth rather than migrating example-encrypted values.

For a genuine key-to-key rotation. **Do all of it in one shell session**:
`apps/core/encryption.py` resolves the key on every call, so the swap happens in-process
and the decrypted values stay in local variables between steps.

1. Announce a short read-only window.
2. `python manage.py shell` — read everything with the **old** key still active:

   ```python
   from apps.connected.models import ConnectedAccount
   from apps.integrations.models import WebhookEndpoint
   pairs = [(a, a.get_credentials()) for a in ConnectedAccount.objects.all()]
   hooks = [(w, w.secret) for w in WebhookEndpoint.objects.all()]
   ```

3. In the **same shell**, point the running process at the new key and re-save:

   ```python
   from django.conf import settings
   settings.FIELD_ENCRYPTION_KEY = "<new fernet key>"   # takes effect immediately

   for account, credentials in pairs:
       account.set_credentials(credentials)
       account.save()
   for endpoint, secret in hooks:
       endpoint.secret = secret
       endpoint.save()
   ```

4. Put the new key in the environment (`.env` or your secret manager), then restart
   web/worker/beat so every process uses it. For zero-downtime multi-key rotation,
   extend `apps/core/encryption.py` with an `enc:v2:` prefix and an old-key fallback
   first.

Steps 2 and 3 hold plaintext in memory only — don't log or persist it. A decrypt failure
after the swap (`Could not decrypt value (wrong FIELD_ENCRYPTION_KEY?)`) means a row was
missed: restore the old key, re-run step 2 to read the stragglers, then swap and re-run
step 3. Re-running step 3 under the old key would simply re-encrypt with it and undo the
rotation.

### Rotate an API key / webhook secret

API keys: issue a new key on *API & Webhooks*, migrate the caller, revoke the old —
revocation is immediate. Webhook secrets: create a new endpoint (new secret), point the
receiver at it, delete the old endpoint.

### Audit retention

Audit rows are append-only by design; the app never mutates them. For archival, export
then delete **at the database layer** as a deliberate operational act:

```sql
\copy (SELECT * FROM audits_auditlog WHERE created_at < now() - interval '365 days')
      TO 'audit-archive.csv' CSV HEADER;
DELETE FROM audits_auditlog WHERE created_at < now() - interval '365 days';
```

### Demo data

`python manage.py seed_demo --flush` rebuilds the demo org ("Northstar Operations",
users `owner@`/`admin@`/`operator@`/`viewer@northstar.example.com`, password from
`DEMO_SEED_PASSWORD`). It flushes data — never point it at production.

Load-test data cleans up after itself unless `--keep` was passed; if so:
`python manage.py load_test --accounts 1 --jobs 1` re-runs cleanup, or delete the
"Load Test Org" from the admin.
