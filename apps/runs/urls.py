from django.urls import path

from apps.runs import views

app_name = "runs"

urlpatterns = [
    path("", views.run_list, name="list"),
    path("start/", views.run_start, name="start"),
    path("target-options/", views.target_options, name="target_options"),
    path("<int:pk>/", views.run_detail, name="detail"),
    path("<int:pk>/jobs/<int:job_id>/", views.job_detail, name="job_detail"),
    path("<int:pk>/pause/", views.run_pause, name="pause"),
    path("<int:pk>/resume/", views.run_resume, name="resume"),
    path("<int:pk>/cancel/", views.run_cancel, name="cancel"),
    path("<int:pk>/retry/", views.run_retry, name="retry"),
    path("<int:pk>/clone/", views.run_clone, name="clone"),
]
