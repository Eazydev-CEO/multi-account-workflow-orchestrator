from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("auth/", include("apps.accounts.urls", namespace="accounts")),
    path("orgs/", include("apps.orgs.urls", namespace="orgs")),
    path("accounts/", include("apps.connected.urls", namespace="connected")),
    path("workflows/", include("apps.workflows.urls", namespace="workflows")),
    path("runs/", include("apps.runs.urls", namespace="runs")),
    path("schedule/", include("apps.schedules.urls", namespace="schedules")),
    path("approvals/", include("apps.approvals.urls", namespace="approvals")),
    path("notifications/", include("apps.notifications.urls", namespace="notifications")),
    path("activity/", include("apps.audits.urls", namespace="audits")),
    path("egress/", include("apps.egress.urls", namespace="egress")),
    path("providers/", include("apps.providers.urls", namespace="providers")),
    path("settings/api/", include("apps.integrations.urls", namespace="integrations")),
    path("api/v1/", include("apps.integrations.api_urls", namespace="api")),
    path("webhooks/", include("apps.integrations.hook_urls", namespace="hooks")),
    path("", include("apps.ui.urls", namespace="ui")),
]
