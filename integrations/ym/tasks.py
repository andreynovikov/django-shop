"""
Yandex.Market FBS orders and stocks.

get_orders polls every Market integration that uses the API: it syncs the open orders and registers the orders
that wait for packing (PROCESSING/STARTED). An integration with "notifications": true in its settings also takes
Market's notifications (views.notification), each of which syncs one order. Both hold the integration's ORDER_SYNC_LOCK.
When the admin marks an order collected, notify_order_status sends its boxes and READY_TO_SHIP; a failure
that a retry can't mend puts the order into the problem status with the reason in delivery_info.
The tasks record the health of their exchange with Market (shop/health.py). An order exchange fails when Market
has disabled the campaign's API (its apiAvailability), as the order list would only come back empty. Packing that
doesn't match Market's order (PackingFailure) is not a failed exchange: the order's problem status shows it to the managers.
Orders are registered and changed by EXCHANGE, as those of the other marketplaces are (integrations/orders.py).
"""
import json
import logging
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_UP
from functools import partial
from itertools import batched
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from django.utils.dateparse import parse_date, parse_time
from django.views.decorators.debug import sensitive_variables

from celery import shared_task

from integrations.orders import RETRYABLE_ERRORS, OrderExchange, advance, cancellation, find_product, positive_id
from sewingworld.lock import Lock

from shop.health import IntegrationFailure, monitor, read_body, retryable
from shop.models import Integration, Order, Product, ProductIntegration

logger = logging.getLogger('ym')

EXCHANGE = OrderExchange('Яндекс Маркет', 'Яндекс Маркетом', user_phone='0000', logger='ym')


class TaskFailure(IntegrationFailure):
    pass


class MarketUnavailable(IntegrationFailure, OSError):
    pass


class PackingFailure(TaskFailure):
    """ The order's packing doesn't match Market's order: for the managers to mend, while the exchange went well """


MARKET_URL = 'https://api.partner.market.yandex.ru'
STOCK_REQUEST_LIMIT = 2000  # SKUs in a request of the stocks, the schema's maxItems
ORDER_SYNC_LOCK = 'ym.get_integration_orders'
READY_TO_SHIP = ('PROCESSING', 'READY_TO_SHIP')
AWAITING_PACKING = ('PROCESSING', 'STARTED')
# Market delivers the orders, so they are never sent by us (Order.STATUS_SENT)
DELIVERY_STATUSES = {
    ('PICKUP', None): Order.STATUS_DELIVERED,
    ('DELIVERED', None): Order.STATUS_DONE,
}
EARLY_CANCELLATIONS = {
    'REPLACING_ORDER', 'RESERVATION_EXPIRED', 'USER_CHANGED_MIND', 'USER_NOT_PAID', 'USER_REFUSED_DELIVERY',
    'USER_UNREACHABLE', 'USER_BOUGHT_CHEAPER', 'BANK_REJECT_CREDIT_OFFER', 'USER_PLACED_OTHER_ORDER',
}

ORDER_SUBSTATUS = {
    'PROCESSING_EXPIRED': 'Магазин не обработал заказ в течение семи дней',
    'REPLACING_ORDER': 'Покупатель решил заменить товар другим по собственной инициативе',
    'RESERVATION_EXPIRED': 'Покупатель не завершил оформление зарезервированного заказа в течение 10 минут',
    'SHOP_FAILED': 'Магазин не может выполнить заказ',
    'USER_CHANGED_MIND': 'Покупатель отменил заказ по собственным причинам',
    'USER_NOT_PAID': 'Покупатель не оплатил заказ (для типа оплаты PREPAID) в течение двух часов',
    'USER_BOUGHT_CHEAPER': 'Покупатель нашёл товар дешевле',
    'USER_REFUSED_DELIVERY': 'Покупателя не устраивают условия доставки',
    'USER_REFUSED_PRODUCT': 'Покупателю не подошел товар',
    'USER_REFUSED_QUALITY': 'Покупателя не устраивает качество товара',
    'USER_UNREACHABLE': 'Не удалось связаться с покупателем',
    'BANK_REJECT_CREDIT_OFFER': 'Банк отклонил заявку на кредит',
    'USER_PLACED_OTHER_ORDER': 'Покупатель оформил другой заказ'
}


# Campaign's apiAvailability other than AVAILABLE
API_DISABLED_REASONS = {
    'DISABLED_BY_INACTIVITY': 'магазин не размещал товары на витрине больше 90 дней',
    'DISABLED_BY_NO_ACTIVE_CONTRACT': 'нет активного договора с Маркетом',
    'MANUALLY_DISABLED': 'интеграция выключена вручную',
    'DISABLED_BY_NO_PLACEMENT_TYPE': 'магазин не подключён к программе размещения',
}


@sensitive_variables()
def _market_request(integration, method, path, data=None, params=None):
    api_key = (integration.settings or {}).get('api_key')
    if not api_key:
        raise TaskFailure(f'У интеграции Яндекс Маркета {integration.pk} не указан API-ключ')

    url = MARKET_URL + path
    if params:
        url += '?' + urlencode(params)
    headers = {'Api-Key': api_key}
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(data).encode('utf-8')

    request = Request(url, body, headers, method=method)
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read(), parse_float=Decimal)
    except HTTPError as error:
        status = error.code
        body = read_body(error)
        error.close()
        logger.error('Yandex.Market %s %s failed with HTTP %s for integration %s: %s', method, path, status, integration.pk, body)
        # The message goes into orders' delivery_info, the reply's body only into the integration's health.
        # MarketUnavailable is an OSError, which the tasks retry; TaskFailure fails them.
        message = f'Яндекс Маркет вернул HTTP {status} для {method} {path}'
        if retryable(status):
            raise MarketUnavailable(message, status=status, body=body) from None
        raise TaskFailure(message, status=status, body=body) from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise MarketUnavailable(f'Yandex.Market {method} {path} returned invalid JSON') from None

    if not isinstance(result, dict):
        raise MarketUnavailable(f'Yandex.Market {method} {path} returned an invalid response')
    if result.get('status') == 'ERROR':
        body = json.dumps(result, ensure_ascii=False, default=str)
        raise TaskFailure(f'Яндекс Маркет отклонил запрос {method} {path}', body=body)
    return result


def _campaign_ids(integration):
    campaign_id = positive_id(integration.settings.get('ym_campaign'))
    if campaign_id is None:
        raise TaskFailure(f'У интеграции Яндекс Маркета {integration.pk} неверный идентификатор кампании')

    response = _market_request(integration, 'GET', f'/v2/campaigns/{campaign_id}')
    campaign = response.get('campaign')
    if isinstance(campaign, dict) and campaign.get('id') == campaign_id:
        business = campaign.get('business')
        if isinstance(business, dict) and (business_id := positive_id(business.get('id'))) is not None:
            _check_api_availability(campaign_id, campaign.get('apiAvailability'))
            return campaign_id, business_id
    raise MarketUnavailable(f'Yandex.Market returned invalid campaign details for {campaign_id}')


def _check_api_availability(campaign_id, availability):
    """
    Market blocks a campaign's methods when it disables its API, while the business-wide order list still answers,
    with no orders: the order exchanges would pass and see nothing. Not given, the API counts as available.
    """
    if availability in (None, 'AVAILABLE'):
        return
    reason = API_DISABLED_REASONS.get(availability, availability)
    raise TaskFailure(f'Яндекс Маркет отключил API кампании {campaign_id}: {reason}. '
                      'Доступ восстанавливается в кабинете продавца на Маркете')


def _market_orders(integration, campaign_id, business_id, filters):
    path = f'/v1/businesses/{business_id}/orders'
    data = {'campaignIds': [campaign_id], 'programTypes': ['FBS'], 'fake': False, **filters}
    params = {'limit': 50}
    seen_tokens = set()
    while True:
        result = _market_request(integration, 'POST', path, data, params)
        orders = result.get('orders')
        paging = result.get('paging') or {}
        if not isinstance(orders, list) or not isinstance(paging, dict):
            raise MarketUnavailable(f'Yandex.Market returned an invalid order page for campaign {campaign_id}')
        for order in orders:
            if (
                isinstance(order, dict) and order.get('campaignId') == campaign_id
                and order.get('programType', 'FBS') == 'FBS' and not order.get('fake', False)
                and positive_id(order.get('orderId')) is not None
            ):
                yield order

        token = paging.get('nextPageToken')
        if not token:
            return
        if not isinstance(token, str) or token in seen_tokens:
            raise MarketUnavailable(f'Yandex.Market returned an invalid page token for campaign {campaign_id}')
        seen_tokens.add(token)
        params['pageToken'] = token


def _market_order_status(data):
    return data.get('status'), data.get('substatus')


def _market_order_by_id(integration, campaign_id, business_id, order_id):
    return next(
        (order for order in _market_orders(integration, campaign_id, business_id, {'orderIds': [order_id]})
         if order['orderId'] == order_id),
        None,
    )


def _delivery_fields(data):
    delivery = data.get('delivery') or {}
    dates = delivery.get('dates') or {}
    shipment = delivery.get('shipment') or {}
    fields = {}
    for name, value, parse in (
        ('delivery_dispatch_date', shipment.get('shipmentDate'), parse_date),
        ('delivery_handing_date', dates.get('fromDate'), parse_date),
        ('delivery_time_from', dates.get('fromTime'), parse_time),
        ('delivery_time_till', dates.get('toTime'), parse_time),
    ):
        if value:
            try:
                parsed = parse(value)
            except (TypeError, ValueError):
                parsed = None
            if parsed is not None:
                fields[name] = parsed

    destination = delivery.get('pickup' if delivery.get('type') == 'PICKUP' else 'courier') or {}
    address_fields = destination.get('address') or {}
    region = destination.get('region')
    region_names = []
    while region:
        name = region.get('name')
        if name and name not in region_names:
            region_names.append(name)
            if region.get('type') == 'CITY':
                fields.setdefault('city', name[:255])
        region = region.get('parent')

    if address_fields.get('city'):
        fields['city'] = address_fields['city'][:255]
    if not region_names and fields.get('city'):
        region_names.append(fields['city'])
    if region_names:
        fields['address'] = ', '.join(region_names)[:255]
    return fields


def _is_prepaid(data):
    return data.get('paymentType') == 'PREPAID' and data.get('status') in ('PROCESSING', 'DELIVERY', 'PICKUP', 'DELIVERED')


def _item_discount(product, site, data):
    prices = data.get('prices')
    if not prices:
        return Decimal(0)
    amounts = [(prices.get(name) or {}).get('value') for name in ('payment', 'cashback', 'subsidy')]
    if all(amount is None for amount in amounts):
        return Decimal(0)
    unit_price = sum(Decimal(str(amount)) for amount in amounts if amount is not None) / data['count']
    precision = Decimal('0.01') if site.profile.wholesale else Decimal('1')
    list_price = product.site_price(site).quantize(precision, rounding=ROUND_UP)
    return max(Decimal(0), list_price - unit_price).quantize(Decimal('0.01'))


def _order_lines(integration, data):
    """ The basket's lines of Market's order, with its discounts, and the offers that no product was found for """
    lines = data.get('items') or []
    sku_counts = Counter(line.get('offerId') for line in lines)
    products = {}
    unresolved = []
    for line in lines:
        sku = line.get('offerId')
        quantity = line.get('count')
        product = None
        if sku and sku_counts[sku] == 1 and type(quantity) is int and 0 < quantity <= 32767:
            product = find_product(integration, article=sku)
        if product is None:
            unresolved.append(sku or 'без артикула')
            continue
        products[product] = (quantity, _item_discount(product, integration.source_site, line))
    return products, unresolved


@sensitive_variables()
def _import_order(integration, data):
    """ Registers Market's order unless it has been, see OrderExchange.register(); returns whether it did """
    order = EXCHANGE.register(integration, data['orderId'], partial(_order_lines, integration, data),
                              paid=_is_prepaid(data), comment=data.get('notes') or '', **_delivery_fields(data))
    return order is not None


def _order_changes(order, data):
    """
    What Market's order changes in the order. Managers may change the dispatch date in the admin: Market's date only
    fills a missing one. A cancellation for a reason in EARLY_CANCELLATIONS cancels a new order, for any other, such
    as SHOP_FAILED, makes it a problem; an order already in work gets an alert for the managers, once.
    """
    fields = _delivery_fields(data)
    if order.delivery_dispatch_date is not None:
        fields.pop('delivery_dispatch_date', None)
    if _is_prepaid(data):
        fields['paid'] = True

    status, substatus = _market_order_status(data)
    if status == 'CANCELLED':
        reason = ORDER_SUBSTATUS.get(substatus, 'Неизвестная причина отмены заказа')
        changes, append = cancellation(order, reason, Order.STATUS_CANCELED if substatus in EARLY_CANCELLATIONS else Order.STATUS_PROBLEM)
        return {**fields, **changes}, append
    next_status = DELIVERY_STATUSES.get((status, substatus)) or DELIVERY_STATUSES.get((status, None))
    return {**fields, **advance(order, next_status)}, {}


@sensitive_variables()
def _sync_order(integration, data):
    return EXCHANGE.sync(integration, data['orderId'], partial(_order_changes, data=data))


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=300)
@sensitive_variables()
def get_integration_orders(self, account, target_site_id=None):
    integration = Integration.get_for_utm_source(account, target_site_id)
    if not integration.enabled or not integration.uses_api or 'ym_campaign' not in (integration.settings or {}):
        return 0
    lock = Lock(ORDER_SYNC_LOCK, integration.pk)
    if not lock.locked:
        return 0
    try:
        with monitor(integration, self.name):
            campaign_id, business_id = _campaign_ids(integration)
            changed = 0
            for order_ids in batched(EXCHANGE.open_ids(integration), 50):
                requested = set(order_ids)
                for order in _market_orders(integration, campaign_id, business_id, {'orderIds': list(order_ids)}):
                    if order['orderId'] in requested:
                        changed += _sync_order(integration, order)

            status, substatus = AWAITING_PACKING
            filters = {'statuses': [status], 'substatuses': [substatus]}
            for order in _market_orders(integration, campaign_id, business_id, filters):
                if _market_order_status(order) == AWAITING_PACKING:
                    changed += _import_order(integration, order)
            return changed
    finally:
        lock.release()


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=300)
@sensitive_variables()
def sync_integration_order(self, integration_id, campaign_id, order_id):
    integration = Integration.objects.filter(pk=integration_id, enabled=True, uses_api=True).first()
    market_settings = (integration.settings or {}) if integration else {}
    if market_settings.get('notifications') is not True or positive_id(market_settings.get('ym_campaign')) != campaign_id:
        return False

    # Polling and notifications must serialize imports and apply snapshots in fetch order.
    lock = Lock(ORDER_SYNC_LOCK, integration_id)
    if not lock.locked:
        raise MarketUnavailable(f'Yandex.Market order sync is already running for integration {integration_id}')
    try:
        with monitor(integration, self.name):
            _, business_id = _campaign_ids(integration)
            order = _market_order_by_id(integration, campaign_id, business_id, order_id)
            if order is None:
                return False
            if _market_order_status(order) == AWAITING_PACKING and _import_order(integration, order):
                return True
            return _sync_order(integration, order)
    finally:
        lock.release()


@shared_task
def get_orders():
    total = 0
    for integration in Integration.objects.filter(enabled=True, uses_api=True, settings__has_key='ym_campaign'):
        get_integration_orders.s(integration.utm_source, target_site_id=integration.target_site_id).apply_async()
        total += 1
    return total


def _box_layout(order, market_order):
    market_items = market_order.get('items') or []
    expected = {item['offerId']: item for item in market_items}
    if not expected or len(expected) != len(market_items):
        raise PackingFailure('Не удалось однозначно определить товары заказа Яндекс Маркета')

    boxes = {box_id: Counter() for box_id in order.boxes.values_list('id', flat=True)}
    packed = Counter()
    for item in order.items.select_related('product'):
        sku = item.product.article
        if item.box_id not in boxes or sku not in expected or item.quantity <= 0:
            raise PackingFailure('Комплектация коробок не совпадает с составом заказа Яндекс Маркета')
        boxes[item.box_id][sku] += item.quantity
        packed[sku] += item.quantity

    if packed != {sku: item['count'] for sku, item in expected.items()} or not all(boxes.values()):
        raise PackingFailure('Комплектация коробок не совпадает с количеством товаров заказа Яндекс Маркета')

    return [{'items': [{'id': expected[sku]['id'], 'fullCount': count} for sku, count in items.items()]}
            for items in boxes.values()]


def _box_contents(boxes):
    return [
        sorted((item['id'], item.get('fullCount', 0)) for item in box['items'])
        for box in boxes
    ]


def _packing_failure(order, message):
    """ The failure to send the order's packing: a collected order becomes a problem, with the message in delivery_info """
    if order.status not in (Order.STATUS_COLLECTED, Order.STATUS_SENT):
        return {}, {}
    fields = {'status': Order.STATUS_PROBLEM} if order.status == Order.STATUS_COLLECTED else {}
    append = {} if message in order.delivery_info.splitlines() else {'delivery_info': message}
    return fields, append


def _report_packing_failure(order_id, message):
    # at once: the page that marked the order collected may still hold it
    EXCHANGE.write(order_id, partial(_packing_failure, message=message))


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=300)
@sensitive_variables()
def notify_order_status(self, order_id, status, substatus):
    if (status, substatus) != READY_TO_SHIP:
        return None

    lock = Lock('ym.notify_order_status', order_id, wait=True)
    try:
        order = Order.objects.select_related('integration').get(pk=order_id)
        integration = order.integration
        if (order.status not in (Order.STATUS_COLLECTED, Order.STATUS_SENT)
                or not integration or not integration.enabled or not integration.uses_api
                or 'ym_campaign' not in (integration.settings or {})):
            return None

        try:
            market_id = positive_id(order.integration_number)
            if market_id is None:
                raise PackingFailure('В заказе не указан номер заказа Яндекс Маркета')
            with monitor(integration, self.name):
                try:
                    return _send_ready(integration, order, market_id, status, substatus)
                except PackingFailure as error:
                    packing = error  # Market answered: the exchange succeeded
            raise packing
        except TaskFailure as error:
            _report_packing_failure(order_id, str(error))
            raise
    finally:
        lock.release()


def _send_ready(integration, order, market_id, status, substatus):
    """ Sends the order's boxes, unless Market has them, and its status; None when Market's order doesn't wait """
    campaign_id, business_id = _campaign_ids(integration)
    market_order = _market_order_by_id(integration, campaign_id, business_id, market_id)
    if market_order is None or _market_order_status(market_order) != AWAITING_PACKING:
        return None

    boxes = _box_layout(order, market_order)
    path = f'/v2/campaigns/{campaign_id}/orders/{market_id}'
    existing_boxes = (market_order.get('delivery') or {}).get('boxesLayout') or []
    # A retry after sending the boxes can reuse their labels and any markings already on Market.
    if _box_contents(existing_boxes) != _box_contents(boxes):
        if any(item.get('instances') for box in existing_boxes for item in box['items']):
            raise PackingFailure('Измените комплектацию заказа с кодами маркировки в Яндекс Маркете')
        result = _market_request(integration, 'PUT', path + '/boxes', {'boxes': boxes, 'allowRemove': False})
        if result.get('status') != 'OK':
            raise MarketUnavailable(f'Yandex.Market returned an invalid box layout response for order {market_id}')
    result = _market_request(integration, 'PUT', path + '/status', {'order': {'status': status, 'substatus': substatus}})
    if _market_order_status(result.get('order') or {}) != READY_TO_SHIP:
        raise MarketUnavailable(f'Yandex.Market did not confirm ready-for-shipment status for order {market_id}')
    return f'{market_id}: {status} {substatus}'


def get_order_details(order_id):
    order = Order.objects.get(id=order_id)
    market_order = order.integration_number
    if not market_order:
        raise TaskFailure('Order {} does not have a Yandex.Market order number'.format(order_id))

    campaign_id = order.integration.settings.get('ym_campaign', '')
    api_key = order.integration.settings.get('api_key', '')

    url = 'https://api.partner.market.yandex.ru/v2/campaigns/{campaignId}/orders/{orderId}.json'.format(campaignId=campaign_id, orderId=market_order)
    headers = {
        'Api-Key': api_key,
    }
    request = Request(url, None, headers)
    logger.info('<<< ' + request.full_url)
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        logger.debug(result)
        return result.get('order', {})
    except HTTPError as e:
        content = e.read()
        error = json.loads(content.decode('utf-8'))
        logger.error(error)
        message = error.get('errors', [{}])[0].get('message', 'Неизвестная ошибка взаимодействия с Яндекс Маркетом')
        raise TaskFailure(message) from e


def get_labels_data(order_id):
    order = Order.objects.get(id=order_id)
    market_order = order.integration_number
    if not market_order:
        raise TaskFailure('Order {} does not have a Yandex.Market order number'.format(order_id))

    campaign_id = order.integration.settings.get('ym_campaign', '')
    api_key = order.integration.settings.get('api_key', '')

    url = 'https://api.partner.market.yandex.ru/v2/campaigns/{campaignId}/orders/{orderId}/delivery/labels/data.json'.format(campaignId=campaign_id, orderId=market_order)
    headers = {
        'Api-Key': api_key,
    }
    request = Request(url, None, headers)
    logger.info('<<< ' + request.full_url)
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        logger.debug(result)
        return result.get('result', {})
    except HTTPError as e:
        content = e.read()
        error = json.loads(content.decode('utf-8'))
        logger.error(error)
        message = error.get('errors', [{}])[0].get('message', 'Неизвестная ошибка взаимодействия с Яндекс Маркетом')
        raise TaskFailure(message) from e


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, rate_limit='1/s', retry_backoff=300, retry_jitter=False)
@sensitive_variables()
def notify_product_stocks(self, products, account, target_site_id=None):
    integration = Integration.get_for_utm_source(account, target_site_id)
    products = list(Product.objects.filter(pk__in=products))
    if not products:
        return None  # Market takes at least one

    counted = Product.get_stocks([product.pk for product in products], integration=integration)
    updated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    # At most 20 of a product
    skus = [
        {'sku': product.article, 'items': [{'count': max(0, min(20, int(counted[product.pk]))), 'updatedAt': updated_at}]}
        for product in products
    ]
    logger.info('Yandex.Market stocks of integration %s: %s', integration.pk, skus)
    with monitor(integration, self.name):
        campaign_id = positive_id((integration.settings or {}).get('ym_campaign'))
        if campaign_id is None:
            raise TaskFailure(f'У интеграции Яндекс Маркета {integration.pk} неверный идентификатор кампании')
        result = _market_request(integration, 'PUT', f'/v2/campaigns/{campaign_id}/offers/stocks', {'skus': skus})
    ProductIntegration.objects.filter(product__in=products, integration=integration).update(notify_stock=False)
    return result


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def notify_marked_stocks(self):
    total = 0
    for integration in Integration.objects.filter(settings__has_key='ym_campaign', enabled=True):
        products = ProductIntegration.objects.order_by().filter(integration=integration, notify_stock=True)
        products = list(products.values_list('product_id', flat=True).distinct())
        for chunk in batched(products, STOCK_REQUEST_LIMIT):
            notify_product_stocks.s(chunk, integration.utm_source, target_site_id=integration.target_site_id).apply_async()
        total += len(products)
    return total


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def notify_integration_stocks(self):
    """ Sends the stock of every product of the Market integrations, in chunks of 20 a minute apart """
    total = 0
    for integration in Integration.objects.filter(settings__has_key='ym_campaign', enabled=True):
        products = Product.objects.order_by().filter(integration=integration)

        if integration.output_available:
            products = integration.available(products)

        products = list(products.values_list('id', flat=True).distinct())

        countdown = 0
        for chunk in batched(products, 20):
            notify_product_stocks.s(chunk, integration.utm_source, target_site_id=integration.target_site_id).apply_async(countdown=countdown)
            countdown += 60

        total += len(products)
    return total
