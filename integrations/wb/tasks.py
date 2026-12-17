"""
Wildberries FBS orders and stocks, all by polling.

get_new_orders registers the new orders. An order for another warehouse of the account than the integration's
warehouse_id is registered as delivered to the store, with the warehouse's name in manager_comment;
get_detached_orders picks up such orders of the last 30 minutes. get_order_statuses brings the statuses of open
orders, see WB_CANCELLATIONS and WB_DELIVERY_STATUSES. Orders are registered and changed by EXCHANGE, as those of
the other marketplaces are (integrations/orders.py).

Stocks are sent by chrtID, the id of a size of a product card, looked up by the product's GTIN and kept in
ProductIntegration.meta.
A product that Wildberries doesn't know loses its integration, and the managers get an SMS about it. A product taken
out of the integration has its stock there zeroed by zero_out_stocks, see signals.py.
"""
import json
import logging
from datetime import datetime
from functools import partial
from itertools import batched
from time import sleep
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from django.views.decorators.debug import sensitive_variables

from celery import shared_task

from integrations.orders import RETRYABLE_ERRORS, OrderExchange, advance, cancellation, find_product
from shop.health import IntegrationFailure, monitor, read_body, retryable
from shop.models import Integration, Order, Product, ProductIntegration, StaffNotification
from shop.models.integration import manager_phones
from shop.tasks.user_interaction import send_message


logger = logging.getLogger('wb')

EXCHANGE = OrderExchange('Wildberries', 'Wildberries', user_phone='0003', logger='wb')

# The statuses of an assembly task (сборочное задание, an order) that change the order: wbStatus, Wildberries' own,
# takes precedence over supplierStatus, the seller's. The others leave it as it is: supplierStatus new (a new
# assembly task), confirm (being assembled), complete (in delivery), receive (received by the customer, wbgo) and
# reject (refused on receipt, wbgo); wbStatus waiting (in progress), sorted and postponed_delivery (courier delivery
# postponed).
WB_CANCELLATIONS = {
    'cancel': 'Wildberries: заказ отменён продавцом',                               # supplierStatus
    'canceled': 'Wildberries: сборочное задание отменено',
    'canceled_by_client': 'Wildberries: покупатель отказался от заказа при получении',
    'declined_by_client': 'Wildberries: покупатель отменил заказ в первый час',     # before assembly
    'defect': 'Wildberries: сборочное задание отменено из-за брака',
}
WB_DELIVERY_STATUSES = {
    'ready_for_pickup': Order.STATUS_DELIVERED_STORE,  # arrived at the pickup point
    'sold': Order.STATUS_DONE,                         # received by the buyer
}
STATUS_REQUEST_LIMIT = 1000  # ids in a request of the statuses


class TaskFailure(IntegrationFailure):
    """ Wildberries' error reply; reply is its JSON """
    reply = None


class ApiUnavailable(IntegrationFailure, OSError):
    """
    An error reply that may go well later (health.retryable()), or one that isn't Wildberries' JSON, such as a proxy's
    502: an OSError, which the tasks retry
    """


WB_MARKETPLACE = 'https://marketplace-api.wildberries.ru'
WB_CONTENT = 'https://content-api.wildberries.ru'


@sensitive_variables()
def _wb_request(integration, method, url, data=None):
    """ The JSON of Wildberries' reply, None for an empty one """
    headers = {'Authorization': integration.settings.get('api_key', '')}
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json; charset=utf-8'
        body = json.dumps(data).encode('utf-8')
    request = Request(url, body, headers, method=method)
    logger.info('<<< ' + request.full_url)
    if body is not None:
        logger.info(body)
    try:
        with urlopen(request, timeout=30) as response:
            content = response.read()
    except HTTPError as e:
        text = read_body(e)
        try:
            error = json.loads(text)
        except ValueError:
            raise ApiUnavailable(f'Ошибка взаимодействия с Wildberries (HTTP {e.code})', status=e.code, body=text) from e
        logger.error(error)
        message = error.get('detail') if isinstance(error, dict) else None
        if retryable(e.code):
            raise ApiUnavailable(message or f'Wildberries временно недоступен (HTTP {e.code})', status=e.code, body=text) from e
        failure = TaskFailure(message or 'Неизвестная ошибка взаимодействия с Wildberries!', status=e.code, body=text)
        failure.reply = error
        raise failure from e
    return json.loads(content.decode('utf-8')) if content else None


def get_warehouses(integration):
    result = _wb_request(integration, 'GET', f'{WB_MARKETPLACE}/api/v3/warehouses')
    logger.debug(result)
    return {warehouse['id']: warehouse['name'] for warehouse in result}


# An order of the lists, as 2023-10-13: {'id': 1119437040, 'warehouseId': 825523, 'skus': ['4650254750105'],
# 'article': 'ЦБ-0232800', 'nmId': 181465736, 'chrtId': 299656738, 'createdAt': '2023-10-13T06:35:01Z',
# 'offices': ['Москва_Север'], 'deliveryType': 'fbs', 'price': 53900, 'currencyCode': 643, 'cargoType': 1, ...}
def _order_lines(integration, wb_order):
    """ The basket's line of the order, one item, which any of its barcodes (skus) finds, and the barcodes found not """
    products = {}
    unresolved = []
    for sku in wb_order.get('skus', []):
        product = find_product(integration, gtin=sku) or find_product(integration, gtins__contains=[sku])
        if product is None:
            unresolved.append(sku)
        else:
            products.setdefault(product, (1, 0))
    return products, unresolved


def _register_order(integration, wb_order, **fields):
    """ Registers the order unless it has been, see OrderExchange.register(); returns whether it did """
    order_id = wb_order.get('id')
    if not order_id:
        return False
    order = EXCHANGE.register(integration, order_id, partial(_order_lines, integration, wb_order),
                              comment=wb_order.get('comment') or '', **fields)
    return order is not None


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def get_integration_new_orders(self, account, target_site_id=None):
    integration = Integration.get_for_utm_source(account, target_site_id)
    warehouse_id = integration.settings.get('warehouse_id', '')

    with monitor(integration, self.name):
        warehouses = get_warehouses(integration)
        result = _wb_request(integration, 'GET', f'{WB_MARKETPLACE}/api/v3/orders/new')
        logger.debug(result)
        num = 0
        for wb_order in result.get('orders', []):
            logger.debug(wb_order)
            order_warehouse = wb_order.get('warehouseId', 0)
            if order_warehouse == warehouse_id:
                fields = {'status': Order.STATUS_NEW}
            else:
                fields = {'status': Order.STATUS_DELIVERED_STORE, 'manager_comment': warehouses.get(order_warehouse) or ''}
            num += _register_order(integration, wb_order, **fields)
        return num


@shared_task
def get_new_orders():
    total = 0
    for integration in Integration.objects.filter(source_site__domain='wildberries.ru', enabled=True, uses_api=True):
        get_integration_new_orders.s(integration.utm_source, target_site_id=integration.target_site_id).apply_async()
        total += 1
    return total


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def get_integration_detached_orders(self, account, target_site_id=None):
    integration = Integration.get_for_utm_source(account, target_site_id)
    warehouse_id = integration.settings.get('warehouse_id', '')

    with monitor(integration, self.name):
        warehouses = get_warehouses(integration)
        if not any(key != warehouse_id for key in warehouses):
            return 0

        date_from = int(datetime.now().timestamp()) - 30 * 60  # last 30 minutes
        result = _wb_request(integration, 'GET', f'{WB_MARKETPLACE}/api/v3/orders?limit=1000&next=0&dateFrom={date_from}')
        logger.debug(result)
        num = 0
        for wb_order in result.get('orders', []):
            logger.debug(wb_order)
            order_warehouse = wb_order.get('warehouseId', 0)
            if not order_warehouse or order_warehouse == warehouse_id:
                continue
            num += _register_order(integration, wb_order, status=Order.STATUS_DELIVERED_STORE,
                                   manager_comment=warehouses.get(order_warehouse) or '')
        return num


@shared_task
def get_detached_orders():
    total = 0
    for integration in Integration.objects.filter(source_site__domain='wildberries.ru', enabled=True, uses_api=True):
        get_integration_detached_orders.s(integration.utm_source, target_site_id=integration.target_site_id).apply_async()
        total += 1
    return total


def _status_changes(order, wb_order):
    """ What the statuses of the assembly task change in the order, see WB_CANCELLATIONS """
    for status in (wb_order.get('wbStatus'), wb_order.get('supplierStatus')):
        if status in WB_CANCELLATIONS:
            return cancellation(order, WB_CANCELLATIONS[status])
        if status in WB_DELIVERY_STATUSES:
            return advance(order, WB_DELIVERY_STATUSES[status]), {}
    return {}, {}


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def get_integration_order_statuses(self, account, target_site_id=None):
    integration = Integration.get_for_utm_source(account, target_site_id)
    order_ids = EXCHANGE.open_ids(integration)
    if not order_ids:
        return 0

    with monitor(integration, self.name):
        num = 0
        for chunk in batched(order_ids, STATUS_REQUEST_LIMIT):
            result = _wb_request(integration, 'POST', f'{WB_MARKETPLACE}/api/v3/orders/status', {'orders': list(chunk)})
            logger.debug(result)
            for wb_order in result.get('orders', []):
                num += EXCHANGE.sync(integration, wb_order.get('id', 0), partial(_status_changes, wb_order=wb_order))
        return num


@shared_task
def get_order_statuses():
    total = 0
    for integration in Integration.objects.filter(source_site__domain='wildberries.ru', enabled=True, uses_api=True):
        get_integration_order_statuses.s(integration.utm_source, target_site_id=integration.target_site_id).apply_async()
        total += 1
    return total


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, rate_limit='1/s', retry_backoff=300, retry_jitter=False)
def notify_product_stocks(self, products, account, zero_out=False, target_site_id=None):
    integration = Integration.get_for_utm_source(account, target_site_id)
    with monitor(integration, self.name):
        return _notify_product_stocks(integration, products, zero_out)


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, rate_limit='1/s', retry_backoff=300, retry_jitter=False)
def zero_out_stocks(self, chrt_ids, account, target_site_id=None):
    """
    Zeroes the stock of the sizes (chrtID) at the integration's warehouse: those of products taken out of it, whose
    links that kept their chrtID are gone. A size Wildberries doesn't know has none to zero.
    """
    integration = Integration.get_for_utm_source(account, target_site_id)
    warehouse_id = integration.settings.get('warehouse_id')
    with monitor(integration, self.name):
        try:
            _wb_request(integration, 'PUT', f'{WB_MARKETPLACE}/api/v3/stocks/{warehouse_id}',
                        {'stocks': [{'chrtId': chrt_id, 'amount': 0} for chrt_id in chrt_ids]})
        except TaskFailure as e:
            if not (isinstance(e.reply, list) and e.reply and all(error.get('code') == 'NotFound' for error in e.reply)):
                raise
            logger.info('Wildberries knows none of the sizes %s of integration %s', chrt_ids, integration.pk)
    return True


def _notify_managers(integration, text):
    """ Texts the managers of the integration's site and of the integration, unless StaffNotification says otherwise """
    if StaffNotification.enabled(StaffNotification.MARKETPLACE, StaffNotification.SMS):
        for phone in manager_phones(integration.source_site, integration):
            send_message.s(phone, text).apply_async()


def _notify_product_stocks(integration, products, zero_out):
    products = Product.objects.filter(pk__in=products)
    product_integrations = {}
    chrtIDs = {}

    for product in products:
        product_integration = ProductIntegration.objects.order_by().filter(product=product, integration=integration).first()
        if product_integration is None:
            continue  # taken out of the integration since; zero_out_stocks zeroes its stock there
        product_integrations[product.pk] = product_integration
        if product_integration.meta is None or product_integration.meta.get('chrtID', None) is None:
            if not product.gtin:
                product_integration.delete()
                _notify_managers(integration, f'У товара {product.code} отключена интеграция "{integration.utm_source}" (отсутствует штрих-код)')
                continue
            data = {'settings': {'filter': {'textSearch': product.gtin, 'withPhoto': -1}}}
            try:
                sleep(10)
                result = _wb_request(integration, 'POST', f'{WB_CONTENT}/content/v2/get/cards/list', data)
                for card in result.get('cards', []):
                    for size in card.get('sizes', []):
                        if product.gtin in size.get('skus', []):
                            product_integration.meta = {'chrtID': size.get('chrtID')}
                            product_integration.save()
                if product_integration.meta is None or product_integration.meta.get('chrtID', None) is None:
                    product_integration.delete()
                    _notify_managers(integration, f'У товара {product.code} отключена интеграция "{integration.utm_source}" (не найден штрих-код)')
                    continue
            except ApiUnavailable as e:
                if e.status == 429:
                    return False  # the products keep notify_stock for the next run
                raise
            except TaskFailure as e:
                if e.status in (401, 403):
                    raise  # a key without the Content scope: the integration's failure, not the product's
                continue  # the product keeps notify_stock for the next run
        chrtIDs[product.gtin] = product_integration.meta.get('chrtID')

    warehouseId = integration.settings.get('warehouse_id', '')

    stocks = []
    notified_products = []

    products = [product for product in products if product.gtin in chrtIDs]
    counted = {} if zero_out else Product.get_stocks([product.pk for product in products], integration=integration)
    for product in products:
        if zero_out:
            amount = 0
        else:
            amount = max(0, min(20, int(counted[product.pk])))
        stocks.append({
            'chrtId': chrtIDs[product.gtin],
            'amount': amount
        })
        notified_products.append(product)

    if len(stocks) == 0:
        return False

    try:
        _wb_request(integration, 'PUT', f'{WB_MARKETPLACE}/api/v3/stocks/{warehouseId}', {'stocks': stocks})
    except TaskFailure as e:
        error = e.reply
        if not isinstance(error, list):
            raise
        first_error = error[0] if error else {}
        if 'data' in first_error:
            for item in first_error['data']:
                if item.get('code') == 'NotFound' and 'sku' in item:
                    sku = item.get('sku')
                    ProductIntegration.objects.filter(product__gtin=sku, integration=integration).delete()
                    # {'data': [{'sku': '374318830018', 'chrtId': 0, 'amount': 4}], 'code': 'NotFound', 'message': 'Not found'}
                    _notify_managers(integration, f'У товара с штрих-кодом {sku} отключена интеграция WB')
        return True
    for product in notified_products:
        product_integration = product_integrations[product.pk]
        product_integration.notify_stock = False
        product_integration.save()
    return True


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def notify_marked_stocks(self):
    total = 0
    for integration in Integration.objects.filter(source_site__domain='wildberries.ru', enabled=True, uses_api=True):
        if integration.settings.get('warehouse_id', 0) == 0:
            continue

        products = ProductIntegration.objects.order_by().filter(integration=integration, notify_stock=True)
        products = list(products.values_list('product_id', flat=True).distinct())
        if products:
            countdown = 0
            for chunk in batched(products, 20):
                notify_product_stocks.s(chunk, integration.utm_source, target_site_id=integration.target_site_id).apply_async(countdown=countdown)
                countdown += 20
        total += len(products)
    return total


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False)
def notify_integration_stocks(self):
    total = 0
    for integration in Integration.objects.filter(source_site__domain='wildberries.ru', enabled=True, uses_api=True):
        if integration.settings.get('warehouse_id', 0) == 0:
            continue

        products = Product.objects.order_by().filter(integration=integration).exclude(gtin__exact='')

        if integration.output_available:
            products = integration.available(products)

        products = list(products.values_list('id', flat=True).distinct())

        countdown = 0
        for chunk in batched(products, 20):
            notify_product_stocks.s(chunk, integration.utm_source, target_site_id=integration.target_site_id).apply_async(countdown=countdown)
            countdown += 60

        total += len(products)

    return total
