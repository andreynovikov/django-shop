from django.apps import AppConfig


class OzonAppConfig(AppConfig):
    name = 'integrations.ozon'
    verbose_name = 'Ozon'

    def ready(self):
        import integrations.ozon.signals  # noqa: F401
