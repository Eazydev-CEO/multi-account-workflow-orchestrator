# Multi-Account Workflow Orchestrator — application image (web, worker, beat)
FROM python:3.14-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DJANGO_SETTINGS_MODULE=config.settings.demo

# Non-root user; own /app so the runtime user can write its own HOME artifacts.
RUN groupadd -r app && useradd -r -g app -d /app app \
    && mkdir -p /app && chown app:app /app

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app . .

# Static files are collected at build time and served by WhiteNoise. The demo
# settings module needs no real secrets for this step; runtime configuration
# arrives from the environment.
RUN DATABASE_URL= python manage.py collectstatic --noinput

RUN chmod +x docker/entrypoint.sh
USER app

EXPOSE 8100
ENTRYPOINT ["./docker/entrypoint.sh"]
CMD ["web"]
