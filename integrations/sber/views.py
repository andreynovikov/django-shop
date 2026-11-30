"""
Notifications that SberMegaMarket sends about its orders, with basic auth (SBER_MARKET_AUTH_USER and
SBER_MARKET_AUTH_PASSWORD in .env, see settings/integrations.py).
Each shipment of a new order becomes an order of the 'sber' integration, with the shipment id in
delivery_tracking_number.
"""
import base64
import hmac
import logging
import json
from datetime import datetime
from functools import wraps

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.http import JsonResponse, HttpResponseForbidden
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt

from shop.models import Product, Basket, BasketItem, Order, ShopUser, Integration


logger = logging.getLogger('sber')

SBER_MARKET = getattr(settings, 'SBER_MARKET', {})


def token_required(func):
    @wraps(func)
    def _wrapped_view(request, *args, **kwargs):
        # Unset credentials are empty, and an empty header must not match them
        token = SBER_MARKET.get('token', '')
        if not token or not hmac.compare_digest(request.META.get('HTTP_AUTHORIZATION', '').encode(), token.encode()):
            return HttpResponseForbidden()
        return func(request, *args, **kwargs)
    return _wrapped_view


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

    # Order.register() takes the buyer from the basket's session, so this request's session is signed in
    # as the service user of SberMegaMarket orders
    user = ShopUser.objects.get(phone='0001')
    integration = Integration.objects.filter(target_site=request.site, utm_source='sber').first()

    if not request.session.session_key:
        request.session.save()
        request.session.modified = True
    request.session[SESSION_KEY] = user._meta.pk.value_to_string(user)
    request.session.save()

    for shipment in shipments:
        basket = Basket.objects.create(site=integration.source_site, session_id=request.session.session_key, utm_source='sber', secondary=True)

        for sber_item in shipment.get('items', []):
            try:
                item_index = sber_item.get('itemIndex', '-1')
                offer_id = sber_item.get('offerId', '#NO_SKU#')
                product = Product.objects.get(pk=offer_id)
                price = sber_item.get('price', 0)
                quantity = sber_item.get('quantity', 0)
                item = BasketItem(basket=basket, product=product, quantity=quantity, meta={'itemIndex': item_index})
                if product.price > price:
                    item.ext_discount = product.price - Decimal(price)
                item.save()
            except Exception as e:
                logger.exception(e)
                return JsonResponse({"success": 0, "meta": {}, "error": {"message": str(e)}})

        basket.save()

        kwargs = {
            'integration': integration,
            'delivery_tracking_number': shipment.get('shipmentId', None)
        }
        order = Order.register(basket, **kwargs)

        full_address = []
        delivery = shipment.get('label', {})
        region = delivery.get('region', None)
        if region:
            full_address.append(region)
        city = delivery.get('city', None)
        if city:
            if city != region:
                full_address.append(city)
            order.city = city
        address = delivery.get('address', None)
        if address:
            full_address.append(address)

        if full_address:
            order.address = ', '.join(full_address)

        full_name = delivery.get('fullName', None)
        if full_name:
            order.name = full_name

        date = shipment.get('shipping', {}).get('shippingDate', None)
        if date:
            order.delivery_dispatch_date = datetime.strptime(date.split('T')[0], '%Y-%m-%d')

        order.status = Order.STATUS_ACCEPTED  # The status-change signal initiates confirmation.
        order.save(update_fields=['city', 'address', 'name', 'delivery_dispatch_date', 'status'])

    return JsonResponse({"data": {}, "meta": {"id": str(order.id)}, "success": 1})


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

    for shipment in shipments:
        shipment_id = shipment.get('shipmentId', None)
        try:
            order = Order.objects.get(delivery_tracking_number=shipment_id)
            deleted_items = []
            # Sber can cancel individual items without canceling the shipment.
            for sber_item in shipment.get('items', []):
                item_index = sber_item.get('itemIndex', '-1')
                offer_id = sber_item.get('offerId', '#NO_SKU#')
                item = order.items.get(meta__itemIndex=item_index)
                if str(item.product.id) != offer_id:
                    raise Exception('Wrong product SKU')
                deleted_items.append(item)
            # The items stay in the order: the alert tells the managers what was cancelled
            if order.items.count() == len(deleted_items):
                order.alert = 'Заказ отменён'
            else:
                codes = ', '.join([item.product.code for item in deleted_items])
                order.alert = 'Удалены некоторые позиции заказа: {}'.format(codes)
            order.save(update_fields=['alert'])
        except Exception as e:
            logger.exception(e)
            return JsonResponse({"success": 0, "meta": {}, "error": {"message": str(e)}})

    return JsonResponse({"data": {}, "meta": {"id": str(order.id)}, "success": 1})
