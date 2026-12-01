import logging
from decimal import Decimal, ROUND_HALF_EVEN

from django.db import Error as DatabaseError

from celery import shared_task

from yookassa import Receipt

from integrations import former_names, forward_former_names
from shop.models import Order
from shop.tasks.workflow import update_order

from . import configure_yookassa

logger = logging.getLogger('yookassa')


def fiscal_info(receipt):
    """
    The fiscal data of a receipt that YooKassa registered, as order.meta['fiscalInfo'] keeps it: the admin's order list
    links to the receipt at the fiscal data operator with it. The sum is an integer, as a JSONField can't keep a Decimal.
    """
    total = sum((item.quantity * item.amount.value for item in receipt.items), Decimal('0'))
    return {
        'providerId': receipt.fiscal_provider_id,
        'fnNumber': receipt.fiscal_storage_number,
        'date': receipt.registered_at,
        'checkType': receipt.type,
        'fnDocMark': receipt.fiscal_attribute,
        'sum': int(total.quantize(Decimal('1'), rounding=ROUND_HALF_EVEN)),
        'fnDocNumber': receipt.fiscal_document_number,
        'registration': receipt.receipt_registration
    }


def find_receipt(order):
    """
    The fiscal data of the receipt of the order's YooKassa payment (order.meta['yookassa']), registered or not, or None
    when it has no payment or YooKassa no receipt of it
    """
    payment_id = (order.meta or {}).get('yookassa')
    if not payment_id:
        return None
    configure_yookassa(order)
    receipts = Receipt.list({'payment_id': payment_id})
    if not receipts.items:
        return None
    return fiscal_info(receipts.items[0])


@shared_task(bind=True, autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=60, retry_jitter=False)
def get_receipt(self, order_id, payment_id):
    """ Saves the fiscal data of the payment's receipt in order.meta, once YooKassa has registered it """
    order = Order.objects.get(id=order_id)

    configure_yookassa(order)

    receipts = Receipt.list({'payment_id': payment_id})

    if not receipts.items:
        raise self.retry(countdown=3600, max_retries=12)  # 1 hour

    receipt = receipts.items[0]

    if receipt.receipt_registration != 'succeeded':
        raise self.retry(countdown=3600, max_retries=12)  # 1 hour

    update_order.delay(order.pk, {'meta': {'fiscalInfo': fiscal_info(receipt)}})
    return receipt.fiscal_attribute


# The task's name from before yandex_kassa became integrations.yookassa: receipts still waiting for YooKassa retry
# under it for up to 12 hours after the deploy.
# TODO: remove once the queues have nothing under it
FORMER_NAMES = former_names('yandex_kassa.tasks', get_receipt)
forward_former_names(FORMER_NAMES)
