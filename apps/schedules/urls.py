from django.urls import path

from apps.schedules import views

app_name = "schedules"

urlpatterns = [
    path("", views.calendar, name="calendar"),
    path("new/", views.schedule_create, name="create"),
    path("<int:pk>/edit/", views.schedule_edit, name="edit"),
    path("<int:pk>/preview/", views.schedule_preview, name="preview"),
    path("<int:pk>/toggle/", views.schedule_toggle, name="toggle"),
    path("<int:pk>/delete/", views.schedule_delete, name="delete"),
]
