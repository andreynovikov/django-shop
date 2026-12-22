"""
The notices of an order placed from a storefront's cart, whose buyer goes on through the checkout steps: the details,
the delivery and the review (sewingworld/api/checkout.py). The managers' mail waits MANAGER_MAIL_DELAY for the
details, and the buyer's SMS and mail wait BUYER_NOTICE_DELAY, which is longer: the SMS of a new order would confuse a
buyer still choosing the delivery. Completing the checkout sends the notices still waiting at once.

Each notice goes once. A delayed notice is given the delay it waited, and checks with completed_within() whether the
checkout was completed before it: that completion has sent it. The completion locks the order and sends a notice only
while the notice's delay is not over, and completed_within() reads the order under the same lock, so either the
completion has committed by then, or the delay is over when it runs.
"""
from datetime import timedelta

from django.db import transaction

from shop.models import Order

MANAGER_MAIL_DELAY = timedelta(minutes=5)
BUYER_NOTICE_DELAY = timedelta(minutes=30)


def sent_at_completion(order, delay):
    """ Whether completing the order's checkout sent the notice that waits the delay after the order is placed """
    return order.checkout_completed is not None and order.checkout_completed - order.created < delay


def completed_within(order_id, delay):
    """ sent_at_completion() of the order, read with its row locked; delay is in seconds, as the tasks get it """
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=order_id).only('created', 'checkout_completed').first()
        return order is not None and sent_at_completion(order, timedelta(seconds=delay))
