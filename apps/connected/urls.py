from django.urls import path

from apps.connected import views

app_name = "connected"

urlpatterns = [
    path("", views.account_list, name="list"),
    path("new/", views.account_create, name="create"),
    path("<int:pk>/", views.account_detail, name="detail"),
    path("<int:pk>/edit/", views.account_edit, name="edit"),
    path("<int:pk>/check/", views.account_check, name="check"),
    path("<int:pk>/reconnect/", views.account_reconnect, name="reconnect"),
    path("<int:pk>/disconnect/", views.account_disconnect, name="disconnect"),
    path("<int:pk>/status/", views.account_set_status, name="set_status"),
    path("groups/", views.group_list, name="groups"),
    path("groups/new/", views.group_create, name="group_create"),
    path("groups/<int:pk>/edit/", views.group_edit, name="group_edit"),
    path("groups/<int:pk>/delete/", views.group_delete, name="group_delete"),
]
