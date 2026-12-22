import secrets

from django.db import models
from django.db.models import Q

from . import Contractor

__all__ = ['CdekAccount', 'Shipment']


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

    A draft is the buyer's choice at checkout (sewingworld/api/checkout.py), before there is a CDEK order: the
    destination, a pickup point or parcel locker by its code, or the door of the order's address in the city. Until
    drafts are registered through the API, staff create the CDEK order in CDEK's own account, and the number they type
    attaches it to the draft.
    """
    ORIGIN_BUYER = 'buyer'
    ORIGIN_ATTACHED = 'attached'
    ORIGIN_CHOICES = (
        (ORIGIN_BUYER, 'выбран покупателем'),
        (ORIGIN_ATTACHED, 'введён вручную'),
    )
    STATE_DRAFT = 'draft'
    STATE_REGISTERED = 'registered'
    STATE_FAILED = 'failed'
    STATE_CANCELLED = 'cancelled'
    STATE_CHOICES = (
        (STATE_DRAFT, 'не зарегистрирован'),
        (STATE_REGISTERED, 'зарегистрирован'),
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
    # CDEK's code of the order's latest status, such as ACCEPTED_AT_PICK_UP_POINT, and when it was set; the order has
    # been changed by it, see integrations.cdek.tracking
    status = models.CharField('статус в СДЭК', max_length=50, blank=True)
    status_at = models.DateTimeField('время статуса', null=True, blank=True)
    # Where it goes: a point by its code, with its address as CDEK gave it when chosen, or the door of the order's
    # address; the city is CDEK's, by its code
    mode = models.CharField('куда', max_length=10, choices=MODE_CHOICES, blank=True)
    point_code = models.CharField('пункт выдачи', max_length=50, blank=True)
    point_address = models.CharField('адрес пункта', max_length=255, blank=True)
    city_code = models.PositiveIntegerField('код города СДЭК', null=True, blank=True)
    city = models.CharField('город', max_length=255, blank=True)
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
