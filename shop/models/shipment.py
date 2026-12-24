import secrets

from django.db import models
from django.db.models import Q

from . import Contractor

__all__ = ['CdekAccount', 'CdekPayout', 'Shipment']


def webhook_token():
    """ The secret of an account's webhook address, see integrations.cdek.views.webhook() """
    return secrets.token_urlsafe(32)


class CdekAccount(models.Model):
    """
    A seller's account in CDEK's API: the keys of its contract with CDEK, which pays the cash on delivery out to the
    seller, so that an order ships through the account of its seller (Order.seller). webhook_token is the secret of
    the address that CDEK posts the statuses of its orders to.
    """
    seller = models.OneToOneField(Contractor, verbose_name='продавец', related_name='cdek_account', on_delete=models.CASCADE,
                                  limit_choices_to={'is_seller': True})
    enabled = models.BooleanField('включён', default=False)
    test = models.BooleanField('тестовая среда', default=False,
                               help_text='api.edu.cdek.ru: заказы в ней не исполняются, офисы и цены отличаются от настоящих')
    client_id = models.CharField('идентификатор (Account)', max_length=100)
    client_secret = models.CharField('секретный ключ (Secure password)', max_length=255)
    # Where the seller hands parcels over, unless the order's warehouse has a point of its own (Supplier.cdek_point)
    shipment_point = models.CharField('ПВЗ отгрузки', max_length=50, blank=True, help_text='код пункта СДЭК, куда сдают посылки, например MSK660')
    webhook_token = models.CharField(max_length=64, unique=True, default=webhook_token, editable=False)

    class Meta:
        verbose_name = 'аккаунт СДЭК'
        verbose_name_plural = 'аккаунты СДЭК'

    def __str__(self):
        return f'СДЭК {self.seller}'


class Shipment(models.Model):
    """
    The CDEK side of an order: its CDEK order, which integrations/cdek tracks, moving the order on by its statuses.
    An order has at most one shipment that isn't cancelled; a cancelled one can be followed by another. An attached
    shipment is a CDEK order that staff created in CDEK's own account and whose number they typed into the order's
    tracking code.

    A draft has no CDEK order yet. It is the buyer's choice at checkout (sewingworld/api/checkout.py) or a manager's on
    the order's page (shop/admin/order_cdek.py): the destination, a pickup point by its code or the door of the order's
    address in the city, and, once a manager or the buyer has chosen it, the tariff. It is registered with CDEK
    when a manager asks, or once the order is collected and, unless it is paid on delivery, paid
    (integrations/cdek/registration.py): pending while CDEK checks it, then registered, or failed with CDEK's errors,
    which a manager mends as a draft. A number that staff type into the order attaches the CDEK order to the draft
    instead. A registered shipment that a manager cancels is cancelling until CDEK has deleted its order.

    The places it is packed in are the order's boxes (Box, integrations/cdek/packages.py). quoted_cost is what CDEK
    charges the seller, with VAT and insurance; price_prepaid and price_cod are what the buyer pays for the delivery
    by the shops' rule (integrations/cdek/pricing.py), of which the order's delivery_price is one unless the manager
    gave another.
    """
    ORIGIN_BUYER = 'buyer'
    ORIGIN_MANAGER = 'manager'
    ORIGIN_ATTACHED = 'attached'
    ORIGIN_CHOICES = (
        (ORIGIN_BUYER, 'выбран покупателем'),
        (ORIGIN_MANAGER, 'оформлен менеджером'),
        (ORIGIN_ATTACHED, 'введён вручную'),
    )
    STATE_DRAFT = 'draft'
    STATE_PENDING = 'pending'
    STATE_REGISTERED = 'registered'
    STATE_CANCELLING = 'cancelling'
    STATE_FAILED = 'failed'
    STATE_CANCELLED = 'cancelled'
    STATE_CHOICES = (
        (STATE_DRAFT, 'не зарегистрирован'),
        (STATE_PENDING, 'регистрируется'),
        (STATE_REGISTERED, 'зарегистрирован'),
        (STATE_CANCELLING, 'отменяется'),
        (STATE_FAILED, 'ошибка'),
        (STATE_CANCELLED, 'отменён'),
    )
    MODE_OFFICE = 'office'
    MODE_POSTAMAT = 'postamat'
    MODE_DOOR = 'door'
    MODE_CHOICES = (
        (MODE_OFFICE, 'пункт выдачи'),
        (MODE_POSTAMAT, 'постамат'),
        (MODE_DOOR, 'до двери'),
    )

    order = models.ForeignKey('shop.Order', verbose_name='заказ', related_name='shipments', on_delete=models.CASCADE)
    account = models.ForeignKey(CdekAccount, verbose_name='аккаунт', related_name='shipments', on_delete=models.PROTECT)
    origin = models.CharField('источник', max_length=20, choices=ORIGIN_CHOICES)
    state = models.CharField('состояние', max_length=20, choices=STATE_CHOICES, default=STATE_REGISTERED)
    uuid = models.UUIDField('идентификатор в СДЭК', null=True, blank=True)
    cdek_number = models.CharField('номер СДЭК', max_length=30, blank=True, db_index=True)
    # CDEK's code of the order's latest status, such as ACCEPTED_AT_PICK_UP_POINT, and when it was set, or, before CDEK
    # has told any, when it took the order; the order has been changed by it, see integrations.cdek.tracking
    status = models.CharField('статус в СДЭК', max_length=50, blank=True)
    status_at = models.DateTimeField('время статуса', null=True, blank=True)
    # Where it goes: a point by its code, with its address as CDEK gave it when chosen, or the door of the order's
    # address; the city is CDEK's, by its code
    mode = models.CharField('куда', max_length=10, choices=MODE_CHOICES, blank=True)
    point_code = models.CharField('пункт выдачи', max_length=50, blank=True)
    point_address = models.CharField('адрес пункта', max_length=255, blank=True)
    city_code = models.PositiveIntegerField('код города СДЭК', null=True, blank=True)
    city = models.CharField('город', max_length=255, blank=True)
    tariff_code = models.PositiveIntegerField('код тарифа', null=True, blank=True)
    tariff_name = models.CharField('тариф', max_length=255, blank=True)
    quoted_cost = models.DecimalField('стоимость СДЭК', max_digits=10, decimal_places=2, null=True, blank=True)
    price_prepaid = models.DecimalField('доставка при предоплате', max_digits=8, decimal_places=2, null=True, blank=True)
    price_cod = models.DecimalField('доставка при наложенном платеже', max_digits=8, decimal_places=2, null=True, blank=True)
    period_min = models.PositiveSmallIntegerField('срок от, дней', null=True, blank=True)
    period_max = models.PositiveSmallIntegerField('срок до, дней', null=True, blank=True)
    # CDEK's reasons for refusing the order, of a failed shipment, or for not deleting it
    errors = models.TextField('ошибки', blank=True)
    created = models.DateTimeField('создан', auto_now_add=True)
    updated = models.DateTimeField('изменён', auto_now=True)

    class Meta:
        verbose_name = 'отправление СДЭК'
        verbose_name_plural = 'отправления СДЭК'
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(fields=['order'], condition=~Q(state='cancelled'), name='shop_shipment_one_per_order'),
            # A CDEK order ships one of our orders
            models.UniqueConstraint(fields=['uuid'], condition=~Q(state='cancelled'), name='shop_shipment_uuid_unique'),
        ]

    def __str__(self):
        return self.cdek_number or str(self.uuid or self.pk)

    # The states that a manager may still change: CDEK has no order of them
    EDITABLE = (STATE_DRAFT, STATE_FAILED)
    # What a quote gives, which another destination makes void
    UNQUOTED = {'tariff_code': None, 'tariff_name': '', 'quoted_cost': None, 'price_prepaid': None, 'price_cod': None,
                'period_min': None, 'period_max': None}

    def forget_order(self):
        """ Drops what is kept of a CDEK order that CDEK refused or doesn't know, before another one """
        self.uuid = self.status_at = None
        self.cdek_number = self.status = self.errors = ''

    def goes_to(self, destination):
        """ Whether the shipment's destination is the one given, by its fields """
        return all(getattr(self, field) == value for field, value in destination.items())

    def set_destination(self, destination):
        """ Takes the destination, its fields by name; the quote of another one is void """
        if not self.goes_to(destination):
            for field, value in {**destination, **self.UNQUOTED}.items():
                setattr(self, field, value)

    def set_quote(self, quote):
        """ Takes the fields of integrations.cdek.quotes.Quote, or UNQUOTED """
        for field, value in quote.items():
            setattr(self, field, value)


class CdekPayout(models.Model):
    """
    The cash on delivery that CDEK collected for one of its orders and paid out to the seller: a line of a registry of
    the seller's account, which integrations/cdek/payouts.py reads. It pays the order that has the CDEK number, once:
    applied is when the order took it. A payout whose number no order has waits for staff to correct the number.
    """
    account = models.ForeignKey(CdekAccount, verbose_name='аккаунт', related_name='payouts', on_delete=models.PROTECT)
    order = models.ForeignKey('shop.Order', verbose_name='заказ', related_name='cdek_payouts', null=True, blank=True, on_delete=models.SET_NULL)
    cdek_number = models.CharField('номер СДЭК', max_length=30, db_index=True)
    registry_number = models.BigIntegerField('реестр')
    payment_date = models.DateField('дата выплаты', db_index=True)
    payment_order_number = models.CharField('платёжное поручение', max_length=50, blank=True)
    # What the customer paid, and what CDEK pays the seller of it, after its fees
    payment_sum = models.DecimalField('получено с покупателя', max_digits=10, decimal_places=2)
    transfer_sum = models.DecimalField('к выплате', max_digits=10, decimal_places=2)
    applied = models.DateTimeField('учтена в заказе', null=True, blank=True)
    created = models.DateTimeField('загружена', auto_now_add=True)

    class Meta:
        verbose_name = 'выплата СДЭК'
        verbose_name_plural = 'выплаты СДЭК'
        ordering = ['-payment_date', '-id']
        constraints = [
            models.UniqueConstraint(fields=['account', 'registry_number', 'cdek_number'], name='shop_cdekpayout_once'),
        ]

    def __str__(self):
        return f'{self.cdek_number}, реестр {self.registry_number}'
