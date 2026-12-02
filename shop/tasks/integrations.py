import base64
import csv
import hashlib
import io
import json
import logging
import re

from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from urllib.parse import quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from django.conf import settings
from django.db import Error as DatabaseError
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.debug import sensitive_variables

from celery import shared_task

from constance import config

from sewingworld.sms import send_sms
from sewingworld.templatetags.rupluralize import rupluralize

from shop.models import ShopUser, ShopUserManager, Currency, Order

from .common import SINGLE_DATE_FORMAT, existing_order
from .workflow import update_order


log = logging.getLogger('shop')


class DecimalEncoder(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, Decimal):
            return str(o)
        return super(DecimalEncoder, self).default(o)


@shared_task(name='shop.tasks.update_user_bonuses', bind=True, autoretry_for=(OSError, DatabaseError), retry_backoff=600, retry_jitter=False)
def update_user_bonuses(self):
    """
    Bonus balances of the customers from 1C's file on Yandex Disk, by phone (the card's barcode), creating accounts
    it lacks; those it doesn't list get none. Retired with the bonus program.
    """
    bonused_users = set(ShopUser.objects.filter(bonuses__gt=0).values_list('id', flat=True))
    filename = 'БонусныеБаллыИнфо.txt'  # БонусныеБаллыНаДР.txt
    url = 'https://cloud-api.yandex.net/v1/disk/resources?path={}'.format(quote('disk:/' + filename))
    headers = {
        'Authorization': 'OAuth {token}'.format(token=config.sw_bonuses_ydisk_token),
        'Content-Type': 'application/json; charset=utf-8'
    }
    request = Request(url, None, headers)
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        bonus_file = result.get('file', None)
        bonus_md5 = result.get('md5', None)
        if not bonus_file:
            log.error('No file')
            raise self.retry(countdown=3600, max_retries=4)  # 1 hour
        log.info('Getting file %s' % bonus_file)
        request = Request(bonus_file, None, headers)
        response = urlopen(request)
        result = response.read()
        md5 = hashlib.md5(result).hexdigest()
        if md5 != bonus_md5:
            log.error('MD5 checksums differ')
            raise self.retry(countdown=3600, max_retries=4)  # 1 hour
        num = 0
        records = csv.DictReader(io.StringIO(result.decode('windows-1251')), delimiter=';')
        log.info('Processing file')
        for line in records:
            try:
                if line['ШтрихКод'] and line['КоличествоБаллов']:
                    bonuses = float(line['КоличествоБаллов'].replace('\xA0', '').replace(' ', '').replace(',', '.'))
                    if bonuses < 0:
                        continue
                    user, created = ShopUser.objects.get_or_create(phone=ShopUserManager.normalize_phone(line['ШтрихКод']))
                    user.bonuses = int(bonuses)
                    if not created:
                        bonused_users.discard(user.id)
                    if line['КСписанию']:
                        expiring_bonuses = float(line['КСписанию'].replace('\xA0', '').replace(' ', '').replace(',', '.'))
                        user.expiring_bonuses = int(expiring_bonuses)
                        if line['ДатаСписания']:
                            expiration_date = datetime.strptime(line['ДатаСписания'], '%d.%m.%Y %H:%M:%S')
                            user.expiration_date = timezone.make_aware(expiration_date)
                    if not user.name:
                        name = line['ФИО']
                        if name and not name.startswith('Держатель карты'):
                            name = re.sub(r'[:,]?\s?(?:Штрихкод)?:?\s?\d+', '', name)
                            user.name = name.title()
                    user.save()
                    num = num + 1
            except ValueError:
                log.error("Wrong bonus number '%s' for '%s'" % (line['КоличествоБаллов'], line['ШтрихКод']))
        for user_id in bonused_users:
            user = ShopUser.objects.get(pk=user_id)
            user.bonuses = 0
            user.save()
            num = num + 1
        return num
    except HTTPError as e:
        content = e.read()
        error = json.loads(content.decode('utf-8'))
        message = error.get('message', 'Неизвестная ошибка взаимодействия с Яндекс.Диском')
        log.error(message)
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes
    return 0


@shared_task(name='shop.tasks.update_user_birthday_bonuses', bind=True, autoretry_for=(OSError, DatabaseError), retry_backoff=600, retry_jitter=False)
def update_user_birthday_bonuses(self):
    """ SMS about birthday bonuses to the phones in 1C's file on Yandex Disk. Retired with the bonus program. """
    # bonused_users = set(ShopUser.objects.filter(bonuses__gt=0).values_list('id', flat=True))
    filename = 'БонусныеБаллыНаДР.txt'
    url = 'https://cloud-api.yandex.net/v1/disk/resources?path={}'.format(quote('disk:/' + filename))
    headers = {
        'Authorization': 'OAuth {token}'.format(token=config.sw_bonuses_ydisk_token),
        'Content-Type': 'application/json; charset=utf-8'
    }
    request = Request(url, None, headers)
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        bonus_file = result.get('file', None)
        bonus_md5 = result.get('md5', None)
        if not bonus_file:
            log.error('No file')
            raise self.retry(countdown=3600, max_retries=4)  # 1 hour
        log.info('Getting file %s' % bonus_file)
        request = Request(bonus_file, None, headers)
        response = urlopen(request)
        result = response.read()
        md5 = hashlib.md5(result).hexdigest()
        if md5 != bonus_md5:
            log.error('MD5 checksums differ')
            raise self.retry(countdown=3600, max_retries=4)  # 1 hour
        num = 0
        one_week = timezone.now() + timedelta(days=7)
        expiration_date = date_format(one_week, format=SINGLE_DATE_FORMAT)
        records = csv.DictReader(io.StringIO(result.decode('windows-1251')), delimiter=';')
        log.info('Processing file')
        for line in records:
            try:
                if line['НомерТелефона'] and line['КоличествоБонусов']:
                    bonuses = int(float(line['КоличествоБонусов'].replace('\xA0', '').replace(' ', '').replace(',', '.')))
                    if bonuses < 0:
                        continue
                    text = "%d %s ко дню рождения до %s www.thsm.ru" % (
                        bonuses,
                        rupluralize(bonuses, "бонус,бонуса,бонусов"),
                        expiration_date
                    )
                    send_sms(ShopUserManager.normalize_phone(line['НомерТелефона']), text, True)
                    num = num + 1
            except ValueError:
                log.error("Wrong bonus number '%s' for '%s'" % (line['КоличествоБаллов'], line['НомерТелефона']))
        return num
    except HTTPError as e:
        content = e.read()
        error = json.loads(content.decode('utf-8'))
        message = error.get('message', 'Неизвестная ошибка взаимодействия с Яндекс.Диском')
        log.error(message)
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes
    return 0


@shared_task(name='shop.tasks.update_cbrf_currencies', bind=True, autoretry_for=(OSError, DatabaseError), retry_backoff=300, retry_jitter=False)
def update_cbrf_currencies(self):
    """ Sets the Central Bank's dollar rate on currency 998; saving it converts the prices of its products again """
    url = 'https://www.cbr-xml-daily.ru/daily_json.js'
    request = Request(url)
    response = urlopen(request)
    result = json.loads(response.read().decode('utf-8'))
    rate = result.get('Valute', {}).get('USD', {}).get('Value', None)
    if rate:
        usd_cbrf = Currency.objects.get(code=998)
        usd_cbrf.rate = rate
        usd_cbrf.save()
    else:
        raise self.retry(countdown=3600, max_retries=4)  # 1 hour
    return rate


@shared_task(name='shop.tasks.create_modulpos_order', bind=True, autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=60, retry_jitter=False)
def create_modulpos_order(self, order_id):
    """
    Puts the order on the ModulPOS terminal of its courier and keeps the document id in hidden_tracking_number.
    An error other than a document that exists already makes the order a problem, the error in its comment.
    """
    order = Order.objects.get(id=order_id)
    if not order.courier:
        return 'Отсутствует привязка курьера'
    if not order.courier.pos_terminal:
        return 'Отсутствует привязка кассы к курьеру'
    items = []
    for item in order.items.all():
        items.append({
            'name': item.product.title,
            'measure': 'pcs',
            'inventoryType': 'INVENTORY',
            'quantity': item.quantity,
            'price': item.cost
        })
    if order.delivery_price > 0:
        items.append({
            'name': "Доставка",
            'measure': 'other',
            'inventoryType': 'SERVICE',
            'quantity': 1,
            'price': str(order.delivery_price.quantize(Decimal('1'), rounding=ROUND_HALF_EVEN))
        })
    data = {
        'documentNumber': str(order.id),
        'documentType': 'SALE',
        'documentDateTime': timezone.localtime(order.created).strftime('%Y-%m-%dT%H:%M:%S%z'),
        'customerContact': str(order.user.phone),
        'clientInformation': {
            'name': order.user.get_short_name()
        },
        'prepaid': order.paid,
        'inventPositions': items
    }
    data_encoded = json.dumps(data, cls=DecimalEncoder).encode('utf-8')

    pos_terminal = order.courier.pos_terminal
    seller = pos_terminal.seller
    url = 'https://service.modulpos.ru/api/v2/retail-point/{}/order'.format(pos_terminal.id)
    headers = {
        'Authorization': 'Basic {token}'.format(token=base64.standard_b64encode('{}:{}'.format(seller.modulkassa_login, seller.modulkassa_password).encode('utf-8')).decode('utf-8')),
        'Content-Type': 'application/json; charset=utf-8'
    }
    request = Request(url, data_encoded, headers, method='POST')
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        order_id = result.get('id', '')
        update_order.delay(order.pk, {'hidden_tracking_number': order_id})
        return order_id
    except HTTPError as e:
        content = e.read()
        error = json.loads(content.decode('utf-8'))
        """
        {
            'errors': [
                {
                    'defaultMessage': 'Переданное значение не соответствует допустимому формату',
                    'rejectedValue': '+375298882111',
                    'code': 'Contact',
                    'objectName': 'orderDto',
                    'field': 'customerContact'
                }
            ],
            'status': 400,
            'error': 'Bad Request',
            'path': '/v2/retail-point/c3b58ef5-5d26-482f-8f25-b92c33302e1f/order',
            'message': "Validation failed for object='orderDto'. Error count: 1",
            'timestamp': '2022-03-04T11:25:22+00:00'
        }
        """
        log.error(error)
        message = error.get('message', 'Неизвестная ошибка взаимодействия с МодульКасса')
        update = {}
        if message != 'object-already-exists':
            update['status'] = Order.STATUS_PROBLEM
        update_order.delay(order.pk, update, append={'manager_comment': message})
        if message == 'object-already-exists':
            return message
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes


MODULPOS_API = 'https://service.modulpos.ru/api'
# ModulPOS's answer to the removal of an order that its terminal doesn't have
MODULPOS_NOT_FOUND = 'order-not-found'


class ModulPOSError(Exception):
    """ An error answer of ModulPOS: its HTTP status and message """
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


@sensitive_variables()
def modulpos_request(pos_terminal, method, path):
    """
    Sends a request to ModulPOS's API, path under MODULPOS_API, with the credentials of the terminal's seller, and
    returns the JSON answer, None for an empty one. An error answer raises ModulPOSError.
    """
    seller = pos_terminal.seller
    token = base64.standard_b64encode(f'{seller.modulkassa_login}:{seller.modulkassa_password}'.encode('utf-8')).decode('utf-8')
    headers = {'Authorization': f'Basic {token}', 'Content-Type': 'application/json; charset=utf-8'}
    try:
        content = urlopen(Request(f'{MODULPOS_API}/{path}', None, headers, method=method)).read()
    except HTTPError as e:
        try:
            answer = json.loads(e.read().decode('utf-8'))
        except ValueError:
            answer = None
        message = answer.get('message') if isinstance(answer, dict) else None
        raise ModulPOSError(e.code, message or 'Неизвестная ошибка взаимодействия с МодульКасса') from e
    return json.loads(content.decode('utf-8')) if content else None


def remove_modulpos_order(order):
    """
    Takes the order off its courier's ModulPOS terminal and forgets its document id, keeping the fiscal receipt of a
    sale made on it in the order's meta (the admin links to it). An order that the terminal no longer has is forgotten
    as well. Returns whether the terminal had it; another error answer raises ModulPOSError.
    """
    pos_terminal = order.courier.pos_terminal
    document_id = order.hidden_tracking_number
    answer = modulpos_request(pos_terminal, 'GET', f'v1/retail-point/{pos_terminal.id}/cashdocs?count=1&q=linkedDocId=={document_id}')
    log.debug(answer)
    # No cash document when nothing was sold on the terminal: the order is taken off it all the same
    cashdocs = answer.get('data') or [{}]
    fiscal_info = cashdocs[0].get('fiscalInfo')
    if fiscal_info:
        update_order.delay(order.pk, {'meta': {'fiscalInfo': fiscal_info}})
    try:
        modulpos_request(pos_terminal, 'DELETE', f'v2/retail-point/{pos_terminal.id}/order/{document_id}')
        found = True
    except ModulPOSError as e:
        if e.message != MODULPOS_NOT_FOUND:
            raise
        found = False
    update_order.delay(order.pk, {'hidden_tracking_number': ''})
    return found


@shared_task(name='shop.tasks.delete_modulpos_order', bind=True, autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=60, retry_jitter=False)
def delete_modulpos_order(self, order_id):
    """
    Takes the order off its courier's ModulPOS terminal, see remove_modulpos_order(). An error makes the order a
    problem, the error in its comment.
    """
    order = Order.objects.get(id=order_id)
    if not order.courier:
        return 'Отсутствует привязка курьера'
    if not order.courier.pos_terminal:
        return 'Отсутствует привязка кассы к курьеру'
    if not order.hidden_tracking_number:
        return 'Отсутствует ID документа в кассе'
    try:
        remove_modulpos_order(order)
    except ModulPOSError as e:
        update_order.delay(order.pk, {'status': Order.STATUS_PROBLEM}, append={'manager_comment': e.message})
        raise self.retry(countdown=60 * 10, max_retries=12, exc=e)  # 10 minutes
    return order.hidden_tracking_number


@shared_task(name='shop.tasks.ym_upload_user', autoretry_for=(OSError, DatabaseError), retry_backoff=600, retry_jitter=False)
def ym_upload_user(user_id, order_id):
    """ The buyer as a contact of Yandex Metrika's CDP, with the Metrika client ids (clientID) of their orders """
    order = existing_order(order_id)
    if order is None:
        return
    user = ShopUser.objects.get(pk=user_id)
    metas = Order.objects.filter(user=user, meta__has_key='clientID').values_list('meta', flat=True).exclude(id=order_id)
    client_ids = {order.meta['clientID']}
    for meta in metas:
        client_ids.add(meta['clientID'])
    data = {
        "contacts": [
            {
                "uniq_id": str(user.id),
                "name": user.name,
                "create_date_time": timezone.localtime(user.date_joined).strftime('%Y-%m-%d %H:%M:%S'),
                "update_date_time": timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S'),
                "client_ids": list(client_ids),
                "emails": [user.email],
                "phones": [user.phone]
            }
        ]
    }
    data_encoded = json.dumps(data).encode('utf-8')
    mode = 'UPDATE'
    url = 'https://api-metrika.yandex.net/cdp/api/v1/counter/{counterId}/data/contacts?merge_mode={mode}'.format(counterId=settings.YM_COUNTER_ID, mode=mode)
    headers = {
        'Authorization': 'OAuth {oauth_token}'.format(oauth_token=settings.YM_API_TOKEN),
        'Content-Type': 'application/json; charset=utf-8'
    }
    request = Request(url, data_encoded, headers, method='POST')
    log.info('<<< ' + request.full_url)
    log.info(data_encoded)
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        log.info(str(result))
    except HTTPError as e:
        content = e.read().decode('utf-8')
        log.error(content)


@shared_task(name='shop.tasks.ym_upload_order', autoretry_for=(OSError, DatabaseError), retry_backoff=600, retry_jitter=False)
def ym_upload_order(order_id):
    """ The order and its status to Yandex Metrika's CDP; upload_ym_order_statuses tells it what the statuses mean """
    order = existing_order(order_id)
    if order is None:
        return
    data = {
        "orders": [
            {
                "id": str(order.id),
                "client_uniq_id": str(order.user.id),
                "client_type": "CONTACT",
                "revenue": order.total,
                "order_status": str(order.status),
                "create_date_time": timezone.localtime(order.created).strftime('%Y-%m-%d %H:%M:%S'),
                "update_date_time": timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S')
            }
        ]
    }
    if order.status in (Order.STATUS_DONE, Order.STATUS_FINISHED, Order.STATUS_CANCELED, Order.STATUS_UNCLAIMED):
        data["orders"][0]["finish_date_time"] = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S')

    data_encoded = json.dumps(data, cls=DecimalEncoder).encode('utf-8')
    mode = 'APPEND' if order.status == Order.STATUS_NEW else 'UPDATE'
    url = 'https://api-metrika.yandex.net/cdp/api/v1/counter/{counterId}/data/orders?merge_mode={mode}'.format(counterId=settings.YM_COUNTER_ID, mode=mode)
    headers = {
        'Authorization': 'OAuth {oauth_token}'.format(oauth_token=settings.YM_API_TOKEN),
        'Content-Type': 'application/json; charset=utf-8'
    }
    request = Request(url, data_encoded, headers, method='POST')
    log.info('<<< ' + request.full_url)
    log.info(data_encoded)
    try:
        response = urlopen(request)
        result = json.loads(response.read().decode('utf-8'))
        log.info(str(result))
    except HTTPError as e:
        content = e.read().decode('utf-8')
        log.error(content)
