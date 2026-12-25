from django.apps import AppConfig


class WebConfig(AppConfig):
    name = "apps.web"

    def ready(self):
        from . import checks  # noqa: F401  # Registra a verificação.
