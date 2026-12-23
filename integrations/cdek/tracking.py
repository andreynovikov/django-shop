"""
What the statuses of a shipment's CDEK order mean for the order. Statuses only move an order in work forward, as
integrations.orders.advance() does for the marketplaces' orders:

- the parcel taken in by CDEK and on its way (any status after CREATED, other than those below): "доставляется",
  and the dispatch date unless staff gave one;
- waiting at the pickup point or in the parcel locker: "доставлен", which tells the customer (shop/signals.py);
- handed to the customer: "завершён", and the date it was handed unless staff gave one;
- not handed, so that it goes back to the shop: "возвращается", with an alert for the managers.

The order changes when the shipment's status does, so an alert that a manager has cleared stays cleared. A change
waits while a staff member's page holds the order, and the next sync brings it, as the shipment keeps the status it
had until the order takes the change.

CDEK also tells here what became of our requests to create and to delete its order (registration.py): a pending
shipment becomes registered, and the order gets CDEK's number as its tracking code, or failed; a cancelling one becomes
cancelled, or registered again. The shipment shows that at once, for the manager whose page holds the order.
"""
import logging
from datetime import UTC, datetime

from django.db import transaction
from django.utils import timezone

from integrations.orders import CLOSED_STATUSES, advance
from shop import order_lock
from shop.models import Order, Shipment, ShopUser
from shop.tasks.workflow import with_alert, write_order

from .client import reply_errors
from .registration import alert_shipping, without_shipping_alert

logger = logging.getLogger('cdek')

# Who changes the orders, in their history: 'Заказ изменён СДЭК (...)'
BY = 'СДЭК'

# CDEK's statuses of orders (appendix 1 of its API's description) by their codes, as staff see them
STATUS_NAMES = {
    'ACCEPTED': 'Принят',
    'CREATED': 'Создан',
    'REMOVED': 'Удален',
    'RECEIVED_AT_SHIPMENT_WAREHOUSE': 'Принят на склад отправителя',
    'DELIVERED': 'Вручен',
    'NOT_DELIVERED': 'Не вручен',
    'READY_FOR_SHIPMENT_IN_SENDER_CITY': 'Готов к отправке в городе-отправителе',
    'TAKEN_BY_TRANSPORTER_FROM_SENDER_CITY': 'Сдан перевозчику в городе-отправителе',
    'SENT_TO_RECIPIENT_CITY': 'Отправлен в город-получатель',
    'ACCEPTED_IN_RECIPIENT_CITY': 'Встречен в городе-получателе',
    'ACCEPTED_AT_RECIPIENT_CITY_WAREHOUSE': 'Принят на склад доставки',
    'TAKEN_BY_COURIER': 'Выдан на доставку',
    'ACCEPTED_AT_PICK_UP_POINT': 'Принят на склад до востребования',
    'ACCEPTED_AT_TRANSIT_WAREHOUSE': 'Принят на склад транзита',
    'RETURNED_TO_SENDER_CITY_WAREHOUSE': 'Возвращен на склад отправителя',
    'RETURNED_TO_TRANSIT_WAREHOUSE': 'Возвращен на склад транзита',
    'RETURNED_TO_RECIPIENT_CITY_WAREHOUSE': 'Возвращен на склад доставки',
    'READY_FOR_SHIPMENT_IN_TRANSIT_CITY': 'Выдан на отправку в городе-транзите',
    'TAKEN_BY_TRANSPORTER_FROM_TRANSIT_CITY': 'Сдан перевозчику в городе-транзите',
    'SENT_TO_TRANSIT_CITY': 'Отправлен в город-транзит',
    'ACCEPTED_IN_TRANSIT_CITY': 'Встречен в городе-транзите',
    'SENT_TO_SENDER_CITY': 'Отправлен в город-отправитель',
    'ACCEPTED_IN_SENDER_CITY': 'Встречен в городе-отправителе',
    'ENTERED_TO_TRANSIT_WAREHOUSE': 'Поступил в город транзита',
    'ENTERED_TO_RECIPIENT_CITY_WAREHOUSE': 'Поступил на склад доставки',
    'ENTERED_TO_PICK_UP_POINT': 'Поступил на склад до востребования',
    'POSTOMAT_POSTED': 'Заложен в постамат',
    'POSTOMAT_SEIZED': 'Изъят из постамата курьером',
    'POSTOMAT_RECEIVED': 'Изъят из постамата клиентом',
    'INVALID': 'Некорректный заказ',
}

# Before CDEK takes the parcel in
NOT_SHIPPED = {'ACCEPTED', 'CREATED', 'REMOVED', 'INVALID'}
AT_PICKUP_POINT = {'ACCEPTED_AT_PICK_UP_POINT', 'POSTOMAT_POSTED'}
HANDED = {'DELIVERED', 'POSTOMAT_RECEIVED'}
# Not handed: the parcel goes back to the shop
RETURNED = {'NOT_DELIVERED', 'POSTOMAT_SEIZED'}
# After these CDEK changes the order no more: its shipment is no longer polled
FINAL = {'DELIVERED', 'NOT_DELIVERED', 'REMOVED', 'INVALID'}

RETURN_ALERT = 'СДЭК: заказ не вручён и возвращается'
# The statuses of an order that CDEK hasn't checked yet
UNCHECKED = {'', 'ACCEPTED'}
NOT_CREATED = 'СДЭК не создал заказ'


def status_name(code):
    return STATUS_NAMES.get(code, code)


def status_time(status):
    """ When CDEK set the status, an aware datetime, or None; a moment without an offset is UTC's, as CDEK's are """
    try:
        moment = datetime.fromisoformat(status['date_time'])
    except (KeyError, TypeError, ValueError):
        return None
    return moment if timezone.is_aware(moment) else moment.replace(tzinfo=UTC)


def statuses(entity):
    """
    The order's statuses that CDEK hasn't deleted, [(code, when)], oldest first. CDEK lists them newest first, to the
    second: of statuses set in the same second, the one it lists first stays the latest.
    """
    found = []
    for status in entity.get('statuses') or []:
        if not isinstance(status, dict) or status.get('deleted') or not isinstance(status.get('code'), str):
            continue
        when = status_time(status)
        if when is not None:
            found.append((status['code'], when))
    return sorted(reversed(found), key=lambda status: status[1])


def local_date(moment):
    return timezone.localtime(moment).date()


def order_changes(order, history):
    """ What the order's CDEK statuses, as statuses() lists them, change in it, its fields by name """
    if not history:
        return {}
    code, when = history[-1]
    fields = {}
    if code in NOT_SHIPPED:
        return fields
    if code in AT_PICKUP_POINT:
        fields.update(advance(order, Order.STATUS_DELIVERED))
    elif code in HANDED:
        fields.update(advance(order, Order.STATUS_DONE))
        if fields and order.delivery_handing_date is None:
            fields['delivery_handing_date'] = local_date(when)
    elif code in RETURNED:
        fields.update(advance(order, Order.STATUS_RETURNING))
        if fields:
            fields['alert'] = with_alert(order.alert, RETURN_ALERT)
    else:
        fields.update(advance(order, Order.STATUS_SENT))
    if fields and order.delivery_dispatch_date is None:
        taken = next((moment for status, moment in history if status not in NOT_SHIPPED), when)
        fields['delivery_dispatch_date'] = local_date(taken)
    return fields


def refusal(reply, kind):
    """ CDEK's reasons for refusing our latest request of the kind (CREATE, DELETE) on the order, or None """
    asked = [asked for asked in reply.get('requests') or [] if isinstance(asked, dict) and asked.get('type') == kind]
    latest = max(asked, key=lambda asked: str(asked.get('date_time') or ''), default=None)
    if latest is None or latest.get('state') != 'INVALID':
        return None
    return '; '.join(reply_errors(latest)[0])


def shipment_state(shipment, code, reply):
    """ The shipment's (state, errors) by the latest status of CDEK's order and CDEK's answer to our requests """
    if code == 'REMOVED':
        return Shipment.STATE_CANCELLED, ''
    not_created = refusal(reply, 'CREATE')
    if code == 'INVALID' or (shipment.state == Shipment.STATE_PENDING and not_created is not None):
        return Shipment.STATE_FAILED, not_created or NOT_CREATED
    if shipment.state == Shipment.STATE_PENDING and code not in UNCHECKED:
        return Shipment.STATE_REGISTERED, ''
    if shipment.state == Shipment.STATE_CANCELLING:
        not_deleted = refusal(reply, 'DELETE')
        if not_deleted is not None or (code and code not in NOT_SHIPPED):
            return Shipment.STATE_REGISTERED, f'СДЭК не отменил заказ: {not_deleted or status_name(code)}'
    return shipment.state, shipment.errors


def registration_changes(order, shipment, state, alert):
    """
    What the shipment's registration changes in the order, whose alert is to be the given one: its CDEK number becomes
    the tracking code, unless staff typed it, and the alert that the order had no shipment goes; a CDEK order deleted
    in CDEK's own account takes its number away, with an alert. A closed order stays as it is.
    """
    fields = {}
    if order.status in CLOSED_STATUSES:
        return fields
    if state == Shipment.STATE_REGISTERED:
        if (shipment.origin != Shipment.ORIGIN_ATTACHED and shipment.cdek_number and order.delivery == Order.DELIVERY_CDEK
                and order.delivery_tracking_number != shipment.cdek_number):
            fields['delivery_tracking_number'] = shipment.cdek_number
        if without_shipping_alert(alert) != alert:
            fields['alert'] = without_shipping_alert(alert)
    elif state == Shipment.STATE_CANCELLED and shipment.cdek_number and order.delivery_tracking_number == shipment.cdek_number:
        fields['delivery_tracking_number'] = ''
        fields['alert'] = with_alert(alert, f'СДЭК: заказ {shipment.cdek_number} удалён')
    return fields


def settle(order, shipment, state, fields, **latest):
    """
    Saves the shipment's new state, with its latest status, and the fields that change in its order, both locked.
    Returns whether the order changed, or None when a staff member's page holds it and the change waits for the next
    reading of CDEK's order.
    """
    holder = order.lock_holder if fields else None
    if holder is not None:
        logger.info('CDEK status %s of order %s waits while %s edits it', latest.get('status') or state, order.pk, holder)
        if state != Shipment.STATE_CANCELLED:  # which would end the readings, and the change with them
            shipment.state = state
        shipment.save()
        return None
    changed = bool(fields) and write_order(order, fields, {}, ShopUser.objects.system_user(), BY) != 'unchanged'
    for field, value in {'state': state, **latest}.items():
        setattr(shipment, field, value)
    shipment.save()
    return changed


def sync(shipment_id, reply):
    """
    Takes CDEK's order, as its reply to the orders' GET gives it, into the shipment and its order. Returns whether the
    order changed, or None when a staff member's page holds the order and the change waits for the next sync.
    """
    entity = reply['entity']
    history = statuses(entity)
    with transaction.atomic():
        # the order before its shipment, as every writer of both locks them
        order_id = Shipment.objects.filter(pk=shipment_id).values_list('order_id', flat=True).first()
        order = order_lock.locked_order(order_id) if order_id is not None else None
        shipment = Shipment.objects.select_for_update().filter(pk=shipment_id).first()
        if order is None or shipment is None or shipment.state == Shipment.STATE_CANCELLED:
            return False
        code, when = shipment.status, shipment.status_at  # which stay while CDEK tells no status
        if history:
            code, when = history[-1]
        number = entity.get('cdek_number')
        if type(number) in (str, int) and str(number):  # bool, an int too, is no number
            shipment.cdek_number = str(number)
        before = shipment.state
        state, shipment.errors = shipment_state(shipment, code, reply)
        fields = order_changes(order, history) if code != shipment.status and order.status not in CLOSED_STATUSES else {}
        fields.update(registration_changes(order, shipment, state, fields.get('alert', order.alert)))
        changed = settle(order, shipment, state, fields, status=code or '', status_at=when)
        if before == Shipment.STATE_PENDING and state == Shipment.STATE_FAILED:
            alert_shipping(order.pk)
    return changed
