"""
Status changes of SberMegaMarket orders reported to its API, see signals.py. A call that the API refuses puts
the order into the problem status with the error added to delivery_info (through update_order(), which waits for
the admin's lock on the order), and is retried every 10 minutes.
"""
import json
import logging
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import django.db

from django.conf import settings
from django.utils import timezone

from celery import shared_task

from integrations import former_names, forward_former_names

from shop.models import Order
from shop.tasks.workflow import update_order


logger = logging.getLogger('sber')

SBER_MARKET = getattr(settings, 'SBER_MARKET', {})


class TaskFailure(Exception):
    pass


@shared_task(bind=True, autoretry_for=(OSError, django.db.Error, json.decoder.JSONDecodeError), retry_backoff=3, retry_jitter=False)
def confirm_sber_order(self, order_id):
    order = Order.objects.get(id=order_id)
    sber_order = order.delivery_tracking_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    items = []
    for item in order.items.all():
        items.append({
            'itemIndex': item.meta.get('itemIndex'),
            'offerId': item.product.id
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
    sber_order = order.delivery_tracking_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    items = []
    for item in order.items.all():
        items.append({
            'itemIndex': item.meta.get('itemIndex'),
            'offerId': item.product.id
        })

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
    sber_order = order.delivery_tracking_number
    if not sber_order:
        raise TaskFailure('Order {} does not have sber order number'.format(order_id))

    items = []
    count = 0
    for box in order.boxes.all():
        count += 1
        for item in order.items.filter(box=box):
            items.append({
                'itemIndex': item.meta.get('itemIndex'),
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
    sber_order = order.delivery_tracking_number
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
    sber_order = order.delivery_tracking_number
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
        if delivery_date:
            order.delivery_handing_date = datetime.strptime(delivery_date.split('T')[0], '%Y-%m-%d')
        else:
            raise self.retry(countdown=60 * 15, max_retries=6)  # 15 minutes
        order.save(update_fields=['delivery_handing_date'])
        status = result.get('success', None)
        return '{}: {}'.format(order_id, status)
    except HTTPError as e:
        content = e.read()
        error = content.decode('utf-8')
        logger.error(error)
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes


# The tasks' names from before the package moved into integrations/: the beat schedule and messages queued before the
# deploy name them so.
# TODO: remove once the beat schedule has the new names and nothing is left in the queues
FORMER_NAMES = former_names('sber.tasks', confirm_sber_order, reject_sber_order, notify_sber_order_packed,
                            notify_sber_order_shipped, get_sber_order_details)
forward_former_names(FORMER_NAMES)
