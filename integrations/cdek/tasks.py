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
from shop.models import CdekAccount, CdekPayout, Order, Shipment, ShopUser
from shop.tasks.workflow import change_locked_order, update_order, with_alert, write_order

from .client import CdekError, ShippingError, reply_errors, request, seller_account
from .payouts import apply_payout, payout_order, read_payouts, receipt_data, wants_receipt
from .registration import (
    ALERT, UNPAID, active_shipment, alert_shipping, awaits_registration, payload, problems, queue_registration, shipping_alert, unanswered,
)
from .tracking import BY, FINAL, refusal, registration_changes, settle, statuses, sync

logger = logging.getLogger('cdek')

# The address that CDEK posts the statuses of an account's orders to, with the account's token, see views.webhook()
WEBHOOK_PATH = '/integrations/cdek/webhook/'
WEBHOOK_TYPE = 'ORDER_STATUS'
# Refusals of an account's keys, after which its other shipments aren't asked for in the same run
KEYS_REFUSED = (401, 403)
# How long a registered shipment is polled at most, so that one CDEK never finishes doesn't stay polled; CDEK keeps
# its orders for a year
POLLED_FOR = timedelta(days=120)
# The states of the shipments whose CDEK order is read
READ_STATES = (Shipment.STATE_PENDING, Shipment.STATE_REGISTERED, Shipment.STATE_CANCELLING)
# How long after our request a shipment that CDEK is creating or deleting is read, one reading after another, in seconds
FOLLOWED_AFTER = (5, 10, 15, 30, 60, 120, 300, 600, 600, 600, 1200, 1200)
# How long CDEK may not know an order that it has just taken
NEW_ORDER = timedelta(minutes=10)
# The payouts of this many days are read again at each run, so that a while without CDEK or our worker loses none
PAYOUT_DAYS = 14
# How long after its day a payout without an order waits for one to get its number
PAYOUT_WAITS = timedelta(days=60)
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
    """
    CDEK's reply with the shipment's CDEK order, or None when CDEK has no such order, which fails the shipment, or ends
    one that is cancelling, as CDEK's word that it is deleted does
    """
    try:
        reply = request(shipment.account, 'GET', f'/v2/orders/{shipment.uuid}')
        entity_of(reply)
        return reply
    except CdekError as error:
        if not error.not_found:
            raise
    if shipment.state == Shipment.STATE_PENDING and timezone.now() - shipment.updated < NEW_ORDER:
        return None
    logger.warning('CDEK has no order %s of shipment %s', shipment.uuid, shipment.pk)
    with transaction.atomic():
        order, current = locked_shipment(shipment.pk)
        if current is None or (current.state, current.uuid) != (shipment.state, shipment.uuid):
            return None
        if current.state == Shipment.STATE_CANCELLING:
            settle(order, current, Shipment.STATE_CANCELLED,
                   registration_changes(order, current, Shipment.STATE_CANCELLED, order.alert))
            return None
        current.state, current.errors = Shipment.STATE_FAILED, 'СДЭК не знает этого заказа'
        current.save()
        if shipment.state == Shipment.STATE_PENDING:
            alert_shipping(order.pk)
    return None


def locked_shipment(shipment_id):
    """ (the order, the shipment), locked in the transaction, the order first, as every writer of both locks them """
    order_id = Shipment.objects.filter(pk=shipment_id).values_list('order_id', flat=True).first()
    order = order_lock.locked_order(order_id) if order_id is not None else None
    shipment = Shipment.objects.select_for_update(of=('self',)).select_related('account').filter(pk=shipment_id).first()
    return order, shipment if order is not None else None


def polled():
    """ The shipments that CDEK may still change """
    return (Shipment.objects.filter(state__in=READ_STATES, account__enabled=True, uuid__isnull=False,
                                    created__gte=timezone.now() - POLLED_FOR)
            .exclude(status__in=FINAL).select_related('account').order_by('pk'))


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=600, max_retries=6)
def sync_shipment(self, shipment_id):
    """ Reads the shipment's CDEK order, of which CDEK posted a new status, and takes it into the order """
    shipment = polled().filter(pk=shipment_id).first()
    if shipment is None:
        return False
    with monitor(None, self.name):
        reply = read_shipment(shipment)
    return sync(shipment.pk, reply) if reply is not None else False


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=600, max_retries=len(FOLLOWED_AFTER) - 1)
def follow_shipment(self, shipment_id):
    """
    Reads the CDEK order that we asked CDEK to create or to delete, again and again (FOLLOWED_AFTER) until CDEK has
    done or refused it and the order has taken it; then sync_open_shipments() goes on. Queue it with follow().
    """
    shipment = polled().filter(pk=shipment_id).first()
    if shipment is None:
        return None
    with monitor(None, sync_shipment.name):
        reply = read_shipment(shipment)
    waits = reply is not None and sync(shipment.pk, reply) is None
    state = Shipment.objects.values_list('state', flat=True).get(pk=shipment_id)
    if (waits or state in (Shipment.STATE_PENDING, Shipment.STATE_CANCELLING)) and self.request.retries < self.max_retries:
        raise self.retry(countdown=FOLLOWED_AFTER[self.request.retries + 1])
    return state


def follow(shipment):
    """ Queues follow_shipment() once the transaction commits """
    follow_shipment.apply_async_on_commit((shipment.pk,), countdown=FOLLOWED_AFTER[0])


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False, max_retries=3)
def sync_open_shipments(self):
    """
    Run by beat: reads the CDEK order of each shipment on its way, in case a post of its status was lost. CDEK's
    refusal of a shipment, or of an account's keys, holds up none of the others: the first is raised once they are
    read, as the run's failure. The managers get an alert of a registration that has no answer for too long
    (registration.unanswered()); one that never reached CDEK is queued again, as its task has given up or was lost.
    """
    for shipment in Shipment.objects.filter(state=Shipment.STATE_PENDING, account__enabled=True).select_related('order'):
        if not unanswered(shipment):
            continue
        if shipment.uuid is None:
            register_shipment.delay(shipment.pk)
        if ALERT not in shipment.order.alert:
            update_shipping_alert.delay(shipment.order_id)
    synced = 0
    refused = []
    refused_accounts = set()
    with monitor(None, self.name):
        for shipment in polled():
            if shipment.account_id in refused_accounts:
                continue
            try:
                reply = read_shipment(shipment)
            except CdekError as error:
                refused.append(error)
                if error.status in KEYS_REFUSED:
                    refused_accounts.add(shipment.account_id)
                continue
            if reply is not None and sync(shipment.pk, reply):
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
    return shipment is not None and shipment.origin != Shipment.ORIGIN_ATTACHED and shipment.state not in Shipment.EDITABLE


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
    The end of an attachment whose number has no CDEK order of ours: the shipment attached before stops moving the
    order, and the order gets the alert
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
    doesn't know, that is of another contract, such as the buyer's own, or that another order has raises an alert, while
    CDEK's other refusals, such as of the account's keys, are the exchange's failure. An order without such a number, or
    whose seller has no account, is no longer tracked. A draft (Shipment.STATE_DRAFT), or a shipment that CDEK refused,
    becomes the attached one, keeping where the buyer chose to receive it.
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
            reply = request(account, 'GET', '/v2/orders', query={'cdek_number': number})
            uuid = parse_uuid(entity_of(reply)['uuid'])
        except CdekError as error:
            # a number CDEK doesn't know, or doesn't show us, is the order's problem, not the exchange's
            if error.not_found:
                text = f'СДЭК: заказ {number} не найден'
            elif error.forbidden:
                text = f'СДЭК: заказ {number} не по нашему договору, статусы не отслеживаются'
            else:
                raise
            logger.info('CDEK gives no order %s of order %s: %s', number, order.pk, error)
            return not_found(order_id, number, account, text)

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
        if current is not None and current.origin != Shipment.ORIGIN_ATTACHED:  # a draft or a failed one
            current.forget_order()
            for field, value in attached.items():
                setattr(current, field, value)
            current.save()
            shipment = current
        else:
            shipment = Shipment.objects.create(order=order, **attached)
    sync(shipment.pk, reply)
    return 'attached'


def existing_order(account, number):
    """
    The uuid of the CDEK order that our order's number has already, or None: of one whose creation CDEK took while its
    answer to us was lost, or of one that staff created in CDEK's own account
    """
    try:
        reply = request(account, 'GET', '/v2/orders', query={'im_number': number})
        entity = entity_of(reply)
    except CdekError as error:
        if error.not_found:
            return None
        raise
    history = statuses(entity)
    if (history and history[-1][0] in FINAL) or refusal(reply, 'CREATE') is not None:
        return None  # the number is free again
    return parse_uuid(entity['uuid'])


def fail(shipment, errors):
    """ Ends the registration of the shipment, locked with its order, with an alert for the managers """
    logger.warning('Shipment %s of order %s was not registered: %s', shipment.pk, shipment.order_id, errors)
    shipment.state = Shipment.STATE_FAILED
    shipment.errors = errors
    shipment.save()
    alert_shipping(shipment.order_id)
    return 'failed'


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=30, retry_backoff_max=600, max_retries=6)
def register_shipment(self, shipment_id):
    """
    Creates the CDEK order of a pending shipment (registration.queue_registration()), or takes the one that the order's
    number has already, so that a repeated run makes no other; follow_shipment() learns what CDEK makes of it. What
    keeps the order from shipping, on our side or by CDEK's answer, fails the shipment. While CDEK doesn't answer or
    refuses the account's keys the shipment stays pending, and sync_open_shipments() queues it again.
    """
    with transaction.atomic():
        order, shipment = locked_shipment(shipment_id)
        if shipment is None or shipment.state != Shipment.STATE_PENDING or shipment.uuid is not None:
            return None
        try:
            found = problems(order, shipment)
            if found:
                raise ShippingError('; '.join(found))
            fields = payload(order, shipment)
        except ShippingError as error:
            return fail(shipment, str(error))
    account = shipment.account
    uuid = refused = None
    with monitor(None, self.name):
        try:
            uuid = existing_order(account, fields['number'])
            if uuid is None:
                uuid = parse_uuid(entity_of(request(account, 'POST', '/v2/orders', data=fields))['uuid'])
        except CdekError as error:
            if error.status in KEYS_REFUSED:
                raise
            refused = str(error)  # the order's problem, not the exchange's
    with transaction.atomic():
        order, shipment = locked_shipment(shipment_id)
        if shipment is None or shipment.state != Shipment.STATE_PENDING or shipment.uuid is not None:
            return None
        if refused is not None:
            return fail(shipment, refused)
        other = Shipment.objects.filter(uuid=uuid).exclude(state=Shipment.STATE_CANCELLED).first()
        if other is not None:
            return fail(shipment, f'заказ СДЭК с номером {order.pk} указан в заказе {other.order_id}')
        shipment.uuid, shipment.status_at = uuid, timezone.now()
        shipment.save()
        follow(shipment)
    return 'created'


@shared_task(bind=True, autoretry_for=(DatabaseError,), max_retries=6, retry_backoff=30, retry_jitter=False)
def register_collected(self, order_id):
    """
    Queues the registration of the draft of a collected order, once it is paid unless it is paid on delivery. The
    managers get an alert of anything else that keeps it from being registered, and an alert whose reason is gone goes,
    whatever the order's status. An order with a CDEK number, or whose shipment CDEK has or has refused, is left to
    staff, and so is that of a seller without an account or of a marketplace.
    """
    with transaction.atomic():
        order = order_lock.locked_order(order_id)
        if order is None:
            return None
        shipment = active_shipment(order)
        found = None
        if (order.status == Order.STATUS_COLLECTED and awaits_registration(order)
                and (shipment is None or shipment.state == Shipment.STATE_DRAFT)):
            found = problems(order, shipment)
            if not found:
                queue_registration(shipment)
        if ALERT in order.alert or (found and found != [UNPAID]):
            alert_shipping(order.pk)
        return None if found is None else '; '.join(found) or 'queued'


@shared_task(bind=True, autoretry_for=(DatabaseError,), max_retries=12, retry_backoff=300, retry_jitter=False)
def update_shipping_alert(self, order_id):
    """ Writes the order's alert as registration.shipping_alert() has it when the order is free, as alert_order() does """
    return change_locked_order(
        self, order_id, lambda order: write_order(order, {'alert': shipping_alert(order)}, {}, ShopUser.objects.system_user(), BY))


def queue_payouts():
    """ Finds the orders of the payouts not applied yet, and queues the payouts that have one; returns their number """
    queued = 0
    waiting = CdekPayout.objects.filter(applied__isnull=True, payment_date__gte=timezone.localdate() - PAYOUT_WAITS)
    for payout in waiting.select_related('account'):
        if payout.order_id is None:
            payout.order_id = payout_order(payout)
            if payout.order_id is None:
                logger.info('No order has the CDEK number %s of payout %s', payout.cdek_number, payout.pk)
                continue
            payout.save(update_fields=['order'])
        record_payout.delay(payout.pk)
        queued += 1
    return queued


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False, max_retries=3)
def sync_payouts(self):
    """
    Run by beat: reads the cash on delivery that CDEK paid out in the latest days (payouts.py), and has each payout pay
    its order. CDEK's refusal of a day or an account holds up none of the others: the first is raised at the end, as
    the run's failure.
    """
    today = timezone.localdate()
    refused = []
    with monitor(None, self.name):
        for account in CdekAccount.objects.filter(enabled=True).order_by('pk'):
            for days in range(PAYOUT_DAYS):
                try:
                    read_payouts(account, today - timedelta(days=days))
                except CdekError as error:
                    refused.append(error)
                    if error.status in KEYS_REFUSED:
                        break
        queued = queue_payouts()
        if refused:
            raise refused[0]
    return queued


@shared_task(bind=True, autoretry_for=(DatabaseError,), max_retries=12, retry_backoff=300, retry_jitter=False)
def record_payout(self, payout_id):
    """ Applies the payout to its order when the order is free, as alert_order() does; then its receipt is asked for """
    def change(order):
        message = apply_payout(order, payout_id)
        if wants_receipt(order):
            fetch_receipt.delay_on_commit(payout_id)
        return message
    order_id = CdekPayout.objects.filter(pk=payout_id, applied__isnull=True).values_list('order_id', flat=True).first()
    return change_locked_order(self, order_id, change) if order_id is not None else None


@shared_task(bind=True, autoretry_for=RETRYABLE_ERRORS, retry_backoff=300, retry_jitter=False, max_retries=6)
def fetch_receipt(self, payout_id):
    """ Keeps the fiscal data of the receipt that CDEK gave the customer in the order that the payout paid """
    payout = CdekPayout.objects.select_related('account', 'order').filter(pk=payout_id, account__enabled=True, order__isnull=False).first()
    if payout is None or not wants_receipt(payout.order):
        return None
    with monitor(None, self.name):
        try:
            reply = request(payout.account, 'GET', '/v2/check', query={'cdek_number': payout.cdek_number})
        except CdekError as error:
            if not error.not_found:
                raise
            reply = None
    fiscal = receipt_data(reply)
    if fiscal is None:
        logger.info('CDEK has no receipt of order %s, its number %s', payout.order_id, payout.cdek_number)
        return None
    update_order.delay(payout.order_id, {'meta': {'fiscalInfo': fiscal}})
    return fiscal['fnDocNumber']
