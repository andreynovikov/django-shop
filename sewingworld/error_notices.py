"""
Server errors that django-server-errors records (the errors app) in the alerts channel of Telegram: an error seen for
the first time, and one that occurs config.sw_error_daily_threshold times in a day, Moscow time, once that day.

The errors app has no signal of its own, but saves an ErrorTrace for each occurrence, in the transaction of its record.
The occurrences of a day are counted in the shared cache, and the notices go through shop.tasks.notify_alerts once the
record commits. Counting never breaks the record: a failure is only logged.
"""
import html
import logging
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from constance import config
from errors.models import ErrorTrace

logger = logging.getLogger('sewingworld')

ADMIN_URL = 'https://admin.sewing-world.ru/admin/errors/error/{}/change/'
MAX_MESSAGE = 500  # characters of the error's message in a notice
COUNTER_TIMEOUT = int(timedelta(days=2).total_seconds())


@receiver(post_save, sender=ErrorTrace, dispatch_uid='sewingworld.error_notices')
def occurrence_recorded(sender, instance, created, raw=False, **kwargs):
    if not created or raw:
        return
    try:
        text = notice(instance)
    except Exception:
        logger.exception('Could not count an occurrence of error %s', instance.error_id)
        return
    if text:
        transaction.on_commit(lambda: post(text), robust=True)


def post(text):
    from shop.tasks.admin import notify_alerts  # the tasks import the models, which aren't ready at import time
    notify_alerts.delay(text)


def notice(trace):
    """ The text to post about the occurrence, or None """
    error = trace.error
    # the recorder makes a new error and its first occurrence with the same time
    first = error.first_seen == trace.created
    threshold = config.sw_error_daily_threshold
    reached = False
    if threshold > 0:
        key = f'errors:daily:{error.pk}:{timezone.localdate(trace.created).isoformat()}'
        cache.add(key, 0, COUNTER_TIMEOUT)
        reached = cache.incr(key) == threshold
    if first:
        return render('Новая ошибка сервера', error, trace)
    if reached:
        return render(f'Ошибка сервера повторилась {threshold} раз за сегодня', error, trace)
    return None


def render(title, error, trace):
    """ Telegram's HTML """
    message = trace.message if len(trace.message) <= MAX_MESSAGE else trace.message[:MAX_MESSAGE - 1] + '…'
    lines = [f'<b>{html.escape(title)}</b>', f'{html.escape(error.name)} в {html.escape(error.source)}']
    if error.location:
        lines.append(f'<code>{html.escape(error.location)}</code>')
    if message:
        lines.append(f'<pre>{html.escape(message)}</pre>')
    lines.append(ADMIN_URL.format(error.pk))
    return '\n'.join(lines)
