# Deployment

> **Status honesty note.** This platform has never been run in production, and no real
> provider integration exists — the bundled Demo Provider is in-process. The settings,
> compose stack and procedures below are production-*shaped* and exercised locally and in
> CI, but "verified in production" is a claim this project has not earned. Treat this
> document as a starting point to review, not a rubber stamp. Note also that the LICENSE is
> source-available: running locally and evaluating is allowed, production use needs written
> permission.

## Topology

Five processes/containers (compose ships exactly these):

| Service | Role |
|---|---|
| `web` | Gunicorn + Django on **:8100** (WhiteNoise serves static) |
| `worker` | Celery worker on queues `default,jobs,webhooks` (drives the AsyncIO engine) |
| `beat` | Celery beat — schedules, crash recovery, webhook retries, health snapshots, egress checks |
| `db` | PostgreSQL 17 (state of record) |
| `redis` | Redis 7 (broker + coordination primitives) |

## The demo stack is not a deployment target

**`docker compose up` defaults to `config.settings.demo`.** That module is
production-shaped — `DEBUG=False`, PostgreSQL, Redis, real workers — but it deliberately
**accepts the public example secrets** published in `.env.example` so that a fresh clone
runs with one command. It logs a warning at boot saying exactly that.

```bash
git clone <repository-url>
cd multi-account-workflow-orchestrator
cp .env.example .env
docker compose up -d --build
# → http://localhost:8100
docker compose exec web python manage.py createsuperuser   # optional admin
docker compose exec web python manage.py seed_demo         # demo data — never in production
```

The example `FIELD_ENCRYPTION_KEY` and `DJANGO_SECRET_KEY` are in the repository, so anyone
can read them. A demo-mode deployment therefore has **no meaningful secrecy for session
cookies or stored connected-account credentials**. It is for local demonstration only.

Four settings modules exist:

| Module | Purpose | Example secrets |
|---|---|---|
| `config.settings.dev` | local development; SQLite fallback when `DATABASE_URL` is unset | tolerated |
| `config.settings.demo` | **compose default**; production-shaped local stack | tolerated (warns) |
| `config.settings.prod` | real deployments | **refuses to boot** |
| `config.settings.test` | pytest (SQLite + fakeredis) | tolerated |

## Demo → production

Do these four things together. Steps 1–2 are what `config.settings.prod` enforces; steps
3–4 are what it assumes you did.

### 1. Generate real secrets

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"                                  # DJANGO_SECRET_KEY
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"     # FIELD_ENCRYPTION_KEY
```

**`config.settings.prod` refuses to start with the example values — by design.** It calls
`config.settings.env.is_placeholder`, which rejects empty strings, `change-me`,
`replace-me`, `replace-with-a-secure-secret`, `replace-with-a-generated-fernet-key`, and
the two published example keys. Booting prod with any of them raises
`ImproperlyConfigured` immediately rather than serving traffic with public keys. `prod`
also requires `DATABASE_URL` — SQLite cannot be promoted to production by accident. CI
asserts this refusal, so it stays true.

`FIELD_ENCRYPTION_KEY` is not rotatable in place: it decrypts every stored connected-account
credential. Generate it once, before storing any real credential, and put it in your secret
manager first.

### 2. Switch the settings module

In `.env`:

```dotenv
DJANGO_SETTINGS_MODULE=config.settings.prod
```

Compose interpolates `${DJANGO_SETTINGS_MODULE:-config.settings.demo}` from `./.env`, so
this one line moves `web`, `worker` and `beat` onto prod together. Keep the three in sync —
a worker on demo settings alongside a web on prod would use a different `SECRET_KEY` and a
different encryption key.

### 3. Set the public identity

```dotenv
ALLOWED_HOSTS=orchestrator.example.com
SITE_URL=https://orchestrator.example.com
```

`SITE_URL` must be the externally reachable **https** origin: it is used in notification
emails and webhook links, and `CSRF_TRUSTED_ORIGINS` defaults to it. Getting it wrong
produces CSRF failures on login and wrong links in email.

### 4. Terminate TLS at a proxy

`prod` turns on `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, and HSTS (30 days,
`includeSubDomains`, `preload`). Secure cookies are not sent over plain HTTP, so **without
TLS in front, prod will not log anyone in.** See the nginx sketch below.

### Then verify

```bash
docker compose up -d --build
docker compose logs web | head -n 30       # must NOT contain the demo-mode warning
docker compose ps                          # web healthy; worker + beat up
curl -sSf https://orchestrator.example.com/auth/login/ -o /dev/null && echo "liveness ok"
```

If a secret is still a placeholder, `web` exits at boot with an `ImproperlyConfigured`
naming the offending variable — that is the check working, not a bug.

Then sign in and open **System Health**, or query the deep health endpoint. Note that
`/api/v1/health/` **requires authentication** (API key or session) and returns `db_ok`,
`redis_ok`, worker counts and per-provider health:

```bash
curl -H "Authorization: Api-Key mao_<prefix>_<secret>" \
     https://orchestrator.example.com/api/v1/health/
```

For unauthenticated liveness/readiness probes use `GET /auth/login/` (200 when Django and
its DB-backed session cache are serving) — that is what the compose healthcheck uses.

## Configuration notes specific to compose

- `DATABASE_URL` and `REDIS_URL` are set in the compose `environment:` block and therefore
  **override whatever `.env` says**. To change database credentials, set `POSTGRES_USER` /
  `POSTGRES_PASSWORD` / `POSTGRES_DB` — compose builds `DATABASE_URL` from them. Change
  `POSTGRES_PASSWORD` **before first boot**; Postgres only reads it when initialising the
  `pgdata` volume.
- Host port mappings are override-only knobs: `WEB_HOST_PORT`, `POSTGRES_HOST_PORT`,
  `REDIS_HOST_PORT`. Containers always talk to each other on the standard ports. Set these
  if something already occupies a port on the host; they change nothing inside the stack.
- Migrations run automatically in the `web` entrypoint on every deploy
  (`manage.py migrate --noinput` before Gunicorn). `worker` and `beat` do not migrate.
- The entrypoint waits for `db:5432` and `redis:6379` before starting anything.
- Static files are collected at **image build** (WhiteNoise, compressed manifest storage),
  so no secrets are needed for that step and no shared static volume is required.
- Tunables read by the entrypoint: `GUNICORN_WORKERS` (3), `CELERY_CONCURRENCY` (8),
  `CELERY_QUEUES` (`default,jobs,webhooks`).

Full variable reference: ENVIRONMENT.md.

## TLS / reverse proxy

Terminate TLS at nginx/Caddy/Traefik and proxy to `web:8100`, forwarding
`X-Forwarded-Proto: https` — prod sets `SECURE_PROXY_SSL_HEADER` and trusts it.

```nginx
server {
    listen 443 ssl http2;
    server_name orchestrator.example.com;
    # ssl_certificate …;
    location / {
        proxy_pass http://127.0.0.1:8100;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $remote_addr;
    }
}
```

On `SECURE_SSL_REDIRECT`: prod defaults it to **true** when unset, but `.env.example` ships
`SECURE_SSL_REDIRECT=false` — so decide explicitly rather than inheriting the demo value.
Leave it `false` when the proxy already redirects HTTP→HTTPS (the normal setup); set it
`true` if the app faces the internet directly. If you set it `true`, the proxy **must**
send `X-Forwarded-Proto: https`, or Django will redirect to itself forever.

## Scaling

- **More throughput** → scale workers: `docker compose up -d --scale worker=4`.
  Safe by design: atomic job claims, Redis slots, idempotent steps.
- **Exactly one beat** instance. (The schedule dispatcher is lock-guarded anyway, but one
  beat is the clean setup.)
- Web replicas are stateless (sessions in DB + cache) — scale freely behind the proxy.
- Watch **System Health** (queue depth, workers online) and the queue-backlog
  notifications; add workers when `jobs` depth grows steadily.
- Measured on a developer laptop against Postgres + Redis in Docker: 10,000 jobs across
  1,000 accounts at concurrency 200 completed 10,000/10,000 in 169.5s (~59 jobs/s) with
  zero duplicate side effects. That was the **in-process Demo Provider** — it measures the
  engine, not a real provider, and is not a production capacity claim. Real throughput will
  be bounded by provider latency and rate limits.

## Bare-metal / systemd sketch

```
gunicorn config.wsgi:application --bind 0.0.0.0:8100 --workers 3
celery -A config worker -Q default,jobs,webhooks --concurrency 8
celery -A config beat
```

Set `DJANGO_SETTINGS_MODULE=config.settings.prod` and the env vars from ENVIRONMENT.md for
**all three** processes. Run `python manage.py migrate && python manage.py collectstatic
--noinput` on deploy.

## Backups

- **PostgreSQL is the state of record** — back it up (schedule daily + before upgrades):
  ```bash
  docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > backup.sql.gz
  ```
- **Redis** holds queues/coordination only; AOF persistence is enabled in compose, but a
  Redis loss costs at most in-flight queue entries — the recovery beat re-enqueues
  interrupted jobs from Postgres state.
- **`.env` — especially `FIELD_ENCRYPTION_KEY`** — belongs in your secret manager, not only
  on the host. Encrypted connected-account credentials are **unrecoverable** without that
  key: a database backup alone will not restore them. Back up the key before you store the
  first real credential, and test the restore.

Restore procedure: RUNBOOK.md → "Backup & restore".

## Upgrades

1. Back up the DB (above).
2. `git pull && docker compose build`
3. `docker compose up -d` (the web entrypoint migrates before serving).
4. Verify `docker compose ps`, the System Health page and `/api/v1/health/`; watch worker
   logs.

## Do-not list

- **Don't deploy `config.settings.demo`.** It accepts secrets that are published in this
  repository.
- Don't run SQLite in production (enforced: prod requires `DATABASE_URL`).
- Don't run `seed_demo` in production — it creates fictional users with a known password.
- Don't lose `FIELD_ENCRYPTION_KEY`, and don't change it once real credentials are stored.
- Don't run more than one `beat`.
- Don't expose the compose Postgres/Redis ports beyond localhost (compose already binds
  them to 127.0.0.1).
- Don't commit `.env` (it is git-ignored).
