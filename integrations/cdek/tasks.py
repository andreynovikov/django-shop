"""
The CDEK tasks, see the package's description. They run on the integrations queue (CELERY_TASK_ROUTES), record their
exchange in the health of shop/health.py, and retry what the network or CDEK may mend.
"""
import logging
from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.sites.models import Site
from django.db import transaction
from django.utils import timezone

from celery import shared_task

from integrations.orders import RETRYABLE_ERRORS
from shop import order_lock
from shop.health import IntegrationFailure, monitor
from shop.models import CdekAccount, Order, Shipment
from shop.tasks.workflow import update_order, with_alert

from .client import CdekError, reply_errors, request
from .tracking import FINAL, sync

logger = logging.getLogger('cdek')

# The address that CDEK posts the statuses of an account's orders to, with the account's token, see views.webhook()
WEBHOOK_PATH = '/integrations/cdek/webhook/'
WEBHOOK_TYPE = 'ORDER_STATUS'
# How long a registered shipment is polled at most, so that one CDEK never finishes doesn't stay polled; CDEK keeps
# its orders for a year
POLLED_FOR = timedelta(days=120)


def parse_uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def entity_of(reply):
    """ The CDEK order of a reply to the orders' GET; a reply without one raises CdekError with its errors """
    entity = reply.get('entity') if isinstance(reply, dict) else None
    if not isinstance(entity, dict) or not entity.get('uuid'):
        messages, codes = reply_errors(reply)
        raise CdekError('; '.join(messages) or 'СДЭК не вернул заказ', body=str(reply)[:500], codes=codes)
    return entity


def read_shipment(shipment):
    """ The shipment's CDEK order, or None when CDEK no longer has it, which fails the shipment """
    try:
        return entity_of(request(shipment.account, 'GET', f'/v2/orders/{shipment.uuid}'))
    except CdekError as error:
        if not error.not_found:
            raise
    logger.warning('CDEK has no order %s of shipment %s', shipment.uuid, shipment.pk)
    Shipment.objects.filter(pk=shipment.pk, state=Shipment.STATE_REGISTERED).update(state=Shipment.STATE_FAILED)
    return None


def polled():
    """ The shipments that CDEK may still change """
    return (Shipment.objects.filter(state=Shipment.STATE_REGISTERED, account__enabled=True, uuid__isnull=False,
                                    created__gte=timezone.now() - POLLED_FOR)
            .exclude(status__in=FINAL).select_related('account').order_by('pk'))


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=600, max_retries=6)
def sync_shipment(self, shipment_id):
    """ Reads the shipment's CDEK order, of which CDEK posted a new status, and takes it into the order """
    shipment = polled().filter(pk=shipment_id).first()
    if shipment is None:
        return False
    with monitor(None, self.name):
        entity = read_shipment(shipment)
    return sync(shipment.pk, entity) if entity is not None else False


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False, max_retries=3)
def sync_open_shipments(self):
    """ Run by beat: reads the CDEK order of each shipment on its way, in case a post of its status was lost """
    synced = 0
    with monitor(None, self.name):
        for shipment in polled():
            entity = read_shipment(shipment)
            if entity is not None and sync(shipment.pk, entity):
                synced += 1
    return synced


def webhook_url(account):
    """ The address of the account's webhook, on the main storefront's host, through which callbacks come """
    return f'https://{Site.objects.get_current().domain}{WEBHOOK_PATH}?{urlencode({"token": account.webhook_token})}'


def renew_webhook(account):
    """
    Subscribes the account's webhook to the statuses of its orders anew. CDEK stops posting to an address that keeps
    failing, and its list doesn't tell a subscription it stopped, so ours goes and comes again. Subscriptions to other
    addresses, such as another service's, stay.
    """
    url = webhook_url(account)
    path = url.split('?', 1)[0]
    listed = request(account, 'GET', '/v2/webhooks') or []
    for subscription in listed if isinstance(listed, list) else []:
        if not isinstance(subscription, dict) or subscription.get('type') != WEBHOOK_TYPE:
            continue
        if str(subscription.get('url', '')).split('?', 1)[0] == path and parse_uuid(subscription.get('uuid')):
            request(account, 'DELETE', f'/v2/webhooks/{parse_uuid(subscription["uuid"])}')
    request(account, 'POST', '/v2/webhooks', data={'type': WEBHOOK_TYPE, 'url': url})


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False, max_retries=3)
def ensure_webhooks(self):
    """ Run by beat, and when an account changes: renews the webhook of each enabled account """
    accounts = list(CdekAccount.objects.filter(enabled=True))
    with monitor(None, self.name):
        for account in accounts:
            renew_webhook(account)
    return len(accounts)


def alert(order, text):
    """
    Raises the alert on the order once the transaction commits and a staff member's page lets it, see update_order()
    """
    if text not in order.alert.splitlines():
        update_order.delay_on_commit(order.pk, {'alert': with_alert(order.alert, text)})


def tracked_number(order):
    """ The CDEK number that staff typed into the order, when it ships by CDEK """
    return order.delivery_tracking_number.strip() if order.delivery == Order.DELIVERY_CDEK else ''


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=600, max_retries=6)
def attach_shipment(self, order_id):
    """
    Attaches the CDEK order whose number staff typed into the tracking code of an order of delivery "СДЭК", through
    the account of the order's seller, unless it is attached already: the shipment attached before is cancelled, and
    the new one's statuses move the order on. A number that CDEK doesn't know, or that another order has, raises an
    alert. An order without such a number, or whose seller has no account, is no longer tracked.
    """
    order = Order.objects.select_related('seller__cdek_account').filter(pk=order_id).first()
    if order is None:
        return None
    number = tracked_number(order)
    current = order.shipments.exclude(state=Shipment.STATE_CANCELLED).first()
    if current is not None and current.origin != Shipment.ORIGIN_ATTACHED:
        return 'registered'
    if current is not None and current.cdek_number == number:
        return 'attached'
    account = getattr(order.seller, 'cdek_account', None) if order.seller_id else None
    if not number or account is None or not account.enabled:
        if current is not None:
            Shipment.objects.filter(pk=current.pk).update(state=Shipment.STATE_CANCELLED)
        return 'detached' if current is not None else None

    with monitor(None, self.name):
        try:
            entity = entity_of(request(account, 'GET', '/v2/orders', query={'cdek_number': number}))
        except CdekError as error:
            # a number CDEK doesn't know, or no number at all, is the order's problem, not the exchange's
            if not error.not_found and error.status != 400:
                raise
            logger.info('CDEK has no order %s of order %s: %s', number, order.pk, error)
            alert(order, f'СДЭК: заказ {number} не найден')
            return 'not found'
    uuid = parse_uuid(entity.get('uuid'))
    if uuid is None:
        raise IntegrationFailure('СДЭК не вернул идентификатор заказа', body=str(entity)[:500])

    with transaction.atomic():
        # Saves of the order queue an attachment each, which wait for each other here
        order = order_lock.locked_order(order_id)
        if order is None or tracked_number(order) != number:
            return None
        current = Shipment.objects.select_for_update().filter(order=order).exclude(state=Shipment.STATE_CANCELLED).first()
        if current is not None and (current.origin != Shipment.ORIGIN_ATTACHED or current.cdek_number == number):
            return 'attached'
        other = Shipment.objects.filter(uuid=uuid).exclude(state=Shipment.STATE_CANCELLED).exclude(order=order).first()
        if other is not None:
            alert(order, f'СДЭК: заказ {number} указан в заказе {other.order_id}')
            return 'taken'
        if current is not None:
            Shipment.objects.filter(pk=current.pk).update(state=Shipment.STATE_CANCELLED)
        shipment = Shipment.objects.create(order=order, account=account, origin=Shipment.ORIGIN_ATTACHED, uuid=uuid,
                                           cdek_number=number)
    sync(shipment.pk, entity)
    return 'attached'
