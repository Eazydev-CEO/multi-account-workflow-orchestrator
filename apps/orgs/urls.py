from django.urls import path

from apps.orgs import views

app_name = "orgs"

urlpatterns = [
    path("switch/", views.switch, name="switch"),
    path("create/", views.create, name="create"),
    path("team/", views.team, name="team"),
    path("team/invite/", views.invite, name="invite"),
    path("team/invite/<int:invitation_id>/revoke/", views.revoke_invite, name="revoke_invite"),
    path("team/<int:membership_id>/role/", views.change_role, name="change_role"),
    path("team/<int:membership_id>/remove/", views.remove_member, name="remove_member"),
    path("invite/<token>/", views.accept_invite, name="accept_invite"),
    path("settings/", views.settings_view, name="settings"),
]
