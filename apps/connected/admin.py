from django.contrib import admin

from apps.connected.models import AccountGroup, ConnectedAccount


@admin.register(ConnectedAccount)
class ConnectedAccountAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "provider", "external_id", "status", "health")
    list_filter = ("provider", "status", "health")
    search_fields = ("name", "external_id")
    # Credentials are encrypted; never render them in admin either.
    exclude = ("credentials",)


@admin.register(AccountGroup)
class AccountGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "is_dynamic")
    search_fields = ("name",)
