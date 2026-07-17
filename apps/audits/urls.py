from django.urls import path

from apps.audits import views

app_name = "audits"

urlpatterns = [
    path("", views.activity_log, name="activity"),
]
