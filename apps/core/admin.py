from django.contrib import admin

from apps.core.models import HealthSnapshot


@admin.register(HealthSnapshot)
class HealthSnapshotAdmin(admin.ModelAdmin):
    list_display = ("taken_at", "db_ok", "redis_ok", "workers_online", "queue_depth", "running_jobs")
    readonly_fields = [f.name for f in HealthSnapshot._meta.fields]
