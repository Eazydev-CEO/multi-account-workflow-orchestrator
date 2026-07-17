#!/bin/sh
# Entrypoint for web / worker / beat containers.
set -e

wait_for() {
  host="$1"; port="$2"; name="$3"
  echo "Waiting for $name at $host:$port…"
  for i in $(seq 1 60); do
    if python - "$host" "$port" <<'PY'
import socket, sys
sock = socket.socket()
sock.settimeout(1.5)
try:
    sock.connect((sys.argv[1], int(sys.argv[2])))
except OSError:
    raise SystemExit(1)
raise SystemExit(0)
PY
    then echo "$name is up."; return 0; fi
    sleep 1
  done
  echo "$name did not come up in time" >&2
  exit 1
}

DB_HOST="${DB_WAIT_HOST:-db}"; DB_PORT="${DB_WAIT_PORT:-5432}"
REDIS_HOST="${REDIS_WAIT_HOST:-redis}"; REDIS_PORT="${REDIS_WAIT_PORT:-6379}"

wait_for "$DB_HOST" "$DB_PORT" "PostgreSQL"
wait_for "$REDIS_HOST" "$REDIS_PORT" "Redis"

case "$1" in
  web)
    python manage.py migrate --noinput
    exec gunicorn config.wsgi:application \
      --bind 0.0.0.0:8100 \
      --workers "${GUNICORN_WORKERS:-3}" \
      --timeout 60 \
      --access-logfile - --error-logfile -
    ;;
  worker)
    exec celery -A config worker \
      -Q "${CELERY_QUEUES:-default,jobs,webhooks}" \
      --concurrency "${CELERY_CONCURRENCY:-8}" \
      --loglevel INFO
    ;;
  beat)
    exec celery -A config beat --loglevel INFO
    ;;
  *)
    exec "$@"
    ;;
esac
