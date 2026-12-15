import logging

from django.contrib.sites.models import Site

from celery import current_task

from shop.models import Order

log = logging.getLogger('shop')

# Include the year in SMS dates only when it differs from the current year.
SINGLE_DATE_FORMAT = 'j E'
SINGLE_DATE_FORMAT_WITH_YEAR = 'j E Y'


def limited_retry(task, *, max_retries, **options):
    """
    task.retry() with a limit of its own. Celery keeps that max_retries on the task object, which a worker process
    shares between runs, and takes it up for every later autoretry of the task there instead of the task's own limit
    (until a retry that doesn't raise, which never comes): it is dropped again.
    """
    try:
        return task.retry(max_retries=max_retries, **options)
    finally:
        vars(task).pop('override_max_retries', None)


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
