"""
The registration of an order's shipment with CDEK: when a manager asks for it on the order's page
(shop/admin/order_cdek.py), or by itself once the order is collected and paid (tasks.register_collected()). A draft
that problems() finds nothing wrong with is queued (queue_registration()): tasks.register_shipment() creates the CDEK
order from payload(), under the number of our order, and tasks.follow_shipment() asks CDEK until it has checked the
order, which takes it from seconds to minutes. Then the shipment is registered, and the order gets CDEK's number as its
tracking code (tracking.sync()), or it has failed, with CDEK's errors.

An order that isn't paid is registered only when it is paid on delivery: then CDEK collects its price, with the
delivery, from the buyer. CDEK's receipts name the seller of the contract.

A failed shipment, one that CDEK leaves without an answer, and a collected order whose draft lacks something raise an
alert for the managers (shipping_alert()), which goes once the shipment is registered or attached.
"""
import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone

from integrations.orders import CLOSED_STATUSES
from shop.models import Contractor, Order, Shipment
from shop.models.order import KOPECK
from shop.tasks.workflow import with_alert

from .client import ShippingError, seller_account, ships_by_cdek
from .packages import cdek_packages, packed
from .pricing import paid_on_delivery, suggested_price
from .quotes import ONLINE_STORE, shipment_point

# Begins the managers' alert on an order that waits for them to ship by CDEK
ALERT = 'СДЭК: отправление не оформлено'
ALERT_LENGTH = 160  # of 255 that the order's alert takes, not to cut what staff wrote; the order's page has the whole reason
UNPAID = 'заказ не оплачен'
UNANSWERED = 'СДЭК не подтверждает заказ больше часа'
# How long CDEK may take to register an order; the managers learn of a longer wait
ANSWER_DUE = timedelta(hours=1)
# The rates that CDEK's receipts take, by those of the sellers; a price without VAT has none
VAT_RATES = {
    Contractor.VAT_RATE_NONE: None, Contractor.VAT_RATE_0: 0, Contractor.VAT_RATE_5: 5, Contractor.VAT_RATE_7: 7,
    Contractor.VAT_RATE_10: 10, Contractor.VAT_RATE_22: 22,
}
RUSSIAN_PHONE = re.compile(r'\+7\d{10}')


def ready(order):
    """ Whether the order may ship as far as its payment goes """
    return order.paid or order.payment == Order.PAYMENT_COD


def recipient(order):
    """
    (name, phones) of who takes the parcel: the recipient that staff gave, or the buyer for what they didn't give. A
    recipient's phone goes alone, as CDEK writes to the phones it has.
    """
    phones = [order.recipient_phone] if order.recipient_phone else [order.phone, order.phone_aux]
    return order.recipient_name.strip() or order.name.strip(), [phone for phone in dict.fromkeys(phones) if RUSSIAN_PHONE.fullmatch(phone)]


def price_problem(order, shipment):
    """ Why the order's delivery price is wrong for its payment, chosen since the quote, or None """
    right = suggested_price(order, shipment)
    other = shipment.price_prepaid if right == shipment.price_cod else shipment.price_cod
    if right is not None and right != other and order.delivery_price == other:
        return f'стоимость доставки рассчитана для другой оплаты, должна быть {right:.0f} руб.'
    return None


def problems(order, shipment):
    """ What keeps the order's draft from being registered, for staff """
    account = seller_account(order)
    if account is None:
        return ['у продавца нет аккаунта СДЭК']
    if shipment is None or not shipment.mode:
        return ['не выбран пункт выдачи или адрес']
    if shipment.account_id != account.pk:
        return ['изменился продавец, рассчитайте доставку заново']
    found = []
    if order.status in CLOSED_STATUSES:
        found.append('заказ завершён или отменён')
    if not recipient(order)[0]:
        found.append('не указано имя получателя')
    if not RUSSIAN_PHONE.fullmatch(order.recipient_phone or order.phone):
        found.append('не указан телефон получателя')
    if shipment.mode == Shipment.MODE_DOOR and not order.address.strip():
        found.append('не указан адрес')
    if shipment.tariff_code is None:
        found.append('не выбран тариф')
    try:
        packed(order)
    except ShippingError as error:
        found.append(str(error))
    if not ready(order):
        found.append(UNPAID)
    if shipment.tariff_code is not None:
        price = price_problem(order, shipment)
        if price:
            found.append(price)
    if paid_on_delivery(order) and order.seller.vat_rate not in VAT_RATES:
        found.append('у продавца не указана ставка НДС, которую принимает СДЭК')
    return found


def collected(value, rate):
    """ The sum that CDEK collects from the buyer, with the VAT in it """
    if not value or rate is None:
        return {'value': float(value)}
    vat = (value * rate / (100 + rate)).quantize(KOPECK, rounding=ROUND_HALF_UP)
    return {'value': float(value), 'vat_rate': rate, 'vat_sum': float(vat)}


def payload(order, shipment):
    """ The order as CDEK takes it, see POST /v2/orders """
    on_delivery = paid_on_delivery(order)
    rate = VAT_RATES[order.seller.vat_rate] if on_delivery else None
    name, phones = recipient(order)
    fields = {
        'type': ONLINE_STORE,
        'number': str(order.pk),
        'tariff_code': shipment.tariff_code,
        'shipment_point': shipment_point(shipment.account, order),
        'recipient': {'name': name[:255], 'phones': [{'number': phone} for phone in phones]},
        'packages': cdek_packages(order, lambda price: collected(price if on_delivery else Decimal(0), rate)),
    }
    if shipment.mode == Shipment.MODE_DOOR:
        fields['to_location'] = {'code': shipment.city_code, 'address': order.address.strip()[:255]}
    else:
        fields['delivery_point'] = shipment.point_code
    if on_delivery and order.delivery_price:
        fields['delivery_recipient_cost'] = collected(order.delivery_price, rate)
    return fields


def active_shipment(order):
    """ The locked order's shipment that isn't cancelled, locked too, or None """
    return (Shipment.objects.select_for_update(of=('self',)).select_related('account').filter(order=order)
            .exclude(state=Shipment.STATE_CANCELLED).first())


def queue_registration(shipment):
    """ Has the draft, locked with its order in the current transaction, registered once the transaction commits """
    from .tasks import register_shipment  # which imports this module
    shipment.state = Shipment.STATE_PENDING
    shipment.forget_order()
    shipment.save()
    register_shipment.delay_on_commit(shipment.pk)


def awaits_registration(order):
    """ Whether it is for us to register the order with CDEK: staff haven't typed the number of a CDEK order of theirs """
    return ships_by_cdek(order) and not order.delivery_tracking_number.strip()


def unanswered(shipment):
    """
    Whether the registration of the shipment waits too long: for CDEK to take our request, or, since it did
    (status_at), to check the order. Every reading of a CDEK order saves its shipment, so `updated` tells only the
    first.
    """
    since = shipment.updated if shipment.uuid is None else shipment.status_at
    return shipment.state == Shipment.STATE_PENDING and since is not None and timezone.now() - since > ANSWER_DUE


def without_shipping_alert(alert):
    return '\n'.join(line for line in alert.splitlines() if not line.startswith(ALERT))


def shipping_alert(order):
    """ The locked order's alert, which says first what keeps the order from shipping by CDEK, if anything does now """
    alert = without_shipping_alert(order.alert)
    if not awaits_registration(order):
        return alert
    shipment = active_shipment(order)
    reason = ''
    if shipment is not None and shipment.state == Shipment.STATE_FAILED:
        reason = shipment.errors
    elif shipment is not None and unanswered(shipment):
        reason = UNANSWERED
    elif order.status == Order.STATUS_COLLECTED and (shipment is None or shipment.state == Shipment.STATE_DRAFT):
        found = problems(order, shipment)
        reason = '; '.join(found) if found != [UNPAID] else ''
    if not reason:
        return alert
    line = f'{ALERT}: {" ".join(reason.split())}'
    return with_alert(alert, line if len(line) <= ALERT_LENGTH else f'{line[:ALERT_LENGTH - 1]}…')


def alert_shipping(order_id):
    """ Brings the order's alert up to date with shipping_alert() once the transaction commits """
    from .tasks import update_shipping_alert  # which imports this module
    update_shipping_alert.delay_on_commit(order_id)
