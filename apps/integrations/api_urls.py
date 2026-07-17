from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.integrations import api_views

app_name = "api"

router = DefaultRouter()
router.register("accounts", api_views.ConnectedAccountViewSet, basename="accounts")
router.register("groups", api_views.AccountGroupViewSet, basename="groups")
router.register("workflows", api_views.WorkflowViewSet, basename="workflows")
router.register("runs", api_views.WorkflowRunViewSet, basename="runs")
router.register("approvals", api_views.ApprovalViewSet, basename="approvals")

urlpatterns = [
    path("health/", api_views.HealthView.as_view(), name="health"),
    path("", include(router.urls)),
]
