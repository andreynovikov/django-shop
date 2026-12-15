"""
What the order exchanges of the marketplaces (Ozon, Wildberries, Yandex.Market and SberMegaMarket, which isn't live)
share, so that they keep one design. Each of them has an OrderExchange:

- An order is registered once and never without its items: OrderExchange.register() looks its number up again and
  places it in one transaction that holds the rows of the integrations whose order it may be. So polls, their
  retries and pushes that overlap wait for each other instead of placing it twice. The integration's own row is
  enough, unless the marketplace's integrations may share an account (Ozon's do): then it is any of theirs. The
  order is placed for the marketplace's service user, with the basket of a session of that user, as Order.register()
  takes it, and an alert lists the items that no product was found for.
- What the marketplace changes in an order (its status, a cancellation, delivery details) goes through
  OrderExchange.sync(), which writes it with write_order(): the fields changed are saved and recorded in the order's
  history under the system user, and a page whose lease on the order (shop/order_lock.py) has ended loses it. A
  closed order is left alone, and so is one that a staff member's page holds: the next sync brings the change. What
  the managers must see at once, such as a failed exchange of the order, goes through OrderExchange.write(), which
  takes the lock from the page.
- Statuses only move an order in work forward, as they are numbered in the order of the workflow: advance(). A
  cancellation cancels a new order and raises an alert on one in work, once: cancellation().
- Polls ask for the open orders by OrderExchange.open_ids(); the tasks wrap their exchange in health.monitor() and
  retry RETRYABLE_ERRORS.

What differs stays with each marketplace: its API, how its products are found, and what its statuses mean.
"""
import json
import logging
from importlib import import_module

from django.conf import settings
from django.contrib import auth
from django.db import Error as DatabaseError, transaction
from django.views.decorators.debug import sensitive_variables

from shop import order_lock
from shop.models import Basket, Integration, Order, Product, ShopUser
from shop.tasks.workflow import with_alert, write_order


# What the order tasks retry: the network's failures (an HTTPError is an OSError), the database's, and a reply that
# isn't JSON
RETRYABLE_ERRORS = (OSError, DatabaseError, json.JSONDecodeError)

# Orders that no change of the marketplace reaches
CLOSED_STATUSES = (Order.STATUS_CANCELED, Order.STATUS_DONE, Order.STATUS_FINISHED)
# Orders in work, which the marketplace's statuses move forward and its cancellations flag
FULFILLMENT_STATUSES = (
    Order.STATUS_NEW, Order.STATUS_ACCEPTED, Order.STATUS_WAITING, Order.STATUS_COLLECTING,
    Order.STATUS_COLLECTED, Order.STATUS_DELIVERED_STORE, Order.STATUS_SENT, Order.STATUS_DELIVERED,
)


def positive_id(value):
    """ The marketplace's id that the value is, an int or a string of digits above zero, or None """
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value) or None
    return None


def find_product(integration, **lookup):
    """
    The product that the lookup finds, such as article=…, or None. When it finds several, as an article or a barcode
    may repeat outside the marketplace's catalog, the one in the integration.
    """
    products = Product.objects.filter(**lookup)
    try:
        return products.get()
    except Product.DoesNotExist:
        return None
    except Product.MultipleObjectsReturned:
        try:
            return products.filter(integration=integration).get()
        except (Product.DoesNotExist, Product.MultipleObjectsReturned):
            return None


def advance(order, status):
    """ {'status': status} when the status moves the order in work forward, otherwise {} """
    if status is not None and order.status in FULFILLMENT_STATUSES and order.status < status:
        return {'status': status}
    return {}


def cancellation(order, reason, status=Order.STATUS_CANCELED):
    """
    What the marketplace's cancellation for the reason changes, (fields, append) as write_order() takes them. A new
    order takes the status: cancelled, or a problem when the managers must see why. An order in work keeps its status
    and gets the reason as an alert for the managers. The reason is recorded in delivery_info too, so that it is
    raised once: an alert that a manager has cleared stays cleared.
    """
    if cancelled(order, reason):
        return {}, {}
    if order.status == Order.STATUS_NEW:
        return {'status': status}, {'delivery_info': reason}
    if order.status in (*FULFILLMENT_STATUSES, Order.STATUS_PROBLEM):
        return {'alert': with_alert(order.alert, reason)}, {'delivery_info': reason}
    return {}, {}


def cancelled(order, reason):
    """ Whether the order has the cancellation for the reason recorded """
    return reason in order.delivery_info.splitlines()


class OrderExchange:
    """
    The order exchange of a marketplace. name heads its alerts ('Яндекс Маркет: …'), by says who changed an order in
    its history ('Заказ изменён Яндекс Маркетом …'), user_phone is the phone of its service user, and logger its log.
    shared_accounts: its integrations may share an account, so an order number may be any of theirs.
    """

    def __init__(self, name, by, user_phone, logger, *, shared_accounts=False):
        self.name = name
        self.by = by
        self.user_phone = user_phone
        self.logger = logging.getLogger(logger)
        self.shared_accounts = shared_accounts

    def scope(self, integration):
        """ The integrations whose order a number of the integration's account may be """
        if self.shared_accounts:
            return Integration.objects.filter(source_site_id=integration.source_site_id)
        return Integration.objects.filter(pk=integration.pk)

    def open_ids(self, integration):
        """
        The marketplace's ids of the integration's open orders, sorted. A number that is no id, as an edit in the admin
        can leave, is skipped and logged, so that it stops no poll.
        """
        numbers = (Order.objects.filter(integration=integration).exclude(status__in=CLOSED_STATUSES)
                   .order_by().values_list('integration_number', flat=True))
        ids = set()
        for number in numbers:
            order_id = positive_id(number)
            if order_id is None:
                self.logger.warning('Order number %r of integration %s is no %s id', number, integration.pk, self.name)
            else:
                ids.add(order_id)
        return sorted(ids)

    @sensitive_variables()
    def session(self):
        """ A session of the marketplace's service user: Order.register() takes the buyer from the basket's session """
        user = ShopUser.objects.get(phone=self.user_phone)
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session[auth.SESSION_KEY] = user._meta.pk.value_to_string(user)
        session[auth.BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
        session[auth.HASH_SESSION_KEY] = user.get_session_auth_hash()
        session.save()
        return session

    @sensitive_variables()
    def register(self, integration, number, lines, **fields):
        """
        Places the integration's order of the marketplace's order number, unless an integration of scope() has it,
        and returns it, or None. lines() gives the basket's lines, {product: (quantity, ext_discount)}, or (quantity,
        ext_discount, meta) for what the marketplace's calls about the item need, such as SberMegaMarket's indexes of its
        units, and the codes of the items that no product was found for; it is called only for a new order. fields are the order's, such
        as its status and delivery details: those that Order.register() fills from the service user, such as the city,
        are set over them.
        """
        number = str(number)
        scope = self.scope(integration)
        if Order.objects.filter(integration__in=scope, integration_number=number).exists():
            return None
        with transaction.atomic():
            # An import that overlaps waits here until this one commits, and then finds the order
            list(scope.select_for_update(no_key=True).order_by('pk').values_list('pk', flat=True))
            if Order.objects.filter(integration__in=scope, integration_number=number).exists():
                return None
            products, unresolved = lines()
            basket = Basket.objects.create(site=integration.source_site, session_id=self.session().session_key,
                                           utm_source=integration.utm_source, secondary=True)
            for product, (quantity, ext_discount, *meta) in products.items():
                basket.items.create(product=product, quantity=quantity, ext_discount=ext_discount, meta=meta[0] if meta else None)
            if unresolved or not products:
                missing = ', '.join(dict.fromkeys(unresolved)) or 'заказ без товаров'
                self.logger.warning('%s order %s of integration %s has items without products: %s',
                                    self.name, number, integration.pk, missing)
                fields['alert'] = with_alert(fields.get('alert', ''), f'{self.name}: не удалось добавить товары: {missing}')
            order = Order.register(basket, integration=integration, integration_number=number, **fields)
            overridden = {field: value for field, value in fields.items() if getattr(order, field) != value}
            for field, value in overridden.items():
                setattr(order, field, value)
            if overridden:
                order.save(update_fields=overridden)
        return order

    @sensitive_variables()
    def sync(self, integration, number, change):
        """
        Applies the marketplace's changes to the integration's order of the number: change(order) gives them,
        (fields, append) as write_order() takes them, for the order locked in a transaction. A closed order, or one of
        another integration of the account, is left alone, and so is one that a staff member's page holds: the next
        sync brings the changes then. Of orders that repeat the number the first one placed is changed. Returns
        whether the order changed.
        """
        with transaction.atomic():
            order = (Order.objects.select_for_update(of=('self',)).select_related('owner').order_by('pk')
                     .filter(integration__in=self.scope(integration), integration_number=str(number)).first())
            if order is None or order.status in CLOSED_STATUSES:
                return False
            if order.integration_id != integration.pk:
                self.logger.warning('%s order %s of integration %s is order %s of integration %s',
                                    self.name, number, integration.pk, order.pk, order.integration_id)
                return False
            holder = order.lock_holder
            if holder is not None:
                self.logger.info('%s order %s is edited by %s, left to the next sync', self.name, order.pk, holder)
                return False
            return self._write(order, *change(order))

    @sensitive_variables()
    def write(self, order_id, change):
        """
        Writes change(order), (fields, append) as write_order() takes them, to the order at once: a staff member's
        page that holds it loses the lock and is told. Returns whether the order changed.
        """
        with transaction.atomic():
            order = order_lock.locked_order(order_id)
            if order is None:
                return False
            return self._write(order, *change(order))

    def _write(self, order, fields, append):
        return write_order(order, fields, append, ShopUser.objects.system_user(), self.by) != 'unchanged'
