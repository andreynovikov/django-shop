"""
The cash on delivery that CDEK pays out to the sellers. An order paid on delivery is paid when CDEK's payout arrives,
not when the parcel is handed over (tracking.py leaves `paid` alone).

CDEK lists the registries it paid by their day, each with its CDEK orders and what their customers paid. tasks.sync_payouts()
keeps each line as a CdekPayout and finds its order (payout_order()), and tasks.record_payout() applies it once: the
order becomes paid and "выполнен" when the customer paid what it costs, otherwise the managers get an alert and decide. CDEK shows only
the registries made after the account's keys were first used, so the orders of earlier ones are marked by hand.

CDEK gives the customer the receipt, from a cash register of its own: tasks.fetch_receipt() keeps its fiscal data in the
order that its payout paid, as those of the other receipts are kept (order.meta['fiscalInfo']).
"""
import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import Sum
from django.utils import timezone

from integrations.orders import FULFILLMENT_STATUSES
from shop.models import CdekPayout, Order, Shipment, ShopUser
from shop.models.contractor import CARRIER_RECEIPT
from shop.tasks.workflow import with_alert, write_order

from .client import CdekError, reply_errors, request
from .tracking import BY

logger = logging.getLogger('cdek')

KOPECK = Decimal('0.01')
# A smaller difference between what the customer paid and what the order costs is rounding
ROUNDING = Decimal('1')
# The type of a registry's line about an order; the other one, SAS, is of the services of CDEK's warehouses
ORDER_BASIS = 'ORDER'
RECEIPT = 'CASH_RECEIPT_IN'

# The orders that a payout finishes: those in work, and those handed over. The others, such as canceled or returning
# ones, are left to staff
FINISHED_BY_PAYOUT = (*FULFILLMENT_STATUSES, Order.STATUS_DONE)

PAID_TWICE_ALERT = 'СДЭК: покупатель заплатил при получении, а заказ уже оплачен'
CANCELED_ALERT = 'СДЭК: пришла оплата за отменённый заказ'


def amount(value):
    """ A sum of CDEK's reply, a JSON number, as a Decimal with kopecks; ValueError for anything else """
    try:
        found = Decimal(str(value)).quantize(KOPECK)
    except InvalidOperation:
        raise ValueError(f'{value!r} is no sum') from None
    if not found.is_finite():
        raise ValueError(f'{value!r} is no sum')
    return found


def roubles(value):
    """ A sum for staff: 4820 or 4820.5 """
    return f'{value.normalize():f}'


def registry_payouts(account, registry, day):
    """
    The payouts, not saved, of the orders of the account's registry, which CDEK paid on the day; the lines of one CDEK
    order are one payout
    """
    try:
        paid_on = date.fromisoformat(registry.get('payment_date') or '')
    except ValueError:
        paid_on = day
    payouts = {}
    for line in registry.get('orders') or []:
        if (line.get('basis_type') or ORDER_BASIS) != ORDER_BASIS or not line.get('cdek_number'):
            continue
        number = str(line['cdek_number'])
        paid, transferred = amount(line['payment_sum']), amount(line['transfer_sum'])
        if number in payouts:
            payouts[number].payment_sum += paid
            payouts[number].transfer_sum += transferred
        else:
            payouts[number] = CdekPayout(
                account=account, cdek_number=number, registry_number=registry['registry_number'], payment_date=paid_on,
                payment_order_number=str(registry.get('payment_order_number') or '')[:50], payment_sum=paid,
                transfer_sum=transferred)
    return list(payouts.values())


def read_payouts(account, day):
    """ Saves the payouts of the registries that CDEK paid to the account on the day, unless they are saved already """
    reply = request(account, 'GET', '/v2/registries', query={'date': day.isoformat()})
    if reply is not None and not isinstance(reply, dict):
        raise CdekError('СДЭК не вернул реестры', body=str(reply)[:500])
    registries = (reply or {}).get('registries') or []  # a day without any has no list
    messages, codes = reply_errors(reply)
    if messages and not registries:
        raise CdekError('; '.join(messages), body=str(reply)[:500], codes=codes)
    try:
        payouts = [payout for registry in registries for payout in registry_payouts(account, registry, day)]
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise CdekError(f'СДЭК вернул реестр, который не прочитать: {error!r}', body=str(reply)[:500]) from error
    CdekPayout.objects.bulk_create(payouts, ignore_conflicts=True)


def payout_order(payout):
    """
    The id of the order that the payout is of, or None: one whose shipment has the CDEK number, or one of the seller
    with the number as its tracking code, as an order of the delivery "транспортная компания" has no shipment. Of
    orders that went in one parcel it is the one paid on delivery; a number that still means several means none.
    """
    # two queries, each by its index: the orders are many
    shipped = set(Shipment.objects.filter(account=payout.account_id, cdek_number=payout.cdek_number)
                  .exclude(state=Shipment.STATE_CANCELLED).values_list('order', 'order__payment'))
    typed = set(Order.objects.filter(seller=payout.account.seller_id, delivery_tracking_number=payout.cdek_number,
                                     delivery__in=(Order.DELIVERY_CDEK, Order.DELIVERY_TRANSPORT)).values_list('pk', 'payment'))
    on_delivery = {order for order in shipped | typed if order[1] == Order.PAYMENT_COD}
    for orders in (shipped & on_delivery, on_delivery, shipped, typed):
        if orders:
            return orders.pop()[0] if len(orders) == 1 else None
    return None


def order_payment(order, received):
    """ What the money received on delivery, of all the payouts of the order, changes in it, its fields by name """
    if order.paid and order.payment != Order.PAYMENT_COD:
        return {'alert': with_alert(order.alert, PAID_TWICE_ALERT)}
    total = amount(order.total)
    if abs(received - total) >= ROUNDING:
        text = f'СДЭК: покупатель заплатил {roubles(received)} ₽, а заказ стоит {roubles(total)} ₽'
        return {'alert': with_alert(order.alert, text)}
    fields = {'paid': True}
    if order.status in FINISHED_BY_PAYOUT:
        fields['status'] = Order.STATUS_FINISHED
    if order.status == Order.STATUS_CANCELED:
        fields['alert'] = with_alert(order.alert, CANCELED_ALERT)
    return fields


def apply_payout(order, payout_id):
    """
    Applies the payout to its order, locked in the transaction, unless that is done; one without money, such as of an
    order not handed over, changes nothing. Returns the change message, or 'unchanged'.
    """
    payout = CdekPayout.objects.select_for_update().filter(pk=payout_id, order=order, applied__isnull=True).first()
    if payout is None:
        return 'unchanged'
    payout.applied = timezone.now()
    payout.save(update_fields=['applied'])
    if not payout.payment_sum:
        return 'unchanged'
    received = order.cdek_payouts.filter(applied__isnull=False).aggregate(received=Sum('payment_sum'))['received']
    return write_order(order, order_payment(order, received), {}, ShopUser.objects.system_user(), BY)


def wants_receipt(order):
    """ Whether the order was paid on delivery and has no receipt yet """
    return order.paid and order.payment == Order.PAYMENT_COD and not order.has_fiscal


def receipt_data(reply):
    """
    The fiscal data of the latest receipt that CDEK gave the customer, by its reply to the check's GET, as
    order.meta['fiscalInfo'] keeps them, or None. They are marked as the carrier's (CARRIER_RECEIPT).
    """
    receipts = [receipt for receipt in (reply or {}).get('check_info') or [] if receipt.get('type') == RECEIPT]
    if not receipts:
        return None
    receipt = max(receipts, key=lambda receipt: str(receipt.get('date')))
    return {
        'issuer': CARRIER_RECEIPT,
        'fnNumber': receipt['fiscal_storage_number'],
        'date': receipt['date'],
        'checkType': receipt['type'],
        'fnDocMark': receipt['fiscal_sign'],
        'sum': str(sum((amount(payment['sum']) for payment in receipt['payment_info']), Decimal(0))),
        'fnDocNumber': receipt['document_number'],
    }
