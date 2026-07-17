from django.urls import path

from apps.workflows import views

app_name = "workflows"

urlpatterns = [
    path("", views.workflow_list, name="list"),
    path("new/", views.workflow_create, name="create"),
    path("validate/", views.workflow_validate, name="validate"),
    path("<int:pk>/", views.workflow_detail, name="detail"),
    path("<int:pk>/edit/", views.workflow_edit, name="edit"),
    path("<int:pk>/publish/", views.workflow_publish, name="publish"),
    path("<int:pk>/state/<slug:action>/", views.workflow_state, name="state"),
    path("<int:pk>/versions/<int:number>/", views.version_detail, name="version"),
]
