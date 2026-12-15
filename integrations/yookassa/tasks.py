import logging
from decimal import Decimal

from django.db import Error as DatabaseError, transaction

from celery import shared_task
from celery.exceptions import Retry

from yookassa import Receipt

from shop.models import Order, ShopUser
from shop.tasks.admin import notify_staff
from shop.tasks.common import limited_retry
from shop.tasks.workflow import change_locked_order, report_failed_update, update_order, with_alert, write_order

from . import exchange, has_account
from .payments import KOPECK, NOT_PAYABLE, mismatch, refusal

logger = logging.getLogger('yookassa')

# The managers' alerts on payments that don't match the order, see apply_payment()
PAYMENT_SHORT_ALERT = 'Оплата меньше суммы заказа'
PAYMENT_OVER_ALERT = 'Оплата больше суммы заказа'
PAYMENT_REPEATED_ALERT = 'Заказ оплачен повторно'
PAYMENT_AFTER_MARK_ALERT = 'Онлайн-оплата пришла после отметки об оплате'
PAYMENT_CANCELED_ALERT = 'Оплачен отменённый заказ'


def fiscal_info(receipt):
    """
    The fiscal data of a receipt that YooKassa registered, as order.meta['fiscalInfo'] keeps it: the admin's order list
    links to the receipt at the fiscal data operator with it. The sum is a string with kopecks, as the receipt's QR
    code has it, since a JSONField can't keep a Decimal.
    """
    total = sum((item.quantity * item.amount.value for item in receipt.items), Decimal('0'))
    return {
        'providerId': receipt.fiscal_provider_id,
        'fnNumber': receipt.fiscal_storage_number,
        'date': receipt.registered_at,
        'checkType': receipt.type,
        'fnDocMark': receipt.fiscal_attribute,
        'sum': str(total.quantize(KOPECK)),
        'fnDocNumber': receipt.fiscal_document_number,
        'registration': receipt.receipt_registration
    }


def find_receipt(order):
    """
    The fiscal data of the receipt of the order's YooKassa payment (order.meta['yookassa']), registered or not, or None
    when it has no payment, YooKassa no receipt of it, or YooKassa can't be asked now
    """
    payment_id = (order.meta or {}).get('yookassa')
    if not payment_id:
        return None
    try:
        receipts = exchange(order, Receipt.list, {'payment_id': payment_id})
    except Exception as e:
        # a page that waits for the receipt asks again on its next visit
        logger.warning('YooKassa did not list the receipts of order %s: %r', order.pk, e)
        return None
    if not receipts.items:
        return None
    return fiscal_info(receipts.items[0])


@shared_task(bind=True, autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=60, retry_jitter=False)
def get_receipt(self, order_id, payment_id):
    """ Saves the fiscal data of the payment's receipt in order.meta, once YooKassa has registered it """
    order = Order.objects.get(id=order_id)

    receipts = exchange(order, Receipt.list, {'payment_id': payment_id})

    if not receipts.items:
        raise limited_retry(self, countdown=3600, max_retries=12)  # 1 hour

    receipt = receipts.items[0]

    if receipt.receipt_registration != 'succeeded':
        raise limited_retry(self, countdown=3600, max_retries=12)  # 1 hour

    update_order.delay(order.pk, {'meta': {'fiscalInfo': fiscal_info(receipt)}})
    return receipt.fiscal_attribute


@shared_task(name='integrations.yookassa.tasks.record_payment', bind=True, autoretry_for=(DatabaseError,),
             max_retries=12, retry_backoff=300, retry_jitter=False)
def record_payment(self, order_id, payment_id, amount):
    """
    Applies a payment of the amount (a string) that went through to the order, see apply_payment(). It waits while
    a staff member's page holds the order, and the admins get mail when it fails, as with update_order().
    """
    try:
        return change_locked_order(self, order_id, lambda order: apply_payment(order, payment_id, Decimal(amount)))
    except Retry:
        raise
    except Exception as e:
        report_failed_update(self, order_id, e, Payment={'id': payment_id, 'amount': amount})
        raise


def apply_payment(order, payment_id, amount):
    """
    Marks the order paid by the payment that went through when it brings what the order costs, and alerts the managers
    when it doesn't, or when the order is paid already or canceled. The order is locked (order_lock.locked_order())
    and taken as it is now, not as it was when the notice came: another payment may have paid it since, and staff may
    have changed it or its alert. A paid order keeps the id of the payment that paid it, as its receipt is found by it.
    Returns the change message, or 'unchanged'.
    """
    meta = order.meta or {}
    receipt = False
    if order.paid:
        if meta.get('yookassa') == payment_id:
            return 'unchanged'  # the notice of the payment that paid it, once more
        if meta.get('yookassa') or meta.get('fiscalInfo'):
            data = {'alert': with_alert(order.alert, PAYMENT_REPEATED_ALERT)}
        else:
            # Marked paid before the notice was applied, by staff who saw the payment, or who took another one: the
            # payment's receipt is the order's, and the managers check that it wasn't paid twice
            data = {'meta': {'yookassa': payment_id}, 'alert': with_alert(order.alert, PAYMENT_AFTER_MARK_ALERT)}
            receipt = True
    else:
        difference = mismatch(order, amount)
        if difference == 'short':
            data = {'alert': with_alert(order.alert, PAYMENT_SHORT_ALERT)}
        else:
            data = {'paid': True, 'meta': {'yookassa': payment_id}}
            alert = order.alert
            if difference == 'over':
                alert = with_alert(alert, PAYMENT_OVER_ALERT)
            # canceled while the customer was at the bank: the money was taken, the managers refund it
            if order.status == Order.STATUS_CANCELED:
                alert = with_alert(alert, PAYMENT_CANCELED_ALERT)
            if alert != order.alert:
                data['alert'] = alert
            receipt = True
    message = write_order(order, data, {}, ShopUser.objects.system_user(), 'автоматически')
    if receipt:
        transaction.on_commit(lambda: get_receipt.delay(order.pk, payment_id))
    return message


@shared_task(name='integrations.yookassa.tasks.notify_unpayable')
def notify_unpayable(order_id):
    """
    Tells the managers of a collected order to be paid by card or credit that can't be paid online, in the staff
    channel: its page offers no payment and says so (`payable`), and staff set a seller with a YooKassa shop or correct
    the order. A bank transfer has its bill. It runs once the order and its items are saved (shop/signals.py).
    """
    order = Order.objects.select_related('site', 'seller').filter(pk=order_id).first()
    if order is None or order.payment not in (Order.PAYMENT_CARD, Order.PAYMENT_CREDIT) or order.total <= 0:
        return None
    if refusal(order) != NOT_PAYABLE:
        return None
    if order.seller is None:
        reason = 'у заказа нет продавца'
    elif not has_account(order):
        reason = 'ни у сайта, ни у продавца нет магазина ЮKassa'
    else:
        reason = 'в чеке позиция дешевле нуля, или позиции не сходятся с суммой заказа'
    notify_staff.delay(f'Заказ №{order.id} собран, но оплатить его онлайн нельзя: {reason}\n'
                       f'https://admin.sewing-world.ru/admin/shop/order/{order.id}/change/')
    return reason
