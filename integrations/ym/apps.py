from django.apps import AppConfig


class YandexMarketAppConfig(AppConfig):
    name = 'integrations.ym'
    verbose_name = 'Яндекс Маркет'

    def ready(self):
        import integrations.ym.signals  # noqa: F401
