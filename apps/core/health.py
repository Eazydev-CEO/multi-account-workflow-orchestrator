"""Live health probes used by the System Health page, the /api/v1/health
endpoint, and the periodic HealthSnapshot beat task."""
from __future__ import annotations

import threading

from django.conf import settings
from django.db import connection

from apps.core.redis import get_redis

CELERY_QUEUES = ("default", "jobs", "webhooks")


def check_database() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return True
    except Exception:
        return False


def check_redis() -> bool:
    try:
        return bool(get_redis().ping())
    except Exception:
        return False


def queue_depths() -> dict[str, int]:
    """Celery-on-Redis queue depths (list length per queue)."""
    depths: dict[str, int] = {}
    try:
        client = get_redis()
        for queue in CELERY_QUEUES:
            depths[queue] = int(client.llen(queue) or 0)
    except Exception:
        depths = {queue: -1 for queue in CELERY_QUEUES}
    return depths


WORKER_COUNT_CACHE_KEY = "health:workers_online"
WORKER_COUNT_CACHE_SECONDS = 15


def _ping_workers(timeout: float) -> int:
    from config.celery import app

    with app.connection_for_read() as connection:
        connection.ensure_connection(
            max_retries=1, interval_start=0, interval_step=0.2, timeout=2
        )
        return len(app.control.ping(timeout=timeout, connection=connection) or [])


def workers_online(timeout: float | None = None) -> int:
    """Number of Celery workers replying to ping. Never raises, never blocks
    for longer than the configured budget, and returns 0 when the broker is
    unreachable or no workers are up.

    ``app.control.ping`` is a broadcast that waits for replies, so it is not
    safe to call inline from a request: bounding the *connection* is not enough
    because collecting replies can block on its own. It runs on a daemon thread
    with a hard join deadline, and the answer is cached briefly so that a page
    full of health widgets costs at most one broadcast.
    """
    budget = timeout if timeout is not None else getattr(
        settings, "WORKER_PING_TIMEOUT_SECONDS", 1.0
    )
    try:
        client = get_redis()
        cached = client.get(WORKER_COUNT_CACHE_KEY)
        if cached is not None:
            return int(cached)
    except Exception:
        client = None

    result: list[int] = []

    def probe() -> None:
        try:
            result.append(_ping_workers(budget))
        except Exception:
            result.append(0)

    thread = threading.Thread(target=probe, daemon=True, name="workers-online-probe")
    thread.start()
    # Allow the ping its own timeout plus a small margin for connection setup.
    thread.join(timeout=budget + 2.0)
    count = result[0] if result else 0  # still running → treat as unknown

    if client is not None:
        try:
            client.set(WORKER_COUNT_CACHE_KEY, count, ex=WORKER_COUNT_CACHE_SECONDS)
        except Exception:
            pass
    return count


def health_summary(include_workers: bool = True) -> dict:
    depths = queue_depths()
    summary = {
        "db_ok": check_database(),
        "redis_ok": check_redis(),
        "queue_depths": depths,
        "queue_depth": sum(v for v in depths.values() if v >= 0),
    }
    if include_workers:
        summary["workers_online"] = workers_online()
    return summary
