from django.contrib import admin

from apps.egress.models import EgressProfile


@admin.register(EgressProfile)
class EgressProfileAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "route_type", "region", "health_status", "is_active")
    list_filter = ("route_type", "health_status")
