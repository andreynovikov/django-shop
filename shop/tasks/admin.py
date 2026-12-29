import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.template.defaultfilters import floatformat
from django.template.loader import render_to_string
from django.utils import timezone

from celery import shared_task
from celery.utils.time import get_exponential_backoff_interval, maybe_iso8601, maybe_make_aware

from constance import config

import reviews

from sewingworld.sms import send_sms
from sewingworld.telegram import TelegramError, send_html, send_message

from shop import health
from shop.checkout import completed_within
from shop.models import Order, PriceWatch

from .common import existing_order, get_default_site

log = logging.getLogger('shop')


def new_order_title(order):
    """
    What staff notices call a new order: a reservation (OrderViewSet.reserve()) or an order, one with express delivery
    marked first, so that it stands out among the others (StaffNotification.EXPRESS)
    """
    if order.status == Order.STATUS_RESERVED:
        return 'Резерв'
    if order.delivery == Order.DELIVERY_EXPRESS:
        return 'ЭКСПРЕСС: новый заказ'
    return 'Новый заказ'


def site_note(site):
    """ Names a site other than the main one after the title of a staff notice """
    return '' if site == get_default_site() else f' ({site.domain})'


def manager_emails(site):
    """ The addresses of the site's managers, or of the main site's when it has none """
    profile = getattr(site, 'profile', None)
    emails = profile.manager_emails if profile else ''
    return (emails or get_default_site().profile.manager_emails).split(',')


@shared_task(name='shop.tasks.notify_manager', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def notify_manager(order_id, checkout_delay=None):
    """
    Mails the new order or reservation to the managers of its site, or of the main site when it has none, when
    StaffNotification says so (shop/signals.py). A mail that waited checkout_delay seconds is skipped when completing
    the order's checkout sent it before (shop/checkout.py).
    """
    if checkout_delay is not None and completed_within(order_id, checkout_delay):
        return 'sent at completion'
    order = existing_order(order_id)
    if order is None:
        return

    msg_plain = render_to_string('mail/shop/order_manager.txt', {'order': order})
    msg_html = render_to_string('mail/shop/order_manager.html', {'order': order})

    send_mail(
        f'{new_order_title(order)} №{order_id}{site_note(order.site)}',
        msg_plain,
        config.sw_email_from,
        manager_emails(order.site),
        html_message=msg_html,
    )


# Telegram is not always reachable from the server: staff notices are retried until they are two days old, then they
# are outdated. A notice that waited in the queue as long expires unsent.
TELEGRAM_RETRY_FOR = timedelta(days=2)
TELEGRAM_BACKOFF = 60  # seconds before the first retry, doubled for each next one
TELEGRAM_BACKOFF_MAX = 1800  # seconds between retries at most
TELEGRAM_TASK = {'bind': True, 'max_retries': None,
                 'expires': int(TELEGRAM_RETRY_FOR.total_seconds())}
# Grafana's alerts are outdated sooner: the next one, or the state on its dashboards, tells more by then
ALERTS_RETRY_FOR = timedelta(hours=6)
# An alert posted this much after Grafana sent it says when it came, as a later one may have overtaken it
ALERT_LATE = timedelta(minutes=2)


def post_to_staff(task, text, chat=None, retry_for=TELEGRAM_RETRY_FOR, parse_html=False):
    """
    Posts to the chat, the staff channel by default, as plain text or, with parse_html, as HTML (see send_html). A
    failed post is retried with backoff, or as late as Telegram asks when it limits the rate, while the retry comes
    before the task expires (retry_for after it was queued, if it was queued without an expiry); after that the
    TelegramError fails the task.
    """
    try:
        return send_html(text, chat) if parse_html else send_message(text, chat)
    except TelegramError as e:
        countdown = e.retry_after or get_exponential_backoff_interval(TELEGRAM_BACKOFF, task.request.retries,
                                                                      TELEGRAM_BACKOFF_MAX)
        if task.request.expires:
            expires = maybe_make_aware(maybe_iso8601(task.request.expires))
        else:  # queued before the tasks expired, or run without a worker
            expires = timezone.now() + retry_for
        if timezone.now() + timedelta(seconds=countdown) >= expires:
            raise
        raise task.retry(exc=e, countdown=countdown, expires=expires)


@shared_task(name='shop.tasks.notify_staff', **TELEGRAM_TASK)
def notify_staff(self, text, chat=None):
    """ Posts the text to the staff channel in Telegram, or to another chat """
    return post_to_staff(self, text, chat)


# Not tracked as started, unlike the other tasks (task_track_started): the worker would record the start in the
# database before posting, so that while the database is down every alert the webhook queued would fail unposted.
# Its other rows, failing then, don't stop it (Celery's signals log their receivers' errors).
@shared_task(name='shop.tasks.notify_alerts', bind=True, max_retries=None, track_started=False,
             expires=int(ALERTS_RETRY_FOR.total_seconds()))
def notify_alerts(self, text, received=None):
    """
    Posts an alert of Grafana, which its webhook (sewingworld/grafana.py) received at the ISO time received, or a
    notice of a server error (sewingworld/error_notices.py, without received) to the alerts channel
    (TELEGRAM_ALERTS_CHAT). The text is HTML, as Grafana's Telegram contact point posts it, and goes as plain text if
    Telegram can't parse it. A late alert says when it came.
    """
    if not settings.TELEGRAM_ALERTS_CHAT:  # never to the staff channel, send_message's default
        log.info('TELEGRAM_ALERTS_CHAT is not set, not posted: %s', text)
        return None
    if received:
        received = timezone.localtime(maybe_make_aware(maybe_iso8601(received)))
        if timezone.now() - received > ALERT_LATE:
            text = f'Получено от Grafana {received:%d.%m %H:%M}\n\n{text}'  # first, as Telegram may cut the end
    return post_to_staff(self, text, settings.TELEGRAM_ALERTS_CHAT, ALERTS_RETRY_FOR, parse_html=True)


@shared_task(name='shop.tasks.notify_health', autoretry_for=(Exception,),
             default_retry_delay=60, retry_backoff=True)
def notify_health(notices, raised):
    """
    Tells the managers about problems that shop/health.py raised, or about their end: by mail to the managers of the
    channels (of the main site for checks without an integration, none for the system's), and in the staff channel
    through notify_staff, so that a Telegram failure never repeats the mail. The channels are those checked for
    health notices, or the alerts channel, see health.routes().
    """
    notice = health.render_notice(notices, raised)
    recipients, chat = health.routes(notice)
    if recipients:
        send_mail(notice.subject, notice.mail, config.sw_email_from, recipients)
    if chat is not None:
        notify_staff.delay(notice.telegram, chat)


@shared_task(name='shop.tasks.notify_manager_telegram', **TELEGRAM_TASK)
def notify_manager_telegram(self, order_id):
    """
    Posts a new order or reservation to the staff channel, when StaffNotification says so (shop/signals.py): its
    number, site (unless the main one), total and admin link
    """
    order = existing_order(order_id, Order.objects.select_related('site'))
    if order is None:
        return None
    text = (f'{new_order_title(order)} №{order.id}{site_note(order.site)}\n'
            f'Сумма: {order.total} руб.\n'
            f'https://admin.sewing-world.ru/admin/shop/order/{order.id}/change/')
    return post_to_staff(self, text)


@shared_task(name='shop.tasks.notify_manager_sms', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def notify_manager_sms(order_id, phone):
    """ Texts a manager's phone the number of a new order or reservation, under its title (new_order_title()) """
    order = existing_order(order_id)
    if order is None:
        return None
    return send_sms(phone, f'{new_order_title(order)} №{order_id}')


@shared_task(name='shop.tasks.notify_review_posted', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def notify_review_posted(review_id):
    review = reviews.get_review_model().objects.get(id=review_id)

    msg_plain = render_to_string('mail/reviews/review_posted.txt', {'review': review})

    return send_mail(
        'Новый обзор для %s' % review.content_object,
        msg_plain,
        config.sw_email_from,
        [manager_tuple[1] for manager_tuple in settings.MANAGERS]
    )


def price_watch_notice(watch_id, new):
    """
    What staff notices tell of a customer's watch of a price, or None when it is gone since: the customer stopped it or
    ordered the product
    """
    watch = PriceWatch.objects.select_related('product', 'site', 'user').filter(pk=watch_id).first()
    if watch is None:
        log.info('Price watch %s no longer exists, its notice skipped', watch_id)
        return None
    return {
        'watch': watch,
        'title': f"{'Новый' if new else 'Продлён'} запрос «Хочу дешевле»{site_note(watch.site)}",
        'waits': f"Ждёт цены ниже {floatformat(watch.cost, '-2g')} руб. до {timezone.localtime(watch.expires):%d.%m.%Y}",
        'url': f'https://admin.sewing-world.ru/admin/shop/pricewatch/{watch.pk}/change/',
    }


@shared_task(name='shop.tasks.notify_price_watch', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def notify_price_watch(watch_id, new):
    """
    Mails a watch that a customer started (new) or prolonged to the managers of its site, or of the main site when it
    has none, when StaffNotification says so (shop/signals.py)
    """
    notice = price_watch_notice(watch_id, new)
    if notice is None:
        return None
    return send_mail(
        f"{notice['title']}: {notice['watch'].product}",
        render_to_string('mail/shop/price_watch.txt', notice),
        config.sw_email_from,
        manager_emails(notice['watch'].site),
    )


@shared_task(name='shop.tasks.notify_price_watch_telegram', **TELEGRAM_TASK)
def notify_price_watch_telegram(self, watch_id, new):
    """ Posts the same to the staff channel, without the customer: the mail and the admin name them """
    notice = price_watch_notice(watch_id, new)
    if notice is None:
        return None
    return post_to_staff(self, '\n'.join((notice['title'], str(notice['watch'].product), notice['waits'], notice['url'])))
