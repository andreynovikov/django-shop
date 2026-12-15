"""
Status changes of SberMegaMarket orders reported to its API, see signals.py; the integration isn't live. A call that
the API refuses puts the order into the problem status with the error added to delivery_info (through update_order(),
which waits for the admin's lock on the order), and is retried every 10 minutes. The delivery date of the order's
details is written as update_order() writes, waiting for the lock too: Sber only notifies, and no later sync would
bring it. Its orders are registered and changed by EXCHANGE, as those of the other marketplaces are
(integrations/orders.py, views.py).
"""
import json
import logging
from datetime import date
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import django.db

from django.conf import settings
from django.utils import timezone

from celery import shared_task


from integrations.orders import OrderExchange
from shop.models import Order, ShopUser
from shop.tasks.workflow import change_locked_order, update_order, write_order


logger = logging.getLogger('sber')

SBER_MARKET = getattr(settings, 'SBER_MARKET', {})

EXCHANGE = OrderExchange('СберМегаМаркет', 'СберМегаМаркетом', user_phone='0001', logger='sber')


def item_indexes(item):
    """
    Sber's indexes of the order item's units, which its calls name: Sber lists each unit as an item, and an order item
    has all those of its product, see views.py. Orders placed before keep one index, as Sber's items then had one unit.
    """
    indexes = (item.meta or {}).get('itemIndex')
    return [str(index) for index in indexes] if isinstance(indexes, list) else [str(indexes)]


def units(order):
    """ The order's units as Sber's calls name them """
    return [{'itemIndex': index, 'offerId': item.product_id} for item in order.items.all() for index in item_indexes(item)]


class TaskFailure(Exception):
    pass


@shared_task(bind=True, autoretry_for=(OSError, django.db.Error, json.decoder.JSONDecodeError), retry_backoff=3, retry_jitter=False)
def confirm_sber_order(self, order_id):
    order = Order.objects.get(id=order_id)
    sber_order = order.integration_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    items = units(order)

    data = {
        'data': {
            'token': SBER_MARKET.get('token', ''),
            'shipments': [{
                'shipmentId': sber_order,
                'orderCode': str(order.id),
                'items': items
            }]
        },
        'meta': {}
    }
    data_encoded = json.dumps(data).encode('utf-8')
    logger.info('>>> /order/confirm')
    logger.info(data_encoded)

    url = SBER_MARKET.get('api', '') + '/order/confirm'
    headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'User-Agent': 'Mozilla/5.0'  # F*cking Sber rejects requests with urllib's default user agent.
    }
    request = Request(url, data_encoded, headers, method='POST')
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        status = result.get('data', {}).get('result', None)
        return '{}: {}'.format(order_id, status)
    except HTTPError as e:
        content = e.read()
        error = content.decode('utf-8')
        logger.error(error)
        update_order.delay(order.pk, {'status': Order.STATUS_PROBLEM}, append={'delivery_info': error})
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes


@shared_task(bind=True, autoretry_for=(OSError, django.db.Error, json.decoder.JSONDecodeError), retry_backoff=3, retry_jitter=False)
def reject_sber_order(self, order_id):
    order = Order.objects.get(id=order_id)
    sber_order = order.integration_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    items = units(order)

    data = {
        'data': {
            'token': SBER_MARKET.get('token', ''),
            'shipments': [{
                'shipmentId': sber_order,
                'orderCode': str(order.id),
                'items': items
            }],
            'reason': {
                'type': 'OUT_OF_STOCK'
            }
        },
        'meta': {}
    }
    data_encoded = json.dumps(data).encode('utf-8')
    logger.info('>>> /order/reject')
    logger.info(data_encoded)

    url = SBER_MARKET.get('api', '') + '/order/reject'
    headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'User-Agent': 'Mozilla/5.0'  # F*cking Sber rejects requests with urllib's default user agent.
    }
    request = Request(url, data_encoded, headers, method='POST')
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        status = result.get('data', {}).get('result', None)
        return '{}: {}'.format(order_id, status)
    except HTTPError as e:
        content = e.read()
        error = content.decode('utf-8')
        logger.error(error)
        update_order.delay(order.pk, {'status': Order.STATUS_PROBLEM}, append={'delivery_info': error})
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes


@shared_task(bind=True, autoretry_for=(OSError, django.db.Error, json.decoder.JSONDecodeError), retry_backoff=3, retry_jitter=False)
def notify_sber_order_packed(self, order_id):
    order = Order.objects.get(id=order_id)
    sber_order = order.integration_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    items = []
    count = 0
    for box in order.boxes.all():
        count += 1
        for item in order.items.filter(box=box):
            for index in item_indexes(item):
                items.append({
                    'itemIndex': index,
                    'boxes': [{
                        'boxIndex': count,
                        'boxCode': '{}*{}*{}'.format(SBER_MARKET.get('merchant_code', ''), order.id, count)
                    }]
                })

    data = {
        'data': {
            'token': SBER_MARKET.get('token', ''),
            'shipments': [{
                'shipmentId': sber_order,
                'orderCode': str(order.id),
                'items': items
            }]
        },
        'meta': {}
    }
    data_encoded = json.dumps(data).encode('utf-8')
    logger.info('>>> /order/packing')
    logger.info(data_encoded)

    url = SBER_MARKET.get('api', '') + '/order/packing'
    headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'User-Agent': 'Mozilla/5.0'  # F*cking Sber rejects requests with urllib's default user agent.
    }
    request = Request(url, data_encoded, headers, method='POST')
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        status = result.get('data', {}).get('result', None)
        return '{}: {}'.format(order_id, status)
    except HTTPError as e:
        content = e.read()
        error = content.decode('utf-8')
        logger.error(error)
        update_order.delay(order.pk, {'status': Order.STATUS_PROBLEM}, append={'delivery_info': error})
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes


@shared_task(bind=True, autoretry_for=(OSError, django.db.Error, json.decoder.JSONDecodeError), retry_backoff=3, retry_jitter=False)
def notify_sber_order_shipped(self, order_id):
    order = Order.objects.get(id=order_id)
    sber_order = order.integration_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    boxes = []
    count = 0
    for box in order.boxes.all():
        count += 1
        boxes.append({
            'boxIndex': count,
            'boxCode': '{}*{}*{}'.format(SBER_MARKET.get('merchant_code', ''), order.id, count)
        })

    data = {
        'data': {
            'token': SBER_MARKET.get('token', ''),
            'shipments': [{
                'shipmentId': sber_order,
                'boxes': boxes,
                'shipping': {
                    'shippingDate': timezone.localtime(timezone.now()).replace(microsecond=0).isoformat()
                }
            }]
        },
        'meta': {}
    }
    data_encoded = json.dumps(data).encode('utf-8')
    logger.info('>>> /order/packing')
    logger.info(data_encoded)

    url = SBER_MARKET.get('api', '') + '/order/shipping'
    headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'User-Agent': 'Mozilla/5.0'  # F*cking Sber rejects requests with urllib's default user agent.
    }
    request = Request(url, data_encoded, headers, method='POST')
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        status = result.get('data', {}).get('result', None)
        return '{}: {}'.format(order_id, status)
    except HTTPError as e:
        content = e.read()
        error = content.decode('utf-8')
        logger.error(error)
        update_order.delay(order.pk, {'status': Order.STATUS_PROBLEM}, append={'delivery_info': error})
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes


@shared_task(bind=True, autoretry_for=(OSError, django.db.Error, json.decoder.JSONDecodeError), retry_backoff=3, retry_jitter=False)
def get_sber_order_details(self, order_id):
    order = Order.objects.get(id=order_id)
    sber_order = order.integration_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    data = {
        'data': {
            'token': SBER_MARKET.get('token', ''),
            'shipments': [sber_order]
        },
        'meta': {}
    }
    data_encoded = json.dumps(data).encode('utf-8')
    logger.info('>>> /order/get')
    logger.info(data_encoded)

    url = SBER_MARKET.get('api', '') + '/order/get'
    headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'User-Agent': 'Mozilla/5.0'  # F*cking Sber rejects requests with urllib's default user agent.
    }
    request = Request(url, data_encoded, headers, method='POST')
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        shipment = result.get('data', {}).get('shipments', [{}])[0]
        delivery_date = shipment.get('deliveryDate')
        delivery_method = shipment.get('deliveryMethodId')  # 'PICKUP', 'COURIER'
        deposited_amount = shipment.get('depositedAmount')
        logger.info('{} {} {}'.format(delivery_date, delivery_method, deposited_amount))
        if not delivery_date:
            raise self.retry(countdown=60 * 15, max_retries=6)  # 15 minutes
        handing_date = date.fromisoformat(delivery_date.split('T')[0])
        change_locked_order(self, order_id, lambda order: write_order(
            order, {'delivery_handing_date': handing_date}, {}, ShopUser.objects.system_user(), EXCHANGE.by))
        status = result.get('success', None)
        return '{}: {}'.format(order_id, status)
    except HTTPError as e:
        content = e.read()
        error = content.decode('utf-8')
        logger.error(error)
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes
