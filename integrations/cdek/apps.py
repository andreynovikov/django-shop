from django.apps import AppConfig


class CdekAppConfig(AppConfig):
    name = 'integrations.cdek'
    verbose_name = 'СДЭК'

    def ready(self):
        import integrations.cdek.signals  # noqa: F401
