from django.urls import path

from apps.egress import views

app_name = "egress"

urlpatterns = [
    path("", views.profile_list, name="list"),
    path("new/", views.profile_create, name="create"),
    path("<int:pk>/edit/", views.profile_edit, name="edit"),
    path("<int:pk>/check/", views.profile_check, name="check"),
    path("<int:pk>/delete/", views.profile_delete, name="delete"),
]
