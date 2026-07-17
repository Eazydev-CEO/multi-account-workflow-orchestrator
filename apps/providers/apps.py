from django.apps import AppConfig


class ProvidersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.providers"
    verbose_name = "Provider Integrations"

    def ready(self):
        # Import registers built-in adapters with the registry.
        from apps.providers import demo  # noqa: F401
