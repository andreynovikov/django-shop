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
"""
import logging
from datetime import UTC, datetime

from django.db import transaction
from django.utils import timezone

from integrations.orders import CLOSED_STATUSES, advance
from shop import order_lock
from shop.models import Order, Shipment, ShopUser
from shop.tasks.workflow import with_alert, write_order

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
    """ What the order's CDEK statuses, as statuses() lists them, change in it: (fields, append) as write_order() takes them """
    if not history:
        return {}, {}
    code, when = history[-1]
    fields = {}
    if code in NOT_SHIPPED:
        return fields, {}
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
    return fields, {}


def shipment_state(code, state):
    """ The shipment's state by CDEK's latest status """
    if code == 'REMOVED':
        return Shipment.STATE_CANCELLED
    if code == 'INVALID':
        return Shipment.STATE_FAILED
    return state


def sync(shipment_id, entity):
    """
    Takes CDEK's order, the entity of its reply, into the shipment and its order. Returns whether the order changed,
    or None when a staff member's page holds the order and the change waits for the next sync.
    """
    history = statuses(entity)
    with transaction.atomic():
        # the order before its shipment, as every writer of both locks them
        order_id = Shipment.objects.filter(pk=shipment_id).values_list('order_id', flat=True).first()
        order = order_lock.locked_order(order_id) if order_id is not None else None
        shipment = Shipment.objects.select_for_update().filter(pk=shipment_id).first()
        if order is None or shipment is None or shipment.state == Shipment.STATE_CANCELLED:
            return False
        code, when = history[-1] if history else (shipment.status, shipment.status_at)
        number = entity.get('cdek_number')
        changed = False
        if code != shipment.status and order.status not in CLOSED_STATUSES:
            holder = order.lock_holder
            if holder is not None:
                logger.info('CDEK status %s of order %s waits while %s edits it', code, order.pk, holder)
                return None
            fields, append = order_changes(order, history)
            changed = write_order(order, fields, append, ShopUser.objects.system_user(), BY) != 'unchanged'
        shipment.status, shipment.status_at = code or '', when
        shipment.state = shipment_state(code, shipment.state)
        if type(number) in (str, int) and str(number):  # bool, an int too, is no number
            shipment.cdek_number = str(number)
        shipment.save()
    return changed
