from django.apps import AppConfig


class WildberriesAppConfig(AppConfig):
    name = 'integrations.wb'
    verbose_name = 'Wildberries'

    def ready(self):
        import integrations.wb.signals  # noqa: F401
