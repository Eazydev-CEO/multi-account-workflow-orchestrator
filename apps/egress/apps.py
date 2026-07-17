from django.apps import AppConfig


class EgressConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.egress"
    verbose_name = "Egress Profiles"
