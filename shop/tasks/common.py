import logging

from django.contrib.sites.models import Site

from celery import current_task

from shop.models import Order

log = logging.getLogger('shop')

# Include the year in SMS dates only when it differs from the current year.
SINGLE_DATE_FORMAT = 'j E'
SINGLE_DATE_FORMAT_WITH_YEAR = 'j E Y'


_default_site = None


def get_default_site():
    global _default_site
    if _default_site is None:
        _default_site = Site.objects.get(domain='www.sewing-world.ru')
    return _default_site


def existing_order(order_id, queryset=Order.objects):
    """
    The order a task was queued for, or None when it has been deleted since: staff delete bad orders in the admin,
    often before a notice delayed for them is due, and such a task finishes without doing anything
    """
    order = queryset.filter(id=order_id).first()
    if order is None:
        log.info('Order %s no longer exists, %s skipped', order_id, getattr(current_task, 'name', 'task'))
    return order
