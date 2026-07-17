"""Celery application.

Celery coordinates background processing and scheduling; the high-concurrency
provider I/O itself runs inside an AsyncIO execution layer driven from Celery
tasks (see apps/runs/engine.py).
"""
import os

from celery import Celery
from celery.signals import worker_shutting_down

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("orchestrator")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@worker_shutting_down.connect
def _graceful_shutdown(**kwargs):
    """On warm shutdown Celery stops consuming and lets in-flight tasks finish.

    Combined with ``task_acks_late`` and the stale-job recovery beat task, jobs
    interrupted by a cold shutdown are re-queued safely (see RUNBOOK.md).
    """
    # Nothing extra to do: acks_late + recovery beat handle the hard cases.
    # The hook exists so operational logging shows shutdowns explicitly.
    import logging

    logging.getLogger("orchestrator.worker").info("Worker shutting down gracefully.")
