import datetime
import re

from collections import defaultdict
from decimal import Decimal, ROUND_UP, ROUND_HALF_EVEN

from django.contrib import admin
from django.contrib.humanize.templatetags.humanize import intcomma
from django.contrib.sessions.models import Session
from django.contrib.sites.models import Site
from django.db import models, transaction
from django.utils import timezone
from django.utils.functional import cached_property

from . import Product, ShopUser

__all__ = [
    'Basket', 'BasketItem', 'Favorites', 'PriceWatch'
]


class Basket(models.Model):
    session = models.ForeignKey(Session, null=True, on_delete=models.SET_NULL)
    site = models.ForeignKey(Site, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)
    # The customer's phone for the abandoned basket notice. The API no longer takes it: it gave the discount of the
    # account with that phone.
    phone = models.CharField(max_length=30, blank=True)
    # Made for the customer rather than by them: by an integration, a preorder or the link in an abandoned basket
    # notice. It gets no abandoned basket notice.
    secondary = models.BooleanField(default=False)

    @classmethod
    def get_or_create_for_session(cls, site, session_key):
        """
        The site's basket of the storefront session, created when missing. Call it inside transaction.atomic():
        the session row stays locked until the transaction ends, so that concurrent requests get one basket.
        """
        Session.objects.select_for_update().filter(pk=session_key).first()
        return cls.objects.get_or_create(site=site, session_id=session_key)

    def link_contents(self):
        """ Products and quantities for the link in the abandoned basket notice, '<product id>*<quantity>,...' """
        return ','.join('%s*%s' % (item.product_id, item.quantity) for item in self.items.all())

    @staticmethod
    def parse_link_contents(contents):
        """ Parses link_contents() into {product id: quantity}, skipping malformed entries """
        parsed = {}
        for part in contents.split(','):
            match = re.fullmatch(r'(\d{1,9})\*(\d{1,5})', part.strip())
            if not match:
                continue
            product_id, quantity = map(int, match.groups())
            if 0 < quantity <= 32767:  # PositiveSmallIntegerField range
                parsed[product_id] = quantity
        return parsed

    @classmethod
    def product_cost_for_user(cls, site, product, product_price, user):
        return product_price - cls.product_discount_with_user_discount(site, product, user.discount)

    @classmethod
    def product_pct_discount(cls, site, product, user_discount):
        """ Calculates maximum percent discount based on product, user discount and maximum allowed discount """
        site_price = product.site_price_record(site)
        if site_price is not None:
            pd = site_price.pct_discount
        elif site.profile.wholesale:
            pd = product.ws_pct_discount
        else:
            pd = product.pct_discount
        pd = max(pd, user_discount)

        if site.profile.wholesale:
            if pd > product.ws_max_discount:
                pd = product.ws_max_discount
            # no lower than sp_price: a discount that would go below it shrinks to what keeps the price there
            pdp = round(product.ws_price * Decimal((100 - pd) / 100))
            if pdp < product.sp_price:
                # none at all when the wholesale price is already no higher than sp_price, or missing
                d = product.ws_price - product.sp_price
                pd = int(d / product.ws_price * 100) if d > 0 else 0
        else:
            if pd > product.max_discount:
                pd = product.max_discount
        return pd

    @classmethod
    def product_discount_parts(cls, site, product, user_discount):
        """
        The product's discount in roubles, and the percentage it comes from or None when the discount in roubles of
        the product (val_discount) is the bigger one
        """
        pd = Decimal(0)
        percent = None
        pct = cls.product_pct_discount(site, product, user_discount)
        if pct > 0:
            price = product.site_price(site)
            if site.profile.wholesale:
                qnt = Decimal('0.01')
            else:
                qnt = Decimal('1')
            pd = (price.quantize(qnt, rounding=ROUND_UP) * Decimal(pct / 100)).quantize(qnt, rounding=ROUND_HALF_EVEN)
            percent = pct
        if not site.profile.wholesale:
            site_price = product.site_price_record(site)
            if site_price is not None:
                pvd = site_price.val_discount
            else:
                pvd = product.val_discount
            if pvd > pd:
                pd = pvd
                percent = None
        return pd, percent

    @classmethod
    def product_discount_with_user_discount(cls, site, product, user_discount):
        """ Calculates final product discount considering user discount """
        return cls.product_discount_parts(site, product, user_discount)[0]

    def product_discount(self, product):
        """ Provides discount for basket items using basket owner """
        return self.product_discount_with_user_discount(self.site, product, self.user_discount)

    def product_discount_text(self, product):
        """ The discount of product_discount() as text, such as '10%' or '1,500 руб.' """
        pd, percent = self.product_discount_parts(self.site, product, self.user_discount)
        if pd == 0:
            return ''
        if percent is not None:
            return '{}%'.format(percent)
        return '{} руб.'.format(intcomma(pd.quantize(Decimal('1'), rounding=ROUND_UP)))

    @property
    def total(self):
        total = Decimal('0')
        for item in self.items.all():
            total += item.price
        return total

    @property
    def quantity(self):
        quantity = 0
        for item in self.items.all():
            quantity += item.quantity
        return quantity

    @cached_property
    def user_discount(self):
        """
        The bigger of the session's promo discount and the personal discount of the session's user. Only a signed-in
        customer gets their own: a phone given with the basket proves nothing.
        """
        session_data = self.session.get_decoded()
        discount = session_data.get('discount', 0)
        uid = session_data.get('_auth_user_id')
        try:
            user = ShopUser.objects.get(id=uid)
            if user.discount > discount:
                return user.discount
        except ShopUser.DoesNotExist:
            pass
        return discount

    @cached_property
    def gifts(self):
        """ The gifts that come with the products of the basket, {product id: [gift, ...]}, see Product.gifts_with() """
        return Product.gifts_with([item.product_id for item in self.items.all()], self.site)

    def update_session(self, session_key):
        if self.session_id != session_key:
            self.session_id = session_key
            self.save()

    @admin.display(description='Created recently?', ordering='created', boolean=True)
    def was_created_recently(self):
        return self.created >= timezone.now() - datetime.timedelta(days=1)


class BasketItem(models.Model):
    basket = models.ForeignKey(Basket, related_name='items', related_query_name='item', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='+', on_delete=models.PROTECT)
    quantity = models.PositiveSmallIntegerField(default=1)
    # Discount in roubles that an API integration (a marketplace) gives on the item; the order takes it as it is
    ext_discount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    meta = models.JSONField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ['id']
        constraints = [
            # one row per product, which the basket API looks up; concurrent additions used to make two
            models.UniqueConstraint(fields=['basket', 'product'], name='basketitem_product'),
        ]

    @property
    def price(self):
        price = self.cost * Decimal(self.quantity)
        if self.basket.site.profile.wholesale:
            return price.quantize(Decimal('0.01'), rounding=ROUND_UP)
        else:
            return price  # .quantize(Decimal('1'), rounding=ROUND_UP)

    @property
    def cost(self):
        cost = self.product.site_price(self.basket.site) - self.discount
        if self.basket.site.profile.wholesale:
            return cost
        else:
            return cost.quantize(Decimal('1'), rounding=ROUND_UP)

    @property
    def discount(self):
        return self.basket.product_discount(self.product)

    @property
    def discount_text(self) -> str:
        """ Provides human readable discount string. """
        return self.basket.product_discount_text(self.product)

    @property
    def gifts(self):
        """
        The products given free with this one, as many of each as the item has. They aren't kept in the basket, so they
        always follow the item, and neither its total nor its quantity counts them; Order.register() orders them.
        """
        return self.basket.gifts.get(self.product_id, [])


class Favorites(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    user = models.ForeignKey(ShopUser, on_delete=models.CASCADE, related_name='favorites')
    site = models.ForeignKey(Site, on_delete=models.PROTECT)

    class Meta:
        verbose_name = 'избранное'
        verbose_name_plural = 'избранные'
        unique_together = ('product', 'user', 'site')
        ordering = ['id']


class PriceWatch(models.Model):
    """
    A customer waiting for the product to get cheaper on the site, «Хочу дешевле» on its page. The hourly task
    shop.tasks.check_price_watches tells them of a drop of the price, which becomes the cost to beat. The watch ends
    when its period does or when the customer orders the product (order_item_saved() in shop/signals.py).
    """
    PERIODS = {
        '2weeks': datetime.timedelta(days=14),
        'month': datetime.timedelta(days=30),
        '3months': datetime.timedelta(days=91),
        'halfyear': datetime.timedelta(days=183),
    }
    # A drop to tell of, 1% of the cost or more; smaller ones add up
    MIN_DROP = Decimal('0.01')

    user = models.ForeignKey(ShopUser, verbose_name='покупатель', on_delete=models.CASCADE, related_name='price_watches')
    site = models.ForeignKey(Site, verbose_name='сайт', on_delete=models.PROTECT, related_name='+')
    product = models.ForeignKey(Product, verbose_name='товар', on_delete=models.CASCADE, related_name='price_watches')
    # What the product cost on the site (Product.site_cost()) when the watch began, then the price last told of
    cost = models.DecimalField('цена', max_digits=10, decimal_places=2)
    created = models.DateTimeField('создан', default=timezone.now, editable=False)
    expires = models.DateTimeField('действует до', db_index=True)

    class Meta:
        verbose_name = 'запрос «Хочу дешевле»'
        verbose_name_plural = 'запросы «Хочу дешевле»'
        ordering = ['-created', '-id']
        constraints = [
            models.UniqueConstraint(fields=['user', 'site', 'product'], name='shop_pricewatch_once'),
        ]

    def __str__(self):
        return f'{self.product} – {self.user}'

    @classmethod
    def active(cls):
        """ The watches whose period isn't over; the others stay until the nightly task removes them """
        return cls.objects.filter(expires__gt=timezone.now())

    @classmethod
    def start(cls, user, site, product, period):
        """
        Watches the product for the period, one of PERIODS, from now on. A watch still active keeps its cost, and its
        end when that is later: it isn't saved then, so that the managers hear only of changes (shop/signals.py).
        """
        now = timezone.now()
        begun = {'cost': product.site_cost(site), 'created': now, 'expires': now + cls.PERIODS[period]}
        with transaction.atomic():
            watch, created = cls.objects.select_for_update().get_or_create(user=user, site=site, product=product, defaults=begun)
            if not created:
                if watch.expires >= begun['expires']:
                    return watch
                if watch.expires > now:
                    begun = {'expires': begun['expires']}
                for field, value in begun.items():
                    setattr(watch, field, value)
                watch.save(update_fields=begun)
        return watch

    def is_drop(self, cost):
        """ Whether the cost is so much lower than the watch's that the customer is told """
        return cost <= self.cost * (1 - self.MIN_DROP)

    @classmethod
    def dropped(cls):
        """
        The active watches to tell of a drop, a list of (watch, cost now) for each customer and site: the product
        costs less on the watch's site, can be ordered there and is in stock, which is counted if it was reset. The
        notice is an SMS, so customers whose phone isn't proven to be theirs are left out.
        """
        watches = defaultdict(list)
        for watch in cls.active().filter(user__is_active=True, user__phone_verified=True).select_related('user'):
            watches[watch.site_id].append(watch)
        found = []
        for site in Site.objects.filter(pk__in=watches).select_related('profile'):
            queryset = Product.objects.filter(pk__in={watch.product_id for watch in watches[site.pk]}).only(
                'code', 'title', 'price', 'pct_discount', 'val_discount', 'ws_price', 'ws_pct_discount')
            products = {product.pk: product for product in Product.orderable(queryset, site)}
            for watch in watches[site.pk]:
                product = products.get(watch.product_id)
                if product is not None and watch.is_drop(product.site_cost(site)):
                    watch.site, watch.product = site, product
                    found.append((watch, product.site_cost(site)))
        products = Product.objects.filter(pk__in={watch.product_id for watch, _ in found})
        Product.count_reset_stocks(products)
        in_stock = set(products.filter(num__gt=0).values_list('pk', flat=True))
        dropped = defaultdict(list)
        for watch, cost in found:
            if watch.product_id in in_stock:
                dropped[watch.user_id, watch.site_id].append((watch, cost))
        return list(dropped.values())
