"""
The storefronts' orders in Yandex Metrika's CRM data, so that its reports show what became of the orders that visits
made as staff move them through their statuses in the admin. The storefronts' pages report the orders placed
themselves, with Metrika's e-commerce.

A site takes part when its profile has a Metrika counter (SiteProfile.metrika_counter), the one its storefront's pages
carry. The checkout keeps the visitor's Metrika client id with the order as order.meta['clientID'] (checkout_fields()):
Metrika keeps it in its _ym_uid cookie of the storefront's domain, and the storefront's API proxy passes the browser's
cookies on. Orders without one aren't sent: those of marketplaces, store assistants' reservations, preorders, and
orders of visitors whose browser blocks Metrika.

shop/signals.py sends the buyer of a new order as a contact first, with the client ids of their orders on the site,
their email and phone (ym_upload_user); then the order on each change of its status, with its total (ym_upload_order).
Metrika ties an order to a visit only after its contact has been uploaded, and only within 21 days. It takes our
statuses as in progress, paid or cancelled by the schema that manage.py upload_ym_order_statuses sends to each counter
(upload_statuses()); a status missing from it, such as a new one, needs that command run again.

Failures show in the admin's health checks (shop/health.py). The token is that of a Yandex account with access to the
counters, YM_API_TOKEN in .env. API: https://yandex.ru/dev/metrika/ru/data-import/
"""
import json
import logging
import re
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import Error as DatabaseError
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from celery import shared_task

from sewingworld.models import SiteProfile
from shop.health import IntegrationFailure, monitor, read_body
from shop.models import Order, ShopUser

from .common import existing_order
from .user_interaction import usable_email

log = logging.getLogger('shop')

API = 'https://api-metrika.yandex.net/cdp/api/v1/counter'
TIMEOUT = 30
CLIENT_ID_COOKIE = '_ym_uid'
CLIENT_ID = re.compile(r'[1-9][0-9]{5,29}')
DATE_FORMAT = '%Y-%m-%d %H:%M:%S'  # in the counter's time zone, Moscow as ours
PAID_STATUSES = (Order.STATUS_DONE, Order.STATUS_FINISHED)
CANCELLED_STATUSES = (Order.STATUS_CANCELED, Order.STATUS_UNCLAIMED)
FINISHED_STATUSES = PAID_STATUSES + CANCELLED_STATUSES
RETRYABLE_ERRORS = (OSError, DatabaseError)  # HTTPError is an OSError, only 429 and 5xx get here, see send()


class MetrikaFailure(IntegrationFailure):
    pass


def checkout_fields(site, cookies):
    """ The order fields of a storefront's checkout for Metrika: the visitor's client id, when the site has a counter """
    profile = getattr(site, 'profile', None)
    client_id = cookies.get(CLIENT_ID_COOKIE, '')
    if profile is None or not profile.metrika_counter or not CLIENT_ID.fullmatch(client_id):
        return {}
    return {'meta': {'clientID': client_id}}


def counter_of(site_id):
    return SiteProfile.objects.filter(site_id=site_id).values_list('metrika_counter', flat=True).first()


def stamp(moment):
    return timezone.localtime(moment).strftime(DATE_FORMAT)


@sensitive_variables()
def send(counter, path, data, **params):
    """
    Posts the data to the counter's path of the API and returns its reply. Metrika's refusal raises MetrikaFailure
    with its message; a 429 or 5xx reply and network errors raise OSError, which the tasks retry.
    """
    if not settings.YM_API_TOKEN:
        raise MetrikaFailure('Не задан токен API Метрики (YM_API_TOKEN)')
    query = f'?{urlencode(params)}' if params else ''
    headers = {'Authorization': f'OAuth {settings.YM_API_TOKEN}', 'Content-Type': 'application/json; charset=utf-8'}
    request = Request(f'{API}/{counter}/{path}{query}', json.dumps(data).encode(), headers, method='POST')
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            reply = json.load(response)
    except HTTPError as error:
        if error.code == 429 or error.code >= 500:
            raise
        body = read_body(error)
        log.error('Metrika upload to %s of counter %s failed with HTTP %s: %s', path, counter, error.code, body)
        try:
            message = json.loads(body).get('message')
        except (ValueError, AttributeError):
            message = None
        raise MetrikaFailure(message or f'Метрика не приняла данные (HTTP {error.code})', status=error.code, body=body) from error
    uploading = reply.get('uploading') or {}
    if uploading.get('api_validation_status') == 'FAILED':
        raise MetrikaFailure('Метрика не приняла данные', body=json.dumps(reply, ensure_ascii=False))
    return reply


@shared_task(name='shop.tasks.ym_upload_user', bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=600, retry_jitter=False)
def ym_upload_user(self, user_id, order_id):
    """ The buyer of the order as a contact of the site's counter, with the client ids of their orders on the site """
    order = existing_order(order_id)
    if order is None:
        return
    counter = counter_of(order.site_id)
    if not counter:
        return
    user = ShopUser.objects.get(pk=user_id)
    client_ids = set(Order.objects.filter(user=user, site_id=order.site_id, meta__has_key='clientID').values_list('meta__clientID', flat=True))
    contact = {
        'uniq_id': str(user.pk),
        'create_date_time': stamp(user.date_joined),
        'update_date_time': stamp(timezone.now()),
        'client_ids': sorted(client_ids),
    }
    if user.name:
        contact['name'] = user.name
    email = usable_email(user.email)
    if email:
        contact['emails'] = [email.lower()]
    if re.fullmatch(r'\+7[0-9]{10}', user.phone):
        contact['phones'] = [user.phone[1:]]  # digits only, with the country code
    with monitor(None, self.name):
        send(counter, 'data/contacts/json', {'contacts': [contact]}, merge_mode='UPDATE')


@shared_task(name='shop.tasks.ym_upload_order', bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=600, retry_jitter=False)
def ym_upload_order(self, order_id, finished=False):
    """ The order, its total and status to the site's counter; finished tells that it has just been done or cancelled """
    order = existing_order(order_id)
    if order is None or not (order.meta or {}).get('clientID'):
        return
    counter = counter_of(order.site_id)
    if not counter:
        return
    now = timezone.now()
    row = {
        'id': str(order.pk),
        'client_uniq_id': str(order.user_id),
        'client_type': 'CONTACT',
        'create_date_time': stamp(order.created),
        'update_date_time': stamp(now),
        'order_status': str(order.status),
        'revenue': float(order.total),
        'currency': 'RUB',
    }
    if finished:
        row['finish_date_time'] = stamp(now)
    with monitor(None, self.name):
        send(counter, 'data/orders/json', {'orders': [row]}, merge_mode='UPDATE')


def upload_statuses(counter):
    """ Tells the counter what the order statuses are: in progress, paid or cancelled, see the module's description """
    statuses = []
    for status, label in Order.STATUS_CHOICES:
        kind = 'PAID' if status in PAID_STATUSES else 'CANCELLED' if status in CANCELLED_STATUSES else 'IN_PROGRESS'
        statuses.append({'id': str(status), 'humanized': str(label), 'type': kind})
    return send(counter, 'schema/order_statuses', {'order_statuses': statuses})
