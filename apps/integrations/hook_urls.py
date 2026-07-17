from django.urls import path

from apps.integrations import hook_views

app_name = "hooks"

urlpatterns = [
    path("trigger/<int:template_id>/<str:token>/", hook_views.trigger_workflow, name="trigger"),
]
