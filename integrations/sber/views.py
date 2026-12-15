"""
Notifications that SberMegaMarket sends about its orders, with basic auth (SBER_MARKET_AUTH_USER and
SBER_MARKET_AUTH_PASSWORD in .env, see settings/integrations.py). The integration isn't live.

Each shipment of a new order becomes an order of the 'sber' integration, with the shipment id in integration_number:
EXCHANGE (tasks.py) registers it as the other marketplaces' orders are (integrations/orders.py), new, so that the
managers are told, and then accepts it, which confirms it to Sber (signals.py). Sber lists each unit of a product as
an item of its own; the order has one item for the product, whose meta lists Sber's indexes of its units
(tasks.item_indexes()). A cancellation, of the shipment or of some of its units, is an alert for the managers, written
at once.
"""
import base64
import hmac
import logging
import json
from datetime import date
from decimal import Decimal, ROUND_UP
from functools import partial, wraps

from django.conf import settings
from django.contrib.sites.models import Site
from django.db import transaction
from django.http import JsonResponse, HttpResponseForbidden
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt

from integrations.orders import advance, cancellation, find_product, positive_id
from shop.models import Integration, Order

from .tasks import EXCHANGE, item_indexes


logger = logging.getLogger('sber')

SBER_MARKET = getattr(settings, 'SBER_MARKET', {})
MAX_QUANTITY = 32767  # of an order item
# The alerts of Sber's cancellations, of the whole shipment or of some of its items (their codes follow)
SHIPMENT_CANCELLED = 'Заказ отменён'
ITEMS_CANCELLED = 'Удалены некоторые позиции заказа: {}'


def auth_required(func):
    @wraps(func)
    def _wrapped_view(request, *args, **kwargs):
        if 'HTTP_AUTHORIZATION' in request.META:
            auth = request.META['HTTP_AUTHORIZATION'].split()
            if len(auth) == 2:
                if auth[0].lower() == "basic":
                    try:
                        uname, passwd = base64.b64decode(auth[1], validate=True).decode('utf8').split(':', 1)
                    except ValueError:  # not base64, not UTF-8 or no colon
                        return HttpResponseForbidden()
                    user, password = SBER_MARKET.get('auth_user', ''), SBER_MARKET.get('auth_password', '')
                    if (user and password and hmac.compare_digest(uname.encode(), user.encode())
                            and hmac.compare_digest(passwd.encode(), password.encode())):
                        return func(request, *args, **kwargs)
        return HttpResponseForbidden()
    return _wrapped_view


def no_shipments():
    return JsonResponse({"success": 0, "meta": {}, "error": {"message": "Нет отправлений"}})


def failure(error):
    return JsonResponse({"success": 0, "meta": {}, "error": {"message": str(error)}})


def orders_done(orders):
    """ The answer naming the order of each shipment """
    return JsonResponse({"data": {}, "meta": {"ids": [str(order.id) for order in orders]}, "success": 1})


def sber_integration():
    """ The integration of SberMegaMarket's orders, or None """
    return Integration.objects.filter(target_site=Site.objects.get_current(), utm_source='sber').first()


def shipment_order(integration, shipment_id):
    """ The integration's order of the shipment, the first one placed, or None """
    return (Order.objects.filter(integration__in=EXCHANGE.scope(integration), integration_number=str(shipment_id))
            .order_by('pk').first())


def _shipment_lines(integration, shipment):
    """
    The basket's lines of the shipment, one for each product, with Sber's indexes of its units in meta and their
    discount off the product's price on Sber's site, and the offers that no product was found for
    """
    units = {}
    unresolved = []
    for item in shipment.get('items') or []:
        offer_id, quantity, price = item.get('offerId'), item.get('quantity', 1), item.get('price')
        product_id = positive_id(offer_id)
        product = find_product(integration, pk=product_id) if product_id else None
        if (product is None or type(quantity) is not int or not 0 < quantity <= MAX_QUANTITY
                or type(price) not in (int, float) or price < 0):
            unresolved.append(str(offer_id or 'без артикула'))
            continue
        units.setdefault(product, []).append((str(item.get('itemIndex')), quantity, Decimal(str(price)) * quantity))
    site = integration.source_site
    precision = Decimal('0.01') if site.profile.wholesale else Decimal('1')
    lines = {}
    for product, product_units in units.items():
        quantity = sum(count for _, count, _ in product_units)
        if quantity > MAX_QUANTITY:
            unresolved.append(str(product.pk))
            continue
        unit_price = sum(paid for _, _, paid in product_units) / quantity
        list_price = product.site_price(site).quantize(precision, rounding=ROUND_UP)
        discount = max(Decimal(0), list_price - unit_price).quantize(Decimal('0.01'))
        lines[product] = (quantity, discount, {'itemIndex': [index for index, _, _ in product_units]})
    return lines, unresolved


def _shipment_fields(shipment):
    """ The buyer's name, the address and the dispatch date of the shipment """
    label = shipment.get('label') or {}
    region, city, address = label.get('region'), label.get('city'), label.get('address')
    fields = {}
    full_address = ', '.join(filter(None, [region, city if city != region else None, address]))
    if city:
        fields['city'] = city
    if full_address:
        fields['address'] = full_address
    if label.get('fullName'):
        fields['name'] = label['fullName']
    shipping_date = (shipment.get('shipping') or {}).get('shippingDate')
    if shipping_date:
        fields['delivery_dispatch_date'] = date.fromisoformat(shipping_date.split('T')[0])
    return fields


def _accepted(order):
    """ Accepting the new order confirms it to Sber, see signals.py """
    return advance(order, Order.STATUS_ACCEPTED), {}


def register_shipment(integration, shipment):
    """ The order of a shipment of a new order, placed and accepted; a shipment placed already keeps its order """
    shipment_id = shipment.get('shipmentId')
    if not shipment_id:
        raise ValueError('Shipment without shipmentId')
    order = EXCHANGE.register(integration, shipment_id, partial(_shipment_lines, integration, shipment), **_shipment_fields(shipment))
    if order is None:  # Sber repeats a notification whose answer it didn't get
        order = shipment_order(integration, shipment_id)
        logger.info('Shipment %s is already order %s', shipment_id, order.pk)
        return order
    EXCHANGE.write(order.pk, _accepted)
    return order


def cancel_shipment(integration, shipment):
    """
    The order of a shipment that Sber cancelled, in whole or in part, with an alert for the managers, once. A new order
    becomes a problem rather than cancelled, which would send Sber a rejection of it (tasks.reject_sber_order()).
    """
    shipment_id = shipment.get('shipmentId')
    order = shipment_order(integration, shipment_id) if shipment_id else None
    if order is None:
        raise LookupError(f'No order of shipment {shipment_id}')
    units = {index: item for item in order.items.select_related('product') for index in item_indexes(item)}
    cancelled = {}
    for sber_item in shipment.get('items') or []:
        index = str(sber_item.get('itemIndex'))
        item = units.get(index)
        if item is None or str(item.product_id) != str(sber_item.get('offerId')):
            raise ValueError('Wrong product SKU')
        cancelled[index] = item
    if cancelled.keys() == units.keys():
        reason = SHIPMENT_CANCELLED
    else:
        reason = ITEMS_CANCELLED.format(', '.join(dict.fromkeys(item.product.code for item in cancelled.values())))
    EXCHANGE.write(order.pk, partial(cancellation, reason=reason, status=Order.STATUS_PROBLEM))
    return order


@require_POST
@csrf_exempt
@auth_required
def new_order(request):
    data = json.loads(request.body.decode('utf-8'))
    logger.info('>>> ' + request.path)
    logger.debug(data)
    sber_order = data.get('data', {})
    shipments = sber_order.get('shipments') or []
    if not shipments:
        return no_shipments()

    integration = sber_integration()
    if integration is None or not integration.enabled:
        logger.warning('Order of SberMegaMarket without an enabled integration')
        return failure('Интеграция отключена')

    # One transaction for all the shipments: a notification that fails leaves no orders, and its retry places them all
    orders = []
    try:
        with transaction.atomic():
            for shipment in shipments:
                orders.append(register_shipment(integration, shipment))
    except Exception as e:
        logger.exception(e)
        return failure(e)

    return orders_done(orders)


@require_POST
@csrf_exempt
@auth_required
def cancel_order(request):
    data = json.loads(request.body.decode('utf-8'))
    logger.info('>>> ' + request.path)
    logger.debug(data)
    sber_order = data.get('data', {})
    shipments = sber_order.get('shipments') or []
    if not shipments:
        return no_shipments()

    integration = sber_integration()
    if integration is None:
        logger.warning('Cancellation of SberMegaMarket without an integration')
        return failure('Интеграция не настроена')

    # The alerts of all the shipments, or none of them
    orders = []
    try:
        with transaction.atomic():
            for shipment in shipments:
                orders.append(cancel_shipment(integration, shipment))
    except Exception as e:
        logger.exception(e)
        return failure(e)

    return orders_done(orders)
