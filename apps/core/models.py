from django.db import models


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class HealthSnapshot(models.Model):
    """Periodic snapshot of platform health, recorded by a beat task and shown
    on the System Health page / dashboard widgets."""

    taken_at = models.DateTimeField(auto_now_add=True, db_index=True)
    db_ok = models.BooleanField(default=True)
    redis_ok = models.BooleanField(default=True)
    workers_online = models.IntegerField(default=0)
    queue_depth = models.IntegerField(default=0)
    queue_depths = models.JSONField(default=dict, blank=True)
    running_jobs = models.IntegerField(default=0)
    extra = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-taken_at"]

    def __str__(self) -> str:
        return f"Health @ {self.taken_at:%Y-%m-%d %H:%M:%S}"
