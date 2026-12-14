import logging

from django.contrib.sites.models import Site

from celery import current_task

from shop.models import Order

log = logging.getLogger('shop')

# Include the year in SMS dates only when it differs from the current year.
SINGLE_DATE_FORMAT = 'j E'
SINGLE_DATE_FORMAT_WITH_YEAR = 'j E Y'


def get_default_site():
    """ The main shop's site, read anew each time: staff change its profile, such as manager emails, while workers run """
    return Site.objects.get(domain='www.sewing-world.ru')


def existing_order(order_id, queryset=Order.objects):
    """
    The order a task was queued for, or None when it has been deleted since: staff delete bad orders in the admin,
    often before a notice delayed for them is due, and such a task finishes without doing anything
    """
    order = queryset.filter(id=order_id).first()
    if order is None:
        log.info('Order %s no longer exists, %s skipped', order_id, getattr(current_task, 'name', 'task'))
    return order
