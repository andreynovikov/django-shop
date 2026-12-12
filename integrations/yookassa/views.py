import logging
import json
import re

from decimal import Decimal

from django.contrib.admin.models import LogEntry, CHANGE
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import get_object_or_404

from yookassa import Payment
from yookassa.domain.notification import WebhookNotification

from shop.models import Order, ShopUser
from shop.tasks.workflow import update_order

from . import exchange
from .tasks import find_receipt, record_payment


logger = logging.getLogger('yookassa')

CANCELLATION_REASONS = {
    '3d_secure_failed': 'не пройдена аутентификация по 3-D Secure',
    'call_issuer': 'оплата данным платежным средством отклонена по неизвестным причинам',
    'canceled_by_merchant': 'платеж отменен по API при оплате в две стадии',
    'card_expired': 'истек срок действия банковской карты',
    'country_forbidden': 'нельзя заплатить банковской картой, выпущенной в этой стране',
    'deal_expired': 'закончился срок жизни безопасной сделки',
    'expired_on_capture': 'истек срок списания оплаты у двухстадийного платежа',
    'expired_on_confirmation': 'пользователь не подтвердил платеж за время, отведенное на оплату выбранным способом',
    'fraud_suspected': 'платеж заблокирован из-за подозрения в мошенничестве',
    'general_decline': 'причина не детализирована',
    'identification_required': 'превышены ограничения на платежи для кошелька в Яндекс.Деньгах',
    'insufficient_funds': 'не хватает денег для оплаты',
    'internal_timeout': 'технические неполадки на стороне ЮKassa',
    'invalid_card_number': 'неправильно указан номер карты',
    'invalid_csc': 'неправильно указан код CVV2 (CVC2, CID)',
    'issuer_unavailable': 'организация, выпустившая платежное средство, недоступна',
    'loan_application_expired': 'истек срок заполнения заявки на кредит или рассрочку',
    'loan_declined': 'заявка на кредит или рассрочку отклонена банком',
    'loan_declined_by_payer': 'пользователь отказался от кредита или рассрочки',
    'payment_method_limit_exceeded': 'исчерпан лимит платежей для данного платежного средства или вашего магазина',
    'payment_method_restricted': 'запрещены операции данным платежным средством',
    'permission_revoked': 'нельзя провести безакцептное списание, пользователь отозвал разрешение на автоплатежи',
    'unsupported_mobile_operator': 'нельзя заплатить с номера телефона этого мобильного оператора'
}

# YooKassa's payment ids are UUIDs. Nothing else goes to the SDK, which puts the id into the path of its request.
PAYMENT_ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


def log_payment(order, message):
    """ Records what YooKassa told in the order's history under the system user, as update_order() does """
    LogEntry.objects.log_actions(
        user_id=ShopUser.objects.system_user().pk,
        queryset=Order.objects.filter(id=order.id),
        action_flag=CHANGE,
        change_message=message
    )


def roubles(amount):
    return f'{amount:.2f} руб.'


@require_POST
@csrf_exempt
def callback(request):
    """
    YooKassa's notice of a payment. It isn't signed, so the order gets what YooKassa answers about the payment, asked
    with the order's shop account. Only a payment that covers the order makes it paid, and nothing makes a paid order
    unpaid again, whatever order the notices and the updates they queue come in.
    """
    try:
        notification = WebhookNotification(json.loads(request.body))
        if notification.event == 'refund.succeeded':
            return HttpResponse('')
        payment_id = notification.object.id
        metadata = notification.object.metadata or {}
        order_id = int(metadata.get('order_id', metadata.get('orderNumber', '-1')))
    except Exception as e:
        logger.warning('Malformed notice: %r %r', e, request.body[:1000])
        return HttpResponseBadRequest()
    if not isinstance(payment_id, str) or not PAYMENT_ID.fullmatch(payment_id):
        logger.warning('Malformed payment id: %r', payment_id)
        return HttpResponseBadRequest()
    try:
        order = Order.objects.get(pk=order_id)
        # Notification is not signed, so fetch actual payment status from YooKassa
        payment = exchange(order, Payment.find_one, payment_id)
        if str(payment.metadata.get('order_id', payment.metadata.get('orderNumber', '-1'))) != str(order.id):
            raise Exception(f'Payment {payment.id} does not belong to order {order.id}')
        user = ShopUser.objects.get(pk=int(payment.metadata.get('user_id', payment.metadata.get('CustomerNumber', '-1'))))
        if order.user.id != user.id:
            raise Exception(f'Payment {payment.id} is not of the customer of order {order.id}')
        if payment.paid:
            accept_payment(order, payment)
        elif payment.status == 'canceled' and not order.paid:
            # a declined attempt changes nothing: the customer can try again, and it can't undo a payment that went
            # through, whose notice may come later or be applied later
            if payment.cancellation_details:
                reason = CANCELLATION_REASONS.get(payment.cancellation_details.reason, "неизвестная причина")
            else:
                reason = "неизвестная причина"
            log_payment(order, f"Оплата отклонена: {reason}")
    except Exception:
        logger.exception("Failed to process payment status")
        return HttpResponseForbidden()
    return HttpResponse('')


def accept_payment(order, payment):
    """
    Queues the payment that went through to be applied to the order (tasks.apply_payment(), which decides on the order
    as it is then), unless it is the notice of the payment that paid it once more, or the payment was refunded since
    """
    if order.paid and (order.meta or {}).get('yookassa') == payment.id:
        return
    amount = Decimal(str(payment.amount.value))
    refunded = Decimal(str(payment.refunded_amount.value)) if payment.refunded_amount is not None else Decimal(0)
    if refunded > 0:
        # its notice delivered late or once more: what was returned pays for nothing
        log_payment(order, f"Получено уведомление об оплате {roubles(amount)}, возвращённой на {roubles(refunded)}, платёж {payment.id}")
        return
    log_payment(order, f"Получено уведомление об оплате {roubles(amount)}, платёж {payment.id}")
    record_payment.delay(order.pk, payment.id, str(amount))


@login_required
def receipt(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if order.user.id != request.user.id:
        """ This is not the user's order, someone tries to hack us """
        return HttpResponseForbidden()

    fiscal = find_receipt(order)
    if fiscal is None:
        return JsonResponse({})
    # Unlike get_receipt(), it doesn't wait for the receipt to be registered; only a registered one is kept, as the
    # order's receipt link is made of it
    if fiscal['registration'] == 'succeeded':
        update_order.delay(order.pk, {'meta': {'fiscalInfo': fiscal}})

    return JsonResponse(fiscal)
