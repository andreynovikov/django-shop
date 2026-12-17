from django.conf import settings
from django.contrib.sites.models import Site
from django.db import models
from django.db.models import Q

from . import Product, Supplier, Contractor

__all__ = [
    'Integration', 'ProductIntegration', 'HealthCheck'
]


def manager_phones(site, integration=None):
    """
    The phones that get the managers' SMS about the site's orders or the integration's products: those of the site's
    profile followed by the integration's own, each once. Unlike its order prefix, an integration's phones add to its
    site's rather than replace them.
    """
    profile = getattr(site, 'profile', None)  # SiteProfile lives in sewingworld.models, which imports shop.models
    phones = []
    for listed in (profile.manager_phones if profile else '', integration.manager_phones if integration else ''):
        for phone in listed.split(','):
            phone = phone.strip()
            if phone and phone not in phones:
                phones.append(phone)
    return phones


class Integration(models.Model):
    """
    A sales channel, such as a marketplace or a site that takes the product feed, keyed by the storefront it is
    attached to (target_site) and its code. source_site is the channel's own site: its prices go into the feed,
    and the orders that the channel places through its API, or that staff add for it, are placed on it.
    """
    name = models.CharField('название', max_length=100)
    # Names the channel in its feed's file, its tasks' arguments and the utm_source of the feed's product links
    code = models.CharField('код', max_length=20)
    source_site = models.ForeignKey(Site, verbose_name='сайт-источник', related_name='source_integrations',
                                    related_query_name='source_integration', on_delete=models.PROTECT)
    target_site = models.ForeignKey(Site, verbose_name='сайт-витрина', related_name='integrations',
                                    related_query_name='integration', on_delete=models.PROTECT)
    enabled = models.BooleanField('включена', default=False)
    # Goes before the number in the title of the channel's orders in place of their site's prefix, see Order.title
    order_prefix = models.CharField('префикс заказов', max_length=10, blank=True,
                                    help_text='Если не указан, номер заказа получает префикс сайта')
    # Added to the site's managers' phones, see manager_phones()
    manager_phones = models.CharField('телефоны менеджеров', max_length=255, blank=True,
                                      help_text='Можно несколько через запятую, получают SMS вместе с менеджерами сайта')
    # The output_ fields shape the channel's product feed: the storefront renders /xml/<code>.xml with the EJS
    # template named here, none without one, from the products that IntegrationViewSet.products() selects
    output_template = models.CharField('шаблон выгрузки', max_length=20, blank=True)
    output_all = models.BooleanField('выгражать все', default=False, help_text="Выгружать товары по дереву категорий, а не по флагу интеграции")
    output_paged = models.BooleanField('выгражать постранично', default=False)
    output_available = models.BooleanField('выгражать только в наличии', default=False)
    output_with_images = models.BooleanField('выгражать только с картинками', default=False)
    output_stock = models.BooleanField('выгражать остатки', default=False)
    output_skip_categories = models.BooleanField('не выгражать категории', default=False)
    # The channel places and tracks its orders through its own API (Yandex.Market, Ozon, WB...): staff can't add, remove or
    # change the quantities of their items, and the orders send nothing to customers
    uses_api = models.BooleanField('использует API', default=False)
    uses_boxes = models.BooleanField('использует коробки', default=False)
    # Staff add the channel's orders in the admin (OrderAdmin), placed on its source site like those of the API
    manual_orders = models.BooleanField('персонал может вносить заказы', default=False,
                                        help_text='Заказ размещается на сайте-источнике интеграции')
    # The orders send goods to the marketplace's warehouse, which sells them to buyers nobody knows: the warranty card
    # of such a product is approved for whoever registers it, see Serial.register()
    uses_fbo = models.BooleanField('используется склад площадки (FBO)', default=False,
                                   help_text='Гарантийный талон на товар из её заказа переносит товар в заказ того, кто его регистрирует')
    # The buyer of the channel's orders: those that its exchange places (integrations/orders.py), and those that staff
    # add, whose form offers it
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='пользователь заказов', related_name='+', blank=True, null=True,
                             on_delete=models.PROTECT, help_text='Покупатель заказов, которые интеграция размещает через API или вносит персонал')
    settings = models.JSONField('настройки', null=True, blank=True)
    # Order fields that the admin shows in the buyer's section of the channel's orders
    admin_user_fields = models.JSONField('поля покупателя', null=True, blank=True)
    seller = models.ForeignKey(Contractor, verbose_name='продавец 1С по-умолчанию', related_name='+', blank=True, null=True, on_delete=models.SET_NULL)
    buyer = models.ForeignKey(Contractor, verbose_name='покупатель 1С по-умолчанию', related_name='+', blank=True, null=True, on_delete=models.SET_NULL)
    wirehouse = models.ForeignKey(Supplier, verbose_name='склад отгрузки по-умолчанию', related_name='+', blank=True, null=True,
                                  on_delete=models.SET_NULL, limit_choices_to={'show_in_list': True})
    suppliers = models.ManyToManyField(Supplier, verbose_name='поставщики', related_name='integrations', related_query_name='integration', blank=True)
    products = models.ManyToManyField(Product, related_name='integrations', related_query_name='integration', through='ProductIntegration', blank=True)

    class Meta:
        verbose_name = 'интеграция'
        verbose_name_plural = 'интеграции'
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['target_site', 'code'], name='shop_integration_target_code_unique'),
            # an API's orders come only from its exchange (integrations/orders.py)
            models.CheckConstraint(condition=~Q(manual_orders=True, uses_api=True), name='shop_integration_manual_orders_without_api',
                                   violation_error_message='Заказы интеграции, использующей API, персонал не вносит.'),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def get_for_code(cls, code, target_site_id=None):
        if target_site_id is None:
            target_site_id = Site.objects.get_current().pk
        return cls.objects.get(code=code, target_site_id=target_site_id)

    def available(self, products):
        """
        The products of the queryset that have stock with this integration's suppliers, as Product.get_stocks() counts
        it: sets by their parts, less what open orders hold.
        """
        stocks = Product.get_stocks(set(products.values_list('pk', flat=True)), integration=self)
        return products.filter(pk__in=[pk for pk, stock in stocks.items() if stock > 0])


class ProductIntegration(models.Model):
    """
    A product in the channel's feed (unless it outputs all products), at its price there. notify_stock is set when
    the product's stock is reset, so that the next run tells the marketplace its new stock.
    """
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    integration = models.ForeignKey(Integration, on_delete=models.CASCADE)
    price = models.DecimalField('цена, руб', max_digits=10, decimal_places=2, default=0)
    notify_stock = models.BooleanField('требуется уведомление остатков', default=False)
    meta = models.JSONField(null=True, blank=True, editable=False)

    class Meta:
        unique_together = ('product', 'integration')


class HealthCheck(models.Model):
    """
    The health of an operation that the shop depends on, kept by shop/health.py: one of an integration, such as
    polling its orders, or one without, such as sending SMS or a Celery queue. failures counts the failed attempts
    since the last success, raised_at is set when they became a problem that the managers were told about. Both clear
    on the next success.
    """
    integration = models.ForeignKey(Integration, verbose_name='интеграция', related_name='checks', null=True, blank=True,
                                    on_delete=models.CASCADE)
    # A Celery task name, or a check of its own, such as health.TOKEN or health.BEAT
    operation = models.CharField('операция', max_length=100)
    failures = models.PositiveIntegerField('сбоев подряд', default=0)
    error = models.TextField('ошибка', blank=True)
    created_at = models.DateTimeField('создана', auto_now_add=True)
    first_failed_at = models.DateTimeField('первый сбой', null=True, blank=True)
    last_failed_at = models.DateTimeField('последний сбой', null=True, blank=True)
    last_success_at = models.DateTimeField('последний успех', null=True, blank=True)
    raised_at = models.DateTimeField('проблема с', null=True, blank=True)

    class Meta:
        verbose_name = 'проверка состояния'
        verbose_name_plural = 'состояние'
        ordering = ['integration__name', 'operation']
        constraints = [models.UniqueConstraint(fields=['integration', 'operation'], nulls_distinct=False, name='shop_healthcheck_unique')]

    def __str__(self):
        from shop.health import name
        return name(self)
