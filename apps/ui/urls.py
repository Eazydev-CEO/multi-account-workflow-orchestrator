from django.urls import path

from apps.ui import views

app_name = "ui"

urlpatterns = [
    path("", views.home, name="home"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("dashboard/charts.json", views.dashboard_charts, name="dashboard_charts"),
    path("system/health/", views.system_health, name="system_health"),
]
