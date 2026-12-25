import logging

from decimal import Decimal, ROUND_UP, ROUND_DOWN, ROUND_HALF_EVEN

from django.contrib.postgres.indexes import GinIndex, OpClass
from django.contrib.sites.models import Site
from django.db import models
from django.db.models import Index, Prefetch
from django.db.models.functions import Cast, Upper
from django.utils import timezone
from django.utils.formats import date_format

from constance import config
from model_utils import FieldTracker
from colorfield.fields import ColorField

from . import PriceWatch, Product, ProductSet, Store, ShopUser, Integration, Contractor, PosTerminal, Supplier

KOPECK = Decimal('0.01')

__all__ = [
    'Manager', 'Courier', 'Order', 'OrderItem', 'Box'
]

logger = logging.getLogger(__name__)


def has_storefront(site):
    """ Whether a storefront serves the site: storefronts send its frontend key with their API requests """
    profile = getattr(site, 'profile', None)  # RelatedObjectDoesNotExist is an AttributeError
    return bool(profile and profile.frontend_key)


class Manager(models.Model):
    name = models.CharField('имя', max_length=100)
    color = ColorField(default='#000000')

    class Meta:
        verbose_name = 'менеджер'
        verbose_name_plural = 'менеджеры'

    def __str__(self):
        return self.name


class Courier(models.Model):
    name = models.CharField('имя', max_length=100)
    color = ColorField(default='#000000')
    pos_terminal = models.ForeignKey(PosTerminal, verbose_name='pos-терминал', on_delete=models.SET_NULL, null=True)

    class Meta:
        verbose_name = 'курьер'
        verbose_name_plural = 'курьеры'

    def __str__(self):
        return self.name


# may be switch to https://github.com/5monkeys/django-enumfield/
class Order(models.Model):
    PAYMENT_CASH = 1
    PAYMENT_CARD = 2
    PAYMENT_TRANSFER = 3
    PAYMENT_COD = 4
    PAYMENT_POS = 5
    PAYMENT_CREDIT = 6
    PAYMENT_UNKNOWN = 99
    PAYMENT_CHOICES = (
        (PAYMENT_UNKNOWN, 'уточняется'),
        (PAYMENT_CASH, 'наличные'),
        (PAYMENT_CARD, 'банковская карта'),
        (PAYMENT_TRANSFER, 'банковский перевод'),
        (PAYMENT_COD, 'наложенный платёж'),
        (PAYMENT_POS, 'платёжный терминал'),
        (PAYMENT_CREDIT, 'кредит'),
    )
    DELIVERY_COURIER = 1
    DELIVERY_CONSULTANT = 2
    DELIVERY_SELF = 3
    DELIVERY_TRANSPORT = 4
    DELIVERY_PICKPOINT = 5
    DELIVERY_YANDEX = 6
    DELIVERY_TRANSIT = 7
    DELIVERY_POST = 8
    DELIVERY_OZON = 9
    DELIVERY_INTEGRAL = 10
    DELIVERY_BOXBERRY = 11
    DELIVERY_CDEK = 12
    DELIVERY_EXPRESS = 98
    DELIVERY_UNKNOWN = 99
    DELIVERY_CHOICES = (
        (DELIVERY_UNKNOWN, 'уточняется'),
        (DELIVERY_COURIER, 'курьер'),
        (DELIVERY_CONSULTANT, 'консультант'),
        (DELIVERY_SELF, 'получу сам в магазине'),
        (DELIVERY_TRANSPORT, 'транспортная компания'),
        (DELIVERY_CDEK, 'СДЭК'),
        (DELIVERY_POST, 'почта России'),
        (DELIVERY_OZON, 'OZON'),
        (DELIVERY_PICKPOINT, 'PickPoint'),
        (DELIVERY_INTEGRAL, 'Интеграл'),
        (DELIVERY_BOXBERRY, 'Boxberry'),
        (DELIVERY_YANDEX, 'Яндекс.Доставка'),
        (DELIVERY_TRANSIT, 'транзит'),
        (DELIVERY_EXPRESS, 'экспресс'),
    )
    # Services that are no more: the orders that went by them keep them, and staff choose them for no other order
    DELIVERY_GONE = (DELIVERY_PICKPOINT, DELIVERY_YANDEX)
    STATUS_NEW = 0x0
    STATUS_ACCEPTED = 0x00000001
    STATUS_WAITING = 0x00000002
    STATUS_RESERVED = 0x00000003
    STATUS_COLLECTING = 0x00000004
    STATUS_CANCELED = 0x00000008
    STATUS_FROZEN = 0x00000010
    STATUS_OTHERSHOP = 0x00000020
    STATUS_COLLECTED = 0x00000040
    STATUS_SERVICE = 0x00000080
    STATUS_DELIVERED_SHOP = 0x00000100
    STATUS_DELIVERED_STORE = 0x00000200
    STATUS_SENT = 0x00000400
    STATUS_DELIVERED = 0x00000800
    STATUS_CONSULTATION = 0x00001000
    STATUS_PROBLEM = 0x00002000
    STATUS_DONE = 0x00004000
    STATUS_RETURNING = 0x02000000
    STATUS_UNCLAIMED = 0x04000000
    STATUS_FINISHED = 0x0F000000
    STATUS_CHOICES = (
        (STATUS_NEW, 'новый заказ'),
        (STATUS_ACCEPTED, 'принят в работу'),
        (STATUS_WAITING, 'ожидает подтверждения'),
        (STATUS_RESERVED, 'в резерве'),
        (STATUS_COLLECTING, 'комплектуется'),
        (STATUS_CANCELED, 'отменен'),
        (STATUS_FROZEN, 'заморожен'),
        (STATUS_OTHERSHOP, 'передан в другой магазин'),
        (STATUS_COLLECTED, 'собран'),
        (STATUS_SERVICE, 'сервис'),
        (STATUS_SENT, 'доставляется'),
        (STATUS_DELIVERED, 'доставлен'),
        (STATUS_DELIVERED_SHOP, 'доставлен в магазин'),
        (STATUS_DELIVERED_STORE, 'передан в службу доставки'),
        (STATUS_CONSULTATION, 'консультация'),
        (STATUS_PROBLEM, 'проблема'),
        (STATUS_RETURNING, 'возвращается'),
        (STATUS_UNCLAIMED, 'не востребован'),
        (STATUS_DONE, 'завершён'),
        (STATUS_FINISHED, 'выполнен'),
    )
    STATUS_COLORS = {
        STATUS_NEW: 'red',
        STATUS_ACCEPTED: 'orange',
        STATUS_WAITING: 'gray',
        STATUS_RESERVED: 'magenta',
        STATUS_COLLECTING: 'green',
        STATUS_CANCELED: '#d63384',  # pink that reads on white
        STATUS_FROZEN: 'lightblue',
        STATUS_OTHERSHOP: 'gray',
        STATUS_COLLECTED: 'orange',
        STATUS_SERVICE: 'blue',
        STATUS_SENT: 'gray',
        STATUS_DELIVERED: 'darkgreen',
        STATUS_DELIVERED_SHOP: 'gray',
        STATUS_DELIVERED_STORE: 'gray',
        STATUS_CONSULTATION: 'darkgreen',
        STATUS_PROBLEM: 'black',
        STATUS_RETURNING: 'blue',
        STATUS_UNCLAIMED: 'black',
        STATUS_DONE: 'gray',
        STATUS_FINISHED: 'gray',
    }
    # Orders in progress that hold stock of the suppliers that count in it, see Product.get_stocks(). A reserved order
    # holds stock of its reserve_supplier alone, see reserved_quantities().
    HOLDING_STATUSES = (STATUS_NEW, STATUS_ACCEPTED, STATUS_COLLECTING, STATUS_COLLECTED, STATUS_DELIVERED_SHOP, STATUS_SENT)
    # order
    comment = models.TextField('комментарий', blank=True)
    shop_name = models.CharField('магазин', max_length=20, blank=True)
    site = models.ForeignKey(Site, verbose_name='сайт', on_delete=models.PROTECT)
    # '<storefront site id>:<basket id>' of the checkout that placed the order: a checkout repeated with the basket id
    # as Idempotency-Key gets this order back instead of a second one, see OrderViewSet.create()
    basket_checkout_key = models.CharField(max_length=40, unique=True, null=True, blank=True, editable=False)
    integration = models.ForeignKey(Integration, verbose_name='интеграция', blank=True, null=True, on_delete=models.PROTECT)
    # The integration's own number of the order: Ozon's posting number, WB's and Yandex Market's order id
    integration_number = models.CharField('номер в интеграции', max_length=50, blank=True, db_index=True)
    payment = models.SmallIntegerField('оплата', choices=PAYMENT_CHOICES, default=PAYMENT_UNKNOWN)
    paid = models.BooleanField('оплачен', default=False)
    manager = models.ForeignKey(Manager, verbose_name='менеджер', blank=True, null=True, on_delete=models.SET_NULL)
    manager_comment = models.TextField('комментарий менеджера', blank=True)
    alert = models.CharField('тревога', max_length=255, blank=True, db_index=True)
    meta = models.JSONField(null=True, blank=True, editable=False)
    # delivery
    delivery = models.SmallIntegerField('доставка', choices=DELIVERY_CHOICES, default=DELIVERY_UNKNOWN, db_index=True)
    delivery_price = models.DecimalField('стоимость доставки', max_digits=8, decimal_places=2, default=0)
    delivery_info = models.TextField('ТК, ТТН, курьер', blank=True)
    delivery_tracking_number = models.CharField('трек-код', max_length=30, blank=True, db_index=True)
    delivery_dispatch_date = models.DateField('дата отправки', blank=True, null=True)
    delivery_handing_date = models.DateField('дата получения', blank=True, null=True)
    delivery_time_from = models.TimeField('от', blank=True, null=True)
    delivery_time_till = models.TimeField('до', blank=True, null=True)
    delivery_size_length = models.PositiveSmallIntegerField('длина', default=0)
    delivery_size_width = models.PositiveSmallIntegerField('ширина', default=0)
    delivery_size_height = models.PositiveSmallIntegerField('высота', default=0)
    buyer = models.ForeignKey(Contractor, verbose_name='покупатель 1С', related_name='покупатель', blank=True, null=True, on_delete=models.SET_NULL)
    seller = models.ForeignKey(Contractor, verbose_name='продавец 1С', related_name='продавец', blank=True, null=True, on_delete=models.SET_NULL)
    wirehouse = models.ForeignKey(Supplier, verbose_name='склад отгрузки', related_name='orders', blank=True, null=True, on_delete=models.SET_NULL, limit_choices_to={'show_in_list': True})
    wiring_date = models.DateField('дата проводки', blank=True, null=True)
    courier = models.ForeignKey(Courier, verbose_name='курьер', blank=True, null=True, on_delete=models.SET_NULL)
    store = models.ForeignKey(Store, verbose_name='магазин самовывоза', blank=True, null=True, on_delete=models.PROTECT)
    # The supplier whose stock a reserved order holds: the store's at the time of the reservation, see
    # OrderViewSet.reserve(), unless staff choose another in the admin
    reserve_supplier = models.ForeignKey(Supplier, verbose_name='склад резерва', related_name='reserved_orders', blank=True, null=True,
                                         on_delete=models.PROTECT)
    # user
    user = models.ForeignKey(ShopUser, verbose_name='покупатель', related_name='orders', on_delete=models.PROTECT)
    name = models.CharField('имя', max_length=100, blank=True)
    postcode = models.CharField('индекс', max_length=10, blank=True)
    city = models.CharField('город', max_length=255, blank=True)
    address = models.CharField('адрес', max_length=255, blank=True)
    phone = models.CharField('телефон', max_length=30, blank=True)
    phone_aux = models.CharField('доп.телефон', max_length=30, blank=True)
    # Who takes the parcel from CDEK when it isn't the buyer (integrations/cdek/registration.py). The database's default
    # lets the code before the migration, which doesn't know the columns, place orders while a deploy runs.
    recipient_name = models.CharField('имя получателя', max_length=100, blank=True, default='', db_default='')
    recipient_phone = models.CharField('телефон получателя', max_length=30, blank=True, default='', db_default='',
                                       help_text='если заказ получает не покупатель: СДЭК оформит отправление на эти имя и телефон')
    email = models.EmailField('эл.почта', blank=True)
    is_firm = models.BooleanField('юр.лицо', default=False)
    firm_name = models.CharField('название организации', max_length=255, blank=True)
    firm_address = models.CharField('Юр.адрес', max_length=255, blank=True)
    firm_details = models.TextField('реквизиты', blank=True)
    # state
    created = models.DateTimeField('создан', auto_now_add=True)
    # When the buyer completed the storefront's checkout steps after placing the order from the cart, which sends
    # the notices of the new order, see shop/checkout.py
    checkout_completed = models.DateTimeField('оформление завершено', null=True, blank=True, editable=False)
    status = models.PositiveIntegerField('статус', choices=STATUS_CHOICES, default=STATUS_NEW, db_index=True)
    # Id of the order's sale document on the courier's ModulPOS terminal, see create_modulpos_order()
    hidden_tracking_number = models.CharField(max_length=50, blank=True, db_index=True)
    # The admin's lock, see shop/order_lock.py: the staff member who has the order open, the page (browser tab) that
    # holds the lock, and the end of the lease that the page renews while it is open. A lease that has ended no longer
    # locks the order, but its page may still save while nobody else has taken the lock or written the order.
    owner = models.ForeignKey(ShopUser, verbose_name='владелец', blank=True, null=True, related_name='owned_orders', on_delete=models.SET_NULL)
    lock_token = models.UUIDField(null=True, blank=True, editable=False)
    locked_until = models.DateTimeField(null=True, blank=True, editable=False)

    # status and the supplier of a reservation for the signals, what decides whether a collected order can be paid online
    # (shop/signals.py), and what attaches it to a CDEK order or lets it be registered with CDEK
    # (integrations/cdek/signals.py)
    tracker = FieldTracker(fields=['status', 'reserve_supplier_id', 'payment', 'paid', 'seller_id', 'delivery_price', 'delivery', 'delivery_tracking_number',
                                   'name', 'phone', 'recipient_name', 'recipient_phone', 'address'])

    @property
    def in_checkout(self):
        """
        Whether its buyer can still go through the storefront's checkout steps: a new order placed from the cart whose
        checkout isn't completed
        """
        return self.status == self.STATUS_NEW and bool(self.basket_checkout_key) and self.checkout_completed is None

    @property
    def lock_holder(self):
        """ The staff member whose lock on the order is in force, or None """
        if self.owner_id is not None and self.locked_until is not None and self.locked_until > timezone.now():
            return self.owner
        return None

    @property
    def title(self):
        """ The order's number as the admin shows it, after its integration's prefix or else its site's """
        prefix = self.integration.order_prefix if self.integration_id else ''
        if not prefix:
            prefix = self.site.profile.order_prefix
        if prefix:
            prefix = f'{prefix}-'
        express = '/Э' if self.delivery == self.DELIVERY_EXPRESS else ''
        return f'{prefix}{self.id}{express}'

    @property
    def storefront(self):
        """
        The site whose storefront the links sent to the buyer lead to: the order's own site, unless it has no
        storefront (a marketplace's site, or one that staff place orders on), then its integration's, then the main one
        """
        for site in (self.site, self.integration.target_site if self.integration_id else None):
            if site is not None and has_storefront(site):
                return site
        return Site.objects.get_current()

    @property
    def total(self):
        return self.products_price + self.delivery_price

    @property
    def products_price(self):
        total = 0
        for item in self.items.all():
            total += item.price
        return total

    @property
    def products_quantity(self):
        quantity = 0
        for item in self.items.all():
            quantity += item.quantity
        return quantity

    @property
    def weight(self):
        # Once boxes are recorded, a missing box weight makes the shipment weight unknown.
        weight = 0
        for box in self.boxes.all():
            if box.weight == 0:
                return None
            weight += box.weight
        if weight > 0:
            return weight
        for item in self.items.all():
            if item.product.prom_weight == 0:
                return None
            weight += item.product.prom_weight * item.quantity
        return weight

    @property
    def has_fiscal(self):
        return self.meta and 'fiscalInfo' in self.meta

    @staticmethod
    def register(basket, **kwargs):
        """
        Places an order of the basket's contents for the user of its session, with kwargs as order fields. An
        integration, which only the caller gives (a marketplace's exchange), makes it cash on delivery, supplies the
        1C contractors and warehouse, and places an API's order on its source site.
        Wholesale prices are kept in kopecks, retail ones in whole roubles, and a set becomes an item for each of its
        parts. The gifts of a storefront's basket (BasketItem.gifts) follow the product they come with, at a discount of
        100 %; a marketplace's order gets none, as the marketplace doesn't promise them.
        """
        session_data = basket.session.get_decoded()
        uid = session_data.get('_auth_user_id')
        user = ShopUser.objects.get(id=uid)
        integration = kwargs.get('integration', None)
        if integration and integration.uses_api:
            kwargs['site'] = integration.source_site
        if 'site' not in kwargs:
            kwargs['site'] = Site.objects.get_current()
        order = Order(user=user, **kwargs)
        order.name = user.name
        order.postcode = user.postcode
        order.city = user.city
        order.address = user.address
        order.phone = user.phone
        order.email = user.email
        order.integration = integration
        if integration:
            order.payment = Order.PAYMENT_COD
            order.seller = integration.seller
            order.buyer = integration.buyer
            order.wirehouse = integration.wirehouse
        if order.seller is None:
            order.seller = Order.default_seller()
        order.save()

        wholesale = order.site.profile.wholesale
        user_discount = basket.user_discount

        if wholesale:
            qnt = Decimal('0.01')
        else:
            qnt = Decimal('1')

        # each item's prices and parts are read with the basket, not item by item
        items = basket.items.select_related('product').prefetch_related(
            'product__site_prices', Prefetch('product__set_constituents', queryset=ProductSet.objects.select_related('constituent')))
        for item in items:
            constituents = list(item.product.set_constituents.all())
            price = item.product.site_price(order.site)
            # API integrations supply the full discount as a fixed amount.
            if integration is not None and integration.uses_api:
                pct_discount = 0
                val_discount = item.ext_discount
            # Wholesale uses the fixed amount calculated by the basket.
            elif wholesale:
                pct_discount = 0
                val_discount = item.discount
            # Retail keeps the percentage and the product's fixed discount separate.
            else:
                pct_discount = basket.product_pct_discount(order.site, item.product, user_discount)
                val_discount = item.product.site_val_discount(order.site)
            if not constituents:
                order.items.create(product=item.product,
                                   product_price=price.quantize(qnt, rounding=ROUND_UP),
                                   pct_discount=pct_discount,
                                   val_discount=val_discount,
                                   quantity=item.quantity,
                                   meta=item.meta)
            else:
                # Ordered as its parts, which end the customer's watches of their own prices (order_item_saved())
                PriceWatch.objects.filter(user=user, product=item.product).delete()
                # Fulfillment needs separate order lines for the components of a set. Each part's share of the set
                # is what its own price, times how many come in a set, makes of the parts' sum; a repriced set
                # charges each part its own price less its discount in the set, a set with a price of its own is
                # split by the shares. The set's discount is split by the shares of what the parts are charged.
                last = len(constituents) - 1
                if item.product.recalculate_price:
                    unit_prices = []
                    for itm in constituents:
                        constituent_price = itm.constituent.ws_price if wholesale else itm.constituent.price
                        unit_prices.append((constituent_price * Decimal((100 - itm.discount) / 100)).quantize(qnt, rounding=ROUND_HALF_EVEN))
                    charged = [unit_price * itm.quantity for unit_price, itm in zip(unit_prices, constituents)]
                else:
                    full_price = price.quantize(qnt, rounding=ROUND_UP)
                    weights = [(itm.constituent.ws_price if wholesale else itm.constituent.price) * itm.quantity for itm in constituents]
                    weight = sum(weights)
                    # The part with the largest share takes the rest of the price, the others their shares rounded
                    # down, so that none is charged less than nothing: shares rounded up could leave a part given
                    # away below zero, 3002 over three parts of 1000 and a free one 1001 × 3 and -1.
                    rest = max(range(len(constituents)), key=lambda idx: weights[idx])
                    unit_prices = [Decimal(0)] * len(constituents)
                    charged = [Decimal(0)] * len(constituents)
                    for idx, itm in enumerate(constituents):
                        if idx != rest:
                            share = weights[idx] / weight if weight else Decimal(0)
                            unit_prices[idx] = (full_price * share / itm.quantity).quantize(qnt, rounding=ROUND_DOWN)
                            charged[idx] = unit_prices[idx] * itm.quantity
                    charged[rest] = full_price - sum(charged)
                    unit_prices[rest] = charged[rest] / constituents[rest].quantity  # which may not divide evenly
                # a part's discount in the set over 100% leaves it less than nothing: it gets no share of the discount
                charged_sum = sum(max(amount, Decimal(0)) for amount in charged)
                # each part's discount in one set, rounded down, the last one's the rest
                set_discounts = []
                for idx in range(last):
                    share = charged[idx] / charged_sum if charged_sum else Decimal(0)
                    set_discounts.append((val_discount * share).quantize(qnt, rounding=ROUND_DOWN))
                set_discounts.append(val_discount - sum(set_discounts))
                # The rest can be more than the last part is charged, as for a part given away: a receipt has no line
                # below zero, so the excess goes to the parts with the most room, and stays only when the set's
                # discount is more than the set costs
                excess = max(set_discounts[last] - max(charged[last], Decimal(0)), Decimal(0))
                set_discounts[last] -= excess
                for idx in sorted(range(last), key=lambda idx: charged[idx] - set_discounts[idx], reverse=True):
                    moved = min(max(charged[idx] - set_discounts[idx], Decimal(0)), excess)
                    set_discounts[idx] += moved
                    excess -= moved
                set_discounts[last] += excess
                for idx, itm in enumerate(constituents):
                    set_discount = set_discounts[idx]
                    if itm.quantity > 1:
                        # the line's sum is in total, and its discount is for the whole line
                        item_price = unit_prices[idx]
                        item_total = charged[idx] * item.quantity
                        item_discount = set_discount * item.quantity
                    else:
                        item_price = unit_prices[idx]
                        item_total = 0
                        item_discount = set_discount
                    # A part given away with the set keeps its zero price
                    order.items.create(product=itm.constituent,
                                       product_price=item_price,
                                       pct_discount=pct_discount,
                                       val_discount=item_discount,
                                       quantity=item.quantity * itm.quantity,
                                       total=item_total,
                                       meta=item.meta)
            gifts = item.gifts if integration is None else []
            for gift in gifts:
                parts = [(itm.constituent, itm.quantity) for itm in gift.set_constituents.select_related('constituent').order_by('pk')]
                for product, quantity in parts or [(gift, 1)]:
                    order.items.create(product=product,
                                       product_price=product.site_price(order.site).quantize(qnt, rounding=ROUND_UP),
                                       pct_discount=100,
                                       quantity=item.quantity * quantity)
        return order

    @staticmethod
    def default_seller():
        """ The 1C seller of orders that no integration supplies one for """
        return Contractor.objects.filter(pk=config.sw_default_seller).first()

    @staticmethod
    def reserved_quantities(products, suppliers=None):
        """
        What reserved orders hold of the products, {(product id, supplier id): quantity}, of the given suppliers or all
        of them, in one query
        """
        items = OrderItem.objects.filter(order__status=Order.STATUS_RESERVED, order__reserve_supplier__isnull=False, product__in=products)
        if suppliers is not None:
            items = items.filter(order__reserve_supplier__in=suppliers)
        rows = items.order_by().values('product', 'order__reserve_supplier').annotate(quantity=models.Sum('quantity'))
        return {(row['product'], row['order__reserve_supplier']): row['quantity'] for row in rows}

    def __str__(self):
        return "%s от %s" % (self.id, date_format(timezone.localtime(self.created), "DATETIME_FORMAT"))

    class Meta:
        verbose_name = 'заказ'
        verbose_name_plural = 'заказы'
        permissions = (
            ('change_order_spb', "Может редактировать заказы СПб"),
            # Granted to an account or its group, never implied by superuser, see sewingworld/api/common.py
            ('api_read_orders', "Может читать все заказы через API"),
        )
        # the order list's search (OrderAdmin.get_search_results): UPPER() of each field it looks in, as icontains compares
        indexes = [
            GinIndex(OpClass(Upper(Cast('id', models.TextField())), name='gin_trgm_ops'), name='shop_order_id_trgm'),
            GinIndex(OpClass(Upper('name'), name='gin_trgm_ops'), name='shop_order_name_trgm'),
            GinIndex(OpClass(Upper('phone'), name='gin_trgm_ops'), name='shop_order_phone_trgm'),
            GinIndex(OpClass(Upper('email'), name='gin_trgm_ops'), name='shop_order_email_trgm'),
            GinIndex(OpClass(Upper('address'), name='gin_trgm_ops'), name='shop_order_address_trgm'),
            GinIndex(OpClass(Upper('city'), name='gin_trgm_ops'), name='shop_order_city_trgm'),
            GinIndex(OpClass(Upper('comment'), name='gin_trgm_ops'), name='shop_order_comment_trgm'),
            GinIndex(OpClass(Upper('manager_comment'), name='gin_trgm_ops'), name='shop_order_mgr_comment_trgm'),
            GinIndex(OpClass(Upper('integration_number'), name='gin_trgm_ops'), name='shop_order_int_number_trgm'),
            GinIndex(OpClass(Upper('delivery_tracking_number'), name='gin_trgm_ops'), name='shop_order_tracking_trgm'),
            GinIndex(OpClass(Upper('delivery_info'), name='gin_trgm_ops'), name='shop_order_deliv_info_trgm'),
        ]
        constraints = [
            # A marketplace's order is registered once: integrations/orders.py looks the number up under a lock
            models.UniqueConstraint(fields=['integration', 'integration_number'], condition=~models.Q(integration_number=''),
                                    name='shop_order_integration_number_unique',
                                    violation_error_message='Заказ с таким номером в этой интеграции уже есть.'),
        ]


class Box(models.Model):
    order = models.ForeignKey(Order, related_name='boxes', related_query_name='box', on_delete=models.CASCADE)
    weight = models.FloatField('вес, кг', default=0)
    length = models.DecimalField('длина, см', max_digits=5, decimal_places=2, default=0)
    width = models.DecimalField('ширина, см', max_digits=5, decimal_places=2, default=0)
    height = models.DecimalField('высота, см', max_digits=5, decimal_places=2, default=0)

    def num(self, n):
        return int(n) if n == int(n) else n

    @property
    def code(self):
        return "{:010d}".format(self.pk)

    def __str__(self):
        if self.pk:
            return "{:010d} - {}x{}x{}см".format(self.pk, self.num(self.length), self.num(self.width), self.num(self.height))
        else:
            return super(Box, self).__str__()

    class Meta:
        verbose_name = 'коробка'
        verbose_name_plural = 'коробки'
        ordering = ['id']


class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name='items', related_query_name='item', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='+', verbose_name='товар', on_delete=models.PROTECT)
    product_price = models.DecimalField('цена товара', max_digits=10, decimal_places=2, default=0)
    pct_discount = models.PositiveSmallIntegerField('скидка, %', default=0)
    val_discount = models.DecimalField('скидка, руб', max_digits=10, decimal_places=2, default=0)
    quantity = models.PositiveSmallIntegerField('количество', default=1)
    # Above zero, the item's sum before the discount instead of product_price × quantity: register() sets it for the
    # parts of a set that come several to a set, whose unit price may not divide evenly
    total = models.DecimalField('сумма', max_digits=10, decimal_places=2, default=0)
    serial_number = models.CharField('SN', max_length=30, blank=True)
    box = models.ForeignKey(Box, blank=True, null=True, related_name='products', related_query_name='box', verbose_name='коробка', on_delete=models.SET_NULL)
    meta = models.JSONField(null=True, blank=True, editable=False)

    tracker = FieldTracker(fields=['quantity'])

    class Meta:
        verbose_name = 'товарная позиция'
        verbose_name_plural = 'товарные позиции'
        ordering = ['id']
        indexes = [
            Index(Upper('serial_number'), name='shop_orderitm_serialnumber_idx'),
            # the order list's search (OrderAdmin.get_search_results), which looks for a part of the number
            GinIndex(OpClass(Upper('serial_number'), name='gin_trgm_ops'), name='shop_orderitem_serial_trgm'),
        ]

    @property
    def price(self):
        if self.total > 0:
            price = self.total
            pd = Decimal(0)
            if self.pct_discount > 0:
                if self.order.site.profile.wholesale:
                    qnt = Decimal('0.01')
                else:
                    qnt = Decimal('1')
                pd = (price * Decimal(self.pct_discount / 100)).quantize(qnt, rounding=ROUND_HALF_EVEN)
            if self.val_discount > pd:
                pd = self.val_discount
            return price - pd
        else:
            return (self.product_price - self.discount) * self.quantity

    @property
    def cost(self):
        """
        The unit price less the discount. A line with a total has its discount for the whole line, and its price may not
        divide evenly by the quantity: its unit price is rounded to the kopeck, receipt_positions() add up exactly.
        """
        if self.total > 0 and self.quantity > 0:
            return (self.price / self.quantity).quantize(KOPECK, rounding=ROUND_HALF_EVEN)
        return self.product_price - self.discount

    def receipt_positions(self):
        """
        The line as positions of a fiscal receipt, [(quantity, unit price)], which add up to its price to the kopeck:
        one position, or two when the price doesn't divide evenly by the quantity, the second one a kopeck dearer
        """
        if self.quantity <= 0:
            return []
        unit, rest = divmod(int(self.price.quantize(KOPECK) * 100), self.quantity)
        positions = [(self.quantity - rest, Decimal(unit) / 100)]
        if rest:
            positions.append((rest, Decimal(unit + 1) / 100))
        return [(quantity, price.quantize(KOPECK)) for quantity, price in positions]

    @property
    def discount(self):
        pd = Decimal(0)
        if self.pct_discount > 0:
            price = self.product_price
            if self.order.site.profile.wholesale:
                qnt = Decimal('0.01')
            else:
                qnt = Decimal('1')
            pd = (price * Decimal(self.pct_discount / 100)).quantize(qnt, rounding=ROUND_HALF_EVEN)
        if self.val_discount > pd:
            pd = self.val_discount
        return pd

    @property
    def discount_text(self) -> str:
        """ Provides human readable discount string. """
        pd = Decimal(0)
        pdv = 0
        pdt = False
        if self.pct_discount > 0:
            price = self.product_price
            if self.order.site.profile.wholesale:
                qnt = Decimal('0.01')
            else:
                qnt = Decimal('1')
            pd = (price * Decimal(self.pct_discount / 100)).quantize(qnt, rounding=ROUND_HALF_EVEN)
            pdv = self.pct_discount
            pdt = True
        if self.val_discount > pd:
            pd = self.val_discount
            pdv = self.val_discount
            pdt = False
        if pd == 0:
            return ''
        pds = ' руб.'
        if pdt:
            pds = '%'
        return '%d%s' % (pdv, pds)

    def __str__(self):
        return "%s, %d шт." % (self.product.title, self.quantity)
