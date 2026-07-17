from django.contrib import admin

from apps.schedules.models import Schedule


@admin.register(Schedule)
class ScheduleAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "template", "kind", "enabled", "next_run_at", "last_run_at")
    list_filter = ("kind", "enabled")
    search_fields = ("name",)
