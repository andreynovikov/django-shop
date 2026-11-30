from django.apps import AppConfig


class SberAppConfig(AppConfig):
    name = 'integrations.sber'
    verbose_name = 'СберМаркет'

    def ready(self):
        import integrations.sber.signals  # noqa: F401
