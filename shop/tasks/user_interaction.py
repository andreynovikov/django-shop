import logging

from datetime import datetime, timedelta
from decimal import Decimal
from importlib import import_module
from urllib.parse import quote

from django.core import signing
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import EmailValidator
from django.views.decorators.debug import sensitive_variables
from django.conf import settings
from django.db import Error as DatabaseError, transaction
from django.template.defaultfilters import floatformat
from django.template.loader import render_to_string
from django.utils import dateparse, timezone
from django.utils.formats import date_format
from django.utils.text import Truncator
from django.contrib.sites.models import Site

from celery import shared_task

from constance import config

from integrations.unisender import Unisender

from sewingworld.models import SiteProfile
from sewingworld.sms import send_sms
from sewingworld.rupluralize import rupluralize

from shop import email_confirmation
from shop.checkout import completed_within
from shop.models import ShopUser, Basket, ImportRun, Order, PriceWatch, Product, Shipment

from .common import SINGLE_DATE_FORMAT, SINGLE_DATE_FORMAT_WITH_YEAR, existing_order, limited_retry


log = logging.getLogger('shop')


def shop_title(site):
    """ The shop's name that mail of the site's storefront goes under """
    profile = SiteProfile.objects.filter(site=site).first()
    return profile and profile.title or getattr(settings, 'SHOP_OWNER_INFO', {}).get('short_name', '')


def validate_email(email):
    validator = EmailValidator()
    try:
        validator(email)
        return True
    except ValidationError:
        return False


def usable_email(email):
    """
    The address as other services take it, without the spaces around it; '' when it is no address. They refuse the
    whole request over a malformed one, and accounts of the old storefront keep such addresses, which orders copy.
    """
    email = (email or '').strip()
    return email if validate_email(email) else ''


# A postponed mail is checked again after the time it has already waited: 10 minutes, 20, 40 and so on up to 6 hours
MAIL_POSTPONE_FIRST = timedelta(minutes=10)
MAIL_POSTPONE_MAX = timedelta(hours=6)


def confirmed_email(order):
    """ The order's address if it is its buyer's confirmed one: mail goes to confirmed addresses only """
    user = order.user
    if order.email and user.email_verified and user.email.lower() == order.email.lower() and validate_email(order.email):
        return order.email
    return None


def postpone_mail(task, order, since):
    """
    Runs the task again later, while the order's address can still be confirmed: until a confirmation link
    sent when the task first ran would expire. Returns False when there is nothing to wait for.
    """
    if not order.email or not validate_email(order.email):
        return False
    now = timezone.now()
    since = dateparse.parse_datetime(since) if since else now
    if now >= since + email_confirmation.LIFETIME:
        log.info('Order %s: %s is not confirmed, mail %s dropped' % (order.id, order.email, task.name))
        return False
    delay = min(MAIL_POSTPONE_MAX, max(MAIL_POSTPONE_FIRST, now - since))
    # Celery keeps tasks with a countdown in Redis, whose visibility_timeout (8 days) is longer than any delay here
    task.apply_async((order.id,), {'since': since.isoformat()}, countdown=delay.total_seconds())
    return True


def mail_apart(task, order):
    """
    Queues the mail of an order's status as a run of the task of its own, after the task sent the SMS: a run with since
    sends no SMS, so a failure of the mail, which the task retries, doesn't repeat the SMS
    """
    if order.email:
        task.apply_async((order.id,), {'since': timezone.now().isoformat()})


@shared_task(name='shop.tasks.send_message', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def send_message(phone, message):
    return send_sms(phone, message)


@shared_task(name='shop.tasks.send_password', autoretry_for=(Exception,), default_retry_delay=15, retry_backoff=True)
@sensitive_variables()  # the code is in the SMS text down the stack
def send_password(phone, password):
    return send_sms(phone, "Код для доступа на сайт: %s" % password)


@shared_task(name='shop.tasks.send_phone_code', autoretry_for=(Exception,), default_retry_delay=15, retry_backoff=True)
@sensitive_variables()  # the code is in the SMS text down the stack
def send_phone_code(phone, code):
    return send_sms(phone, "Код подтверждения телефона: %s" % code)


@shared_task(name='shop.tasks.send_email_confirmation', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def send_email_confirmation(user_id, email, site_id, phone_verified=None):
    """
    The only mail to an address that is not confirmed yet: it carries just the link that confirms it. The link names
    the phone's state too, which has to be the one at the request (messages queued before it was passed have none):
    a link asked for before the owner's first SMS login must not confirm the address after it.
    """
    user = ShopUser.objects.filter(id=user_id).first()
    if user is None or user.email != email or user.email_verified or not validate_email(email):
        return None  # changed or confirmed since
    if phone_verified is not None and user.phone_verified != phone_verified:
        return None  # the phone proven since
    site = Site.objects.get(id=site_id)
    context = {
        'site': site,
        'site_profile': SiteProfile.objects.filter(site=site).first(),
        'link': email_confirmation.make_link(site, user),
        'lifetime_days': email_confirmation.LIFETIME.days,
    }
    return send_mail(
        'Подтверждение адреса эл.почты',
        render_to_string('mail/shop/email_confirmation.txt', context),
        config.sw_email_from,
        [email],
        html_message=render_to_string('mail/shop/email_confirmation.html', context),
    )


@shared_task(name='shop.tasks.notify_user_order_new_sms', autoretry_for=(Exception,), default_retry_delay=60, retry_backoff=True)
def notify_user_order_new_sms(order_id, password=None, checkout_delay=None):
    """ The SMS of a new order; one that waited checkout_delay seconds is skipped when the checkout's completion sent it """
    if checkout_delay is not None and completed_within(order_id, checkout_delay):
        return 'sent at completion'
    order = existing_order(order_id)
    if order is None:
        return None
    site = order.storefront
    password_text = ""
    if password:
        password_text = " Пароль: %s" % password
    return send_sms(order.phone, "Состояние заказа №%s можно узнать в личном кабинете: https://%s/user/orders/ %s"
                                 % (order_id, site.domain, password_text))


@shared_task(name='shop.tasks.notify_user_order_new_mail', autoretry_for=(Exception,), default_retry_delay=120, retry_backoff=True)
def notify_user_order_new_mail(order_id, since=None, checkout_delay=None):
    """
    The mail of a new order, postponed while the buyer's address isn't confirmed; one that waited checkout_delay
    seconds is skipped when the checkout's completion sent it (shop/checkout.py)
    """
    if checkout_delay is not None and completed_within(order_id, checkout_delay):
        return 'sent at completion'
    order = existing_order(order_id)
    if order is None:
        return None
    email = confirmed_email(order)
    if email is None:
        return 'postponed' if postpone_mail(notify_user_order_new_mail, order, since) else None
    site = order.storefront
    context = {
        'site': site,
        'site_profile': SiteProfile.objects.get(site=site),
        'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
        'order': order,
        # the buyer chose the delivery with its price and the payment, see sewingworld/api/checkout.py
        'priced': (order.delivery == order.DELIVERY_CDEK and order.payment in (order.PAYMENT_CARD, order.PAYMENT_COD)
                   and order.shipments.filter(tariff_code__isnull=False).exclude(state=Shipment.STATE_CANCELLED).exists()),
    }
    msg_plain = render_to_string('mail/shop/order_new.txt', context)
    msg_html = render_to_string('mail/shop/order_new.html', context)

    return send_mail(
        'Ваш заказ №%s принят' % order_id,
        msg_plain,
        config.sw_email_from,
        [email],
        html_message=msg_html,
    )


@shared_task(name='shop.tasks.notify_user_order_collected', autoretry_for=(Exception,), default_retry_delay=120, retry_backoff=True)
def notify_user_order_collected(order_id, since=None):
    order = existing_order(order_id)
    if order is None:
        return None
    site = order.storefront
    if since is None:  # the SMS, once; the mail follows apart
        sent = send_sms(order.phone, "Заказ №%s собран и ожидает оплаты. Перейдите по ссылке, чтобы оплатить заказ: https://%s/user/orders/%s/"
                                     % (order_id, site.domain, order_id))
        mail_apart(notify_user_order_collected, order)
        return sent

    email = confirmed_email(order)
    if email is None:
        return 'postponed' if postpone_mail(notify_user_order_collected, order, since) else None
    context = {
        'site': site,
        'site_profile': SiteProfile.objects.get(site=site),
        'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
        'order': order
    }
    msg_plain = render_to_string('mail/shop/order_collected.txt', context)
    msg_html = render_to_string('mail/shop/order_collected.html', context)

    return send_mail(
        'Оплата заказа №%s' % order_id,
        msg_plain,
        config.sw_email_from,
        [email],
        html_message=msg_html,
    )


@shared_task(name='shop.tasks.notify_user_order_delivered_shop', autoretry_for=(Exception,), retry_backoff=True)
def notify_user_order_delivered_shop(order_id):
    order = existing_order(order_id)
    if order is None:
        return None
    city = order.store.city.name
    address = order.store.address
    name = order.store.name
    send_sms(order.phone, "Ваш заказ доставлен в магазин \"%s\" по адресу %s, %s."
                          " Для получения заказа обратитесь в кассу и назовите номер"
                          " заказа %s." % (name, city, address, order_id))


@shared_task(name='shop.tasks.notify_user_order_delivered', autoretry_for=(Exception,), retry_backoff=True)
def notify_user_order_delivered(order_id, since=None):
    order = existing_order(order_id)
    if order is None:
        return None
    if since is None:  # the SMS, once; the mail follows apart
        if order.delivery == Order.DELIVERY_PICKPOINT:
            title = 'PickPoint'
        else:
            title = 'ТК'
        sent = send_sms(order.phone, "Заказ №%s доставлен в %s: %s" % (order_id, title, order.delivery_info))
        mail_apart(notify_user_order_delivered, order)
        return sent

    email = confirmed_email(order)
    if email is None:
        return 'postponed' if postpone_mail(notify_user_order_delivered, order, since) else None
    site = order.storefront
    context = {
        'site': site,
        'site_profile': SiteProfile.objects.get(site=site),
        'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
        'order': order
    }
    msg_plain = render_to_string('mail/shop/order_delivered.txt', context)
    msg_html = render_to_string('mail/shop/order_delivered.html', context)

    return send_mail(
        'Получение заказа №%s' % order_id,
        msg_plain,
        config.sw_email_from,
        [email],
        html_message=msg_html,
    )


@shared_task(name='shop.tasks.notify_user_review_products', bind=True, autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=300, retry_jitter=False)
def notify_user_review_products(self, order_id, since=None):
    order = existing_order(order_id)
    if order is None:
        return None

    email = confirmed_email(order)
    if email is None:
        return 'postponed' if postpone_mail(notify_user_review_products, order, since) else None
    site = order.storefront
    context = {
        'site': site,
        'title': shop_title(site),
        'order': order
    }
    msg_html = render_to_string('mail/shop/order_review_products.html', context)

    unisender = Unisender(api_key=settings.UNISENDER_KEY)
    result = unisender.sendEmail(email, context['title'], config.sw_email_unisender,
                                 'Оцените товары из заказа №%s' % order_id,
                                 msg_html, settings.UNISENDER_PRODUCT_REVIEW_LIST)

    # https://www.unisender.com/ru/support/api/common/api-errors/
    if unisender.errorMessage:
        if unisender.errorCode in ['retry_later', 'api_call_limit_exceeded_for_api_key', 'api_call_limit_exceeded_for_ip']:
            raise limited_retry(self, countdown=60 * 60 * 2, max_retries=5, exc=Exception(unisender.errorMessage))  # 2 hours
        if unisender.errorCode == 'not_enough_money':
            raise limited_retry(self, countdown=60 * 60 * 24, max_retries=5, exc=Exception(unisender.errorMessage))  # 24 hours
        return unisender.errorMessage

    # recipient errors
    for r in result['result']:
        if 'index' in r and r['index'] == 0:
            if 'errors' in r:
                try:
                    return r['errors'][0]['message']
                except Exception:
                    return str(r['errors'])
            else:
                return r['id']


@shared_task(name='shop.tasks.notify_abandoned_basket', bind=True, autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=3, retry_jitter=False)
def notify_abandoned_basket(self, basket_id, email, phone):
    basket = Basket.objects.filter(id=basket_id).first()
    if basket is None:  # ordered or cleared since the batch queued the notice
        return None

    # Pages of the basket's storefront, which send the link's data to BasketViewSet.restore and clear: a basket
    # belongs to the site it was filled on, and restoring it elsewhere would fill another site's basket
    site = basket.site
    restore_url = f'https://{site.domain}/shop/basket/restore/{basket.link_contents()}/'
    clear_url = f'https://{site.domain}/shop/basket/clear/{signing.Signer().sign(basket.id)}/'

    unisender = Unisender(api_key=settings.UNISENDER_KEY)
    if email:
        context = {
            'site': site,
            'title': shop_title(site),
            'basket': basket,
            'restore_url': restore_url,
            'clear_url': clear_url
        }
        result = unisender.sendEmail(email, context['title'], config.sw_email_unisender,
                                     'Вы забыли оформить заказ',
                                     render_to_string('mail/shop/basket_abandoned.html', context),
                                     settings.UNISENDER_ABANDONED_BASKET_LIST)
        # https://www.unisender.com/ru/support/api/common/api-errors/
        if unisender.errorMessage:
            if unisender.errorCode in ['retry_later', 'api_call_limit_exceeded_for_api_key', 'api_call_limit_exceeded_for_ip']:
                raise limited_retry(self, countdown=60 * 60 * 2, max_retries=5, exc=Exception(unisender.errorMessage))  # 2 hours
            if unisender.errorCode == 'not_enough_money':
                raise limited_retry(self, countdown=60 * 60 * 24, max_retries=5, exc=Exception(unisender.errorMessage))  # 24 hours
            return unisender.errorMessage
        # recipient errors
        for r in result['result']:
            if 'index' in r and r['index'] == 0:
                if 'errors' in r:
                    try:
                        return r['errors'][0]['message']
                    except Exception:
                        return str(r['errors'])
                else:
                    return r['id']
    elif phone:
        result = send_sms(phone, "Вы забыли оформить заказ: %s" % restore_url)
        try:
            return result['descr']
        except Exception:
            return result


@shared_task(name='shop.tasks.notify_abandoned_baskets', autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=3, retry_jitter=False)
def notify_abandoned_baskets(first_try=True):
    """
    Reminds the owners of baskets left with products, by mail to a confirmed address only: of baskets they made
    themselves (not secondary ones) 3 to 4 hours ago on the first try, 3 to 4 days ago on the second.
    """
    SessionStore = import_module(settings.SESSION_ENGINE).SessionStore

    if first_try:
        lt = timezone.now() - timedelta(hours=3)
        gt = lt - timedelta(hours=1)
    else:
        lt = timezone.now() - timedelta(days=3)
        gt = lt - timedelta(days=1)
    baskets = Basket.objects.filter(secondary=False, created__lt=lt, created__gte=gt)
    num = 0
    for basket in baskets.all():
        if basket.items.count() == 0:
            continue

        email = None
        phone = None

        session = SessionStore(session_key=basket.session_id).load()
        uid = session.get('_auth_user_id')
        user = ShopUser.objects.filter(id=uid).first() if uid else None  # a deleted account leaves its sessions
        if user is not None:
            if user.email and user.email_verified:  # not postponed: the second pass, 3 days later, sees it confirmed
                email = user.email
            if user.phone:
                phone = user.phone
        if phone is None and basket.phone:
            phone = basket.phone

        if email:  # SMS reminders are disabled.
            notify_abandoned_basket.delay(basket.id, email, phone)
            num = num + 1
    log.info('Sent notifications for %d abandoned baskets' % num)
    return num


# Two SMS in Cyrillic, in which each has 67 characters
PRICE_DROP_SMS = 134


def product_url(site, product):
    """ The product's page on the storefront of the site; 1C gives some products codes in Cyrillic """
    return f'https://{site.domain}/products/{quote(product.code)}/'


def price_drop_message(site, drops):
    """ The SMS about the drops, [(product, cost before, cost now)]: the product or, of several, how many there are """
    if len(drops) > 1:
        goods = rupluralize(len(drops), 'товар,товара,товаров')
        return f'Снизились цены на {len(drops)} {goods}, за которыми Вы следите: https://{site.domain}/user/watches/'
    [(product, _, cost)] = drops
    price = floatformat(cost, '-2g').replace('\xa0', ' ')
    beginning, ending = f'Цена снизилась до {price} руб.: ', f'. {product_url(site, product)}'
    return beginning + Truncator(product.title).chars(max(20, PRICE_DROP_SMS - len(beginning) - len(ending))) + ending


@shared_task(name='shop.tasks.check_price_watches', autoretry_for=(DatabaseError,), retry_backoff=60, retry_jitter=False)
def check_price_watches():
    """
    Run by beat every hour of the day: tells the customers who watch prices («Хочу дешевле», PriceWatch) of the
    products that got cheaper, whatever changed the price or brought the product back in stock. A customer gets one SMS
    and one mail for all of a site's products. The mail is a task of its own, so that its failure doesn't repeat the SMS.

    While the 1C import runs, prices are new and stock still old: the next run tells of them.
    """
    if ImportRun.running():
        return None
    told = 0
    for found in PriceWatch.dropped():
        user, site = found[0][0].user, found[0][0].site
        with transaction.atomic():
            # Those whose row is held, by the customer ordering the product or another run of the task, are left for
            # the next hour. The cost is read again under the lock: another run may have told of it already.
            locked = PriceWatch.objects.select_for_update(skip_locked=True).in_bulk([watch.pk for watch, _ in found])
            drops = []
            for watch, cost in found:
                current = locked.get(watch.pk)
                if current is not None and current.is_drop(cost):
                    drops.append((watch.product, current.cost, cost))
                    current.cost = cost
                    current.save(update_fields=['cost'])
            if not drops:
                continue
            send_message.delay_on_commit(user.phone, price_drop_message(site, drops))
            if user.email and user.email_verified:
                notify_user_price_drop.delay_on_commit(user.pk, site.pk, [(product.pk, str(before), str(cost)) for product, before, cost in drops])
        told += 1
    log.info('Told %d customers of dropped prices', told)
    return told


@shared_task(name='shop.tasks.notify_user_price_drop', autoretry_for=(Exception,), default_retry_delay=120, retry_backoff=True)
def notify_user_price_drop(user_id, site_id, drops):
    """ The mail about the products that got cheaper, [(product id, cost before, cost now)], see check_price_watches() """
    user = ShopUser.objects.filter(pk=user_id, email_verified=True).first()
    if user is None or not validate_email(user.email):  # deleted or changed since
        return None
    site = Site.objects.get(pk=site_id)
    products = Product.objects.only('code', 'title').in_bulk([product for product, _, _ in drops])
    drops = [{'title': products[pk].title, 'url': product_url(site, products[pk]), 'before': Decimal(before), 'cost': Decimal(cost)}
             for pk, before, cost in drops if pk in products]
    if not drops:
        return None
    context = {
        'site': site,
        'site_profile': SiteProfile.objects.filter(site=site).first(),
        'drops': drops,
    }
    return send_mail(
        'Снизилась цена на товар, за которым Вы следите' if len(drops) == 1 else 'Снизились цены на товары, за которыми Вы следите',
        render_to_string('mail/shop/price_drop.txt', context),
        config.sw_email_from,
        [user.email],
        html_message=render_to_string('mail/shop/price_drop.html', context),
    )


@shared_task(name='shop.tasks.notify_expiring_bonus', autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=3, retry_jitter=False)
def notify_expiring_bonus(phone):
    user = ShopUser.objects.get(phone=phone)
    today = datetime.today()
    base_format = SINGLE_DATE_FORMAT if today.year == user.expiration_date.year else SINGLE_DATE_FORMAT_WITH_YEAR
    text = "Ваши %d %s сгорят %s www.thsm.ru" % (
        user.expiring_bonuses,
        rupluralize(user.expiring_bonuses, "бонус,бонуса,бонусов"),
        date_format(user.expiration_date, format=base_format)
    )
    result = send_sms(user.phone, text, True)
    try:
        return {
            'result': result['descr'],
            'bonuses': user.expiring_bonuses,
            'expiration': date_format(user.expiration_date, format=base_format)
        }
    except Exception:
        return result


@shared_task(name='shop.tasks.notify_expiring_bonuses', autoretry_for=(EnvironmentError, DatabaseError), retry_backoff=3, retry_jitter=False)
def notify_expiring_bonuses():
    """ Users whose more than 500 bonuses expire in 2 weeks, a day's worth of them; the bonus program is retired """
    lt = timezone.now() + timedelta(days=14)
    gt = lt - timedelta(days=1)
    users = ShopUser.objects.filter(expiring_bonuses__gt=500, expiration_date__lt=lt, expiration_date__gte=gt)
    num = 0
    for user in users.all():
        if user.phone:
            notify_expiring_bonus.delay(user.phone)
            num = num + 1
    log.info('Sent notifications for %d expiring bonuses' % num)
    return num
