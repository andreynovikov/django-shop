"""
Payments of orders through YooKassa: whether an order can be paid online, the payment with the receipt that YooKassa
registers with it, and whether a payment covers the order. The API's orders/<id>/pay/ creates them, views.callback()
learns their outcome.
"""
import logging
import uuid
from decimal import Decimal, ROUND_HALF_EVEN
from urllib.parse import urlsplit

from yookassa import Payment

from shop.models import Order
from shop.tasks.user_interaction import usable_email

from . import exchange, has_account

logger = logging.getLogger('yookassa')

KOPECK = Decimal('0.01')
ROUBLE = Decimal('1')

# The payment methods whose orders can be paid online. A bank transfer can be paid by card too, its order page has the
# bill as well (the owner, 2026-12-12). Only credit asks YooKassa for installments.
ONLINE_PAYMENTS = (Order.PAYMENT_CARD, Order.PAYMENT_CREDIT, Order.PAYMENT_TRANSFER)

ALREADY_PAID = 'Заказ уже оплачен'
NOT_COLLECTED = 'Заказ можно будет оплатить, когда он будет собран'
NOT_PAYABLE = 'Этот заказ нельзя оплатить онлайн'


class PaymentRefused(Exception):
    """ The order can't be paid online now; the message is the customer's """


class PaymentFailed(Exception):
    """ YooKassa didn't create the payment """


def refusal(order):
    """
    Why the order can't be paid online now, a message for the customer, or None when it can. It is the only rule: the
    storefronts show the pay button by the API's `payable` and orders/unpaid/, they don't decide it themselves.
    """
    if order.paid:
        return ALREADY_PAID
    if order.payment not in ONLINE_PAYMENTS:
        return NOT_PAYABLE
    if order.status != Order.STATUS_COLLECTED:
        return NOT_COLLECTED
    if order.seller is None or not has_account(order) or order.total <= 0 or receipt_fault(order):
        return NOT_PAYABLE
    return None


def receipt_fault(order):
    """
    Whether the order's receipt can't be made as YooKassa takes it: a position below zero, or positions that don't add
    up to the total, as with a line that has a price and no quantity, or a delivery below zero. Staff correct the order.
    It reads order.items.all(), which a list prefetches.
    """
    positions = [position for item in order.items.all() for position in item.receipt_positions()]
    if order.delivery_price > 0:
        positions.append((1, order.delivery_price.quantize(KOPECK)))
    if any(price < 0 for _, price in positions):
        return True
    return sum((quantity * price for quantity, price in positions), Decimal(0)) != Decimal(order.total).quantize(KOPECK)


def payable(order):
    """ Whether the customer can pay the order online now """
    return refusal(order) is None


def awaiting_payment(queryset):
    """ The orders of the queryset that refusal() may let be paid: what it checks of them in the database """
    return queryset.filter(paid=False, status=Order.STATUS_COLLECTED, payment__in=ONLINE_PAYMENTS)


def receipt_items(order):
    """
    The positions of the payment's receipt, which add up to the order's total to the kopeck. What the buyer gets free,
    such as a gift, isn't among them: YooKassa's rules for receipts want every sum above zero.
    """
    vat_code = order.seller.vat_rate
    items = []
    for item in order.items.select_related('product'):
        description = str(item.product)[:128]
        for quantity, price in item.receipt_positions():
            if not price:
                continue
            items.append({
                'description': description,
                'quantity': quantity,
                'amount': {'value': str(price), 'currency': 'RUB'},
                'vat_code': vat_code,
            })
    if order.delivery_price > 0:
        items.append({
            'description': 'Доставка',
            'quantity': 1,
            'amount': {'value': str(order.delivery_price.quantize(KOPECK)), 'currency': 'RUB'},
            'vat_code': vat_code,
        })
    return items


def return_url(order, url, site):
    """
    The page that YooKassa sends the customer back to: the storefront's, if it is on the request's site or the order's
    storefront, or else the order's page on its storefront
    """
    hosts = {site.domain.lower(), order.storefront.domain.lower()}
    if url:
        try:
            parts = urlsplit(url)
            valid = parts.scheme == 'https' and parts.hostname in hosts and parts.port is None and parts.username is None
        except (TypeError, ValueError, AttributeError):  # not a string, or not an address, such as https://[::1
            valid = False
        if valid:
            return url
        logger.warning('Return address %r of order %s is not on its storefront', str(url)[:200], order.pk)
    return f'https://{order.storefront.domain}/user/orders/{order.id}/'


def create_payment(order, return_to):
    """
    Creates a YooKassa payment of the order with its receipt, a new one on every call, and returns the page to send the
    customer to. Raises PaymentRefused when the order can't be paid online now, PaymentFailed when YooKassa doesn't
    create the payment.
    """
    reason = refusal(order)
    if reason is not None:
        if order.seller is None or not has_account(order):
            logger.error('Order %s has no seller or YooKassa shop account to be paid to', order.pk)
        elif reason == NOT_PAYABLE and order.payment in ONLINE_PAYMENTS and order.total > 0:
            logger.error('The receipt of order %s has a position below zero or does not add up to its total %s',
                         order.pk, order.total)
        raise PaymentRefused(reason)
    items = receipt_items(order)
    amount = sum((Decimal(item['amount']['value']) * item['quantity'] for item in items), Decimal(0))
    details = {
        'amount': {'value': str(amount.quantize(KOPECK)), 'currency': 'RUB'},
        'receipt': {
            'customer': {'phone': order.phone, 'full_name': order.name},
            'tax_system_code': order.seller.tax_system,
            'items': items,
        },
        'confirmation': {'type': 'redirect', 'return_url': return_to},
        'metadata': {'order_id': order.id, 'user_id': order.user_id},
        'capture': True,
        'description': f'Заказ №{order.id}',
    }
    email = usable_email(order.email)
    if email:
        details['receipt']['customer']['email'] = email
    if order.payment == Order.PAYMENT_CREDIT:
        details['payment_method_data'] = {'type': 'installments'}
    # A new idempotence key every time: with the order's own, YooKassa would answer with the same payment for a day,
    # also when it was declined, and the customer couldn't try another card
    try:
        payment = exchange(order, Payment.create, details, str(uuid.uuid4()))
        return payment.confirmation.confirmation_url
    except Exception as e:
        # the SDK's errors: ApiError subclasses with YooKassa's answer, requests' for the connection, and others
        logger.warning('YooKassa did not create a payment of order %s: %r', order.pk, e)
        raise PaymentFailed(str(e)) from e


def mismatch(order, amount):
    """
    How a payment of the amount that went through differs from the order's total: 'short', 'over', or None when it is
    the total, or the total rounded to roubles, which payments created before the receipts were exact to the kopeck
    charged
    """
    total = Decimal(order.total).quantize(KOPECK)
    if amount == total or amount == total.quantize(ROUBLE, rounding=ROUND_HALF_EVEN):
        return None
    return 'short' if amount < total else 'over'
