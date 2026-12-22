"""
The CDEK tasks, see the package's description. They run on the integrations queue (CELERY_TASK_ROUTES), record their
exchange in the health of shop/health.py, and retry what the network or CDEK may mend.
"""
import logging
import re
from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.sites.models import Site
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from celery import shared_task

from integrations.orders import RETRYABLE_ERRORS
from shop import order_lock
from shop.health import monitor
from shop.models import CdekAccount, Order, Shipment, ShopUser
from shop.tasks.workflow import change_locked_order, with_alert, write_order

from .client import CdekError, reply_errors, request
from .tracking import BY, FINAL, sync

logger = logging.getLogger('cdek')

# The address that CDEK posts the statuses of an account's orders to, with the account's token, see views.webhook()
WEBHOOK_PATH = '/integrations/cdek/webhook/'
WEBHOOK_TYPE = 'ORDER_STATUS'
# Refusals of an account's keys, after which its other shipments aren't asked for in the same run
KEYS_REFUSED = (401, 403)
# How long a registered shipment is polled at most, so that one CDEK never finishes doesn't stay polled; CDEK keeps
# its orders for a year
POLLED_FOR = timedelta(days=120)
# CDEK's order numbers are digits, an int64 in its API; ours have 10 or 11
CDEK_NUMBER = re.compile(r'[0-9]{1,18}')


def parse_uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def entity_of(reply, missing='СДЭК не вернул заказ'):
    """
    The entity of CDEK's reply, such as the order of a reply to the orders' GET, with its uuid; a reply without one
    raises CdekError with its errors, or the message of the missing entity
    """
    entity = reply.get('entity') if isinstance(reply, dict) else None
    if not isinstance(entity, dict) or parse_uuid(entity.get('uuid')) is None:
        messages, codes = reply_errors(reply)
        raise CdekError('; '.join(messages) or missing, body=str(reply)[:500], codes=codes)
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
    """
    Run by beat: reads the CDEK order of each shipment on its way, in case a post of its status was lost. CDEK's
    refusal of a shipment, or of an account's keys, holds up none of the others: the first is raised once they are
    read, as the run's failure.
    """
    synced = 0
    refused = []
    refused_accounts = set()
    with monitor(None, self.name):
        for shipment in polled():
            if shipment.account_id in refused_accounts:
                continue
            try:
                entity = read_shipment(shipment)
            except CdekError as error:
                refused.append(error)
                if error.status in KEYS_REFUSED:
                    refused_accounts.add(shipment.account_id)
                continue
            if entity is not None and sync(shipment.pk, entity):
                synced += 1
        if refused:
            raise refused[0]
    return synced


@sensitive_variables()
def webhook_url(account):
    """ The address of the account's webhook, on the main storefront's host, through which callbacks come """
    return f'https://{Site.objects.get_current().domain}{WEBHOOK_PATH}?{urlencode({"token": account.webhook_token})}'


@sensitive_variables()
def renew_webhook(account):
    """
    Subscribes the account's webhook to the statuses of its orders anew. CDEK stops posting to an address that keeps
    failing, and its list doesn't tell a subscription it stopped, so ours goes and comes again. Subscriptions to other
    addresses, such as another service's, stay; one that a run at the same time deleted first is gone already. A
    subscription is made only when CDEK's reply has its uuid.
    """
    url = webhook_url(account)
    path = url.split('?', 1)[0]
    listed = request(account, 'GET', '/v2/webhooks') or []
    for subscription in listed if isinstance(listed, list) else []:
        if not isinstance(subscription, dict) or subscription.get('type') != WEBHOOK_TYPE:
            continue
        if str(subscription.get('url', '')).split('?', 1)[0] == path and parse_uuid(subscription.get('uuid')):
            try:
                request(account, 'DELETE', f'/v2/webhooks/{parse_uuid(subscription["uuid"])}')
            except CdekError as error:
                if not error.not_found:
                    raise
    reply = request(account, 'POST', '/v2/webhooks', data={'type': WEBHOOK_TYPE, 'url': url})
    entity_of(reply, 'СДЭК не подписал уведомления о статусах')


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False, max_retries=3)
def ensure_webhooks(self):
    """
    Run by beat, and when an account changes: renews the webhook of each enabled account. CDEK's refusal of one
    account holds up none of the others: the first is raised at the end, as the run's failure.
    """
    accounts = list(CdekAccount.objects.filter(enabled=True).order_by('pk'))
    refused = []
    with monitor(None, self.name):
        for account in accounts:
            try:
                renew_webhook(account)
            except CdekError as error:
                refused.append(error)
        if refused:
            raise refused[0]
    return len(accounts)


def alert(order, text):
    """ Raises the alert on the order once the transaction commits, see alert_order() """
    if text not in order.alert.splitlines():
        alert_order.delay_on_commit(order.pk, tracked_number(order), text)


@shared_task(bind=True, autoretry_for=(DatabaseError,), max_retries=12, retry_backoff=300, retry_jitter=False)
def alert_order(self, order_id, number, text):
    """
    Puts the line first in the order's alert, once, if the order still has the CDEK number the line is about. As
    update_order() does, it waits while a staff member's page holds the order, and the alert it writes is the one the
    order has then, not one read before.
    """
    def change(order):
        if tracked_number(order) != number:
            return 'unchanged'
        return write_order(order, {'alert': with_alert(order.alert, text)}, {}, ShopUser.objects.system_user(), BY)
    return change_locked_order(self, order_id, change)


def tracked_number(order):
    """ The CDEK number that staff typed into the order, when it ships by CDEK """
    return order.delivery_tracking_number.strip() if order.delivery == Order.DELIVERY_CDEK else ''


def seller_account(order):
    """ The enabled CDEK account of the order's seller, or None """
    account = getattr(order.seller, 'cdek_account', None) if order.seller_id else None
    return account if account is not None and account.enabled else None


def account_id(account):
    return account.pk if account is not None else None


def locked_order(order_id, number, account):
    """
    The order, locked in the transaction as every writer of an order and its shipments locks it first, if it still has
    the number and, with a number, its seller still the account, or still none; otherwise None, as the attachment
    queued by the order's change has its own
    """
    order = order_lock.locked_order(order_id)
    if order is None or tracked_number(order) != number:
        return None
    if number and account_id(seller_account(order)) != account_id(account):
        return None
    return order


def registered_otherwise(shipment):
    """ Whether the order's shipment is a CDEK order that wasn't attached: one registered through the API """
    return shipment is not None and shipment.origin != Shipment.ORIGIN_ATTACHED and shipment.state != Shipment.STATE_DRAFT


def cancel_stale(order, number='', account=None):
    """
    Cancels the attached shipment of the locked order, unless it is of the number through the account. Returns
    whether there was one.
    """
    stale = Shipment.objects.filter(order=order, origin=Shipment.ORIGIN_ATTACHED).exclude(state=Shipment.STATE_CANCELLED)
    if number and account is not None:
        stale = stale.exclude(cdek_number=number, account=account)
    return stale.update(state=Shipment.STATE_CANCELLED) > 0


def not_found(order_id, number, account, text):
    """
    The end of an attachment whose number has no CDEK order: the shipment attached before stops moving the order, and
    the order gets the alert
    """
    with transaction.atomic():
        order = locked_order(order_id, number, account)
        if order is None:
            return None
        cancel_stale(order, number, account)  # its number or seller is gone
        alert(order, text)
    return 'not found'


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=600, max_retries=6)
def attach_shipment(self, order_id):
    """
    Attaches the CDEK order whose number staff typed into the tracking code of an order of delivery "СДЭК", through
    the account of the order's seller, unless it is attached already: the shipment attached before, of another number
    or seller, is cancelled, and the new one's statuses move the order on. A number that isn't one of CDEK's, that CDEK
    doesn't know or that another order has raises an alert, while CDEK's other refusals, such as of the account's keys,
    are the exchange's failure. An order without such a number, or whose seller has no account, is no longer tracked.
    The buyer's draft (Shipment.STATE_DRAFT) becomes the attached shipment, keeping where the buyer chose to receive it.
    """
    order = Order.objects.select_related('seller__cdek_account').filter(pk=order_id).first()
    if order is None:
        return None
    number = tracked_number(order)
    account = seller_account(order)
    current = order.shipments.exclude(state=Shipment.STATE_CANCELLED).first()
    if registered_otherwise(current):
        return 'registered'
    if not number or account is None:
        with transaction.atomic():
            order = locked_order(order_id, number, account)
            return 'detached' if order is not None and cancel_stale(order) else None
    if current is not None and (current.cdek_number, current.account_id) == (number, account.pk):
        return 'attached'
    if not CDEK_NUMBER.fullmatch(number):
        return not_found(order_id, number, account, f'СДЭК: {number} не номер заказа СДЭК')

    with monitor(None, self.name):
        try:
            entity = entity_of(request(account, 'GET', '/v2/orders', query={'cdek_number': number}))
        except CdekError as error:
            if not error.not_found:
                raise
            # a number CDEK doesn't know is the order's problem, not the exchange's
            logger.info('CDEK has no order %s of order %s: %s', number, order.pk, error)
            return not_found(order_id, number, account, f'СДЭК: заказ {number} не найден')
    uuid = parse_uuid(entity['uuid'])

    with transaction.atomic():
        # Saves of the order queue an attachment each, which wait for each other here
        order = locked_order(order_id, number, account)
        if order is None:
            return None
        current = Shipment.objects.select_for_update().filter(order=order).exclude(state=Shipment.STATE_CANCELLED).first()
        if registered_otherwise(current):
            return 'registered'
        if current is not None and (current.cdek_number, current.account_id) == (number, account.pk):
            return 'attached'
        cancel_stale(order, number, account)  # of another number or seller
        other = Shipment.objects.filter(uuid=uuid).exclude(state=Shipment.STATE_CANCELLED).exclude(order=order).first()
        if other is not None:
            alert(order, f'СДЭК: заказ {number} указан в заказе {other.order_id}')
            return 'taken'
        attached = {'account': account, 'origin': Shipment.ORIGIN_ATTACHED, 'state': Shipment.STATE_REGISTERED,
                    'uuid': uuid, 'cdek_number': number}
        if current is not None and current.state == Shipment.STATE_DRAFT:
            for field, value in attached.items():
                setattr(current, field, value)
            current.save()
            shipment = current
        else:
            shipment = Shipment.objects.create(order=order, **attached)
    sync(shipment.pk, entity)
    return 'attached'
