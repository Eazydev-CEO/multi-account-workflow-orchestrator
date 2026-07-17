from django.urls import path

from apps.integrations import views

app_name = "integrations"

urlpatterns = [
    path("", views.api_settings, name="settings"),
    path("keys/create/", views.api_key_create, name="key_create"),
    path("keys/<int:pk>/revoke/", views.api_key_revoke, name="key_revoke"),
    path("webhooks/create/", views.webhook_create, name="webhook_create"),
    path("webhooks/<int:pk>/toggle/", views.webhook_toggle, name="webhook_toggle"),
    path("webhooks/<int:pk>/delete/", views.webhook_delete, name="webhook_delete"),
    path("webhooks/deliveries/", views.webhook_deliveries, name="deliveries"),
]
