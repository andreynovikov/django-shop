"""
YooKassa (integrations.yookassa): the payment link, the payment notification, which is not signed and is checked against the
payment that YooKassa returns, and the fiscal receipt of a paid order. The SDK's requests to YooKassa are mocked, its
objects are built from the JSON that YooKassa sends. See settings.py on how to run.
"""
import json
from types import SimpleNamespace
from unittest import mock

import requests
from celery.exceptions import Retry
from kombu.utils.json import dumps, loads
from django.contrib.admin.models import LogEntry
from django.contrib.sites.models import Site
from django.test import TestCase
from django.urls import resolve
from yookassa import Configuration
from yookassa.domain.exceptions.bad_request_error import BadRequestError
from yookassa.domain.response import PaymentResponse, ReceiptListResponse

from sewingworld.models import SiteProfile
from shop.models import Contractor, Order, PosTerminal, ShopUser
from integrations.yookassa import configure_yookassa, views
from integrations.yookassa.tasks import get_receipt

from .clients import StorefrontClient, add_storefront_key, signed_in
from .fixtures import add_marketplace_sites, add_product

PREFIX = '/integrations/yookassa/'


class Base(TestCase):
    def setUp(self):
        add_marketplace_sites()
        self.site = Site.objects.get_current()
        SiteProfile.objects.update_or_create(site=self.site, defaults={'yookassa_id': 'site-shop', 'yookassa_key': 'site-key'})
        self.seller = Contractor.objects.create(code='seller', name='ООО Продавец', vat_rate=Contractor.VAT_RATE_20,
                                                tax_system=Contractor.TAX_SYSTEM_GTS,
                                                yookassa_id='seller-shop', yookassa_key='seller-key')
        # Constance refuses the local-memory cache of the tests
        self.enterContext(mock.patch('shop.models.order.config', new=SimpleNamespace(sw_default_seller=self.seller.pk)))
        # The SDK's configuration is global, the code sets it
        self.enterContext(mock.patch.multiple(Configuration, account_id=None, secret_key=None))
        self.system = ShopUser.objects.create(phone='000')
        self.user = ShopUser.objects.create(phone='+79161234567', name='Покупатель')
        self.client.force_login(self.user)
        self.order = Order.objects.create(user=self.user, site=self.site, seller=self.seller, payment=Order.PAYMENT_CARD,
                                          name='Покупатель', phone='+79161234567', delivery_price=500)
        self.order.items.create(product=add_product(1, title='Janome 1225s', price=20000), product_price=20000)

    def account(self):
        return Configuration.account_id, Configuration.secret_key


class UrlTests(TestCase):
    def test_views_are_under_integrations(self):
        for path, view in (('payment/5/', views.payment), ('callback/', views.callback), ('receipt/5/', views.receipt)):
            with self.subTest(path=path):
                self.assertIs(resolve(PREFIX + path).func, view)


class AccountTests(Base):
    def test_site_account_comes_first(self):
        configure_yookassa(self.order)
        self.assertEqual(self.account(), ('site-shop', 'site-key'))

    def test_seller_account_without_site_one(self):
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='', yookassa_key='')
        configure_yookassa(Order.objects.get(pk=self.order.pk))
        self.assertEqual(self.account(), ('seller-shop', 'seller-key'))


class PaymentTests(Base):
    """ The page that the storefront sends the customer to, it redirects to YooKassa's """

    def setUp(self):
        super().setUp()
        self.payments = self.enterContext(mock.patch('integrations.yookassa.views.Payment'))
        self.payments.create.return_value.confirmation.confirmation_url = 'https://yookassa.test/pay'

    def pay(self, order=None):
        return self.client.get(f'{PREFIX}payment/{(order or self.order).pk}/')

    def details(self):
        return self.payments.create.call_args.args[0]

    def test_redirects_to_yookassa(self):
        response = self.pay()
        self.assertEqual((response.status_code, response['Location']), (302, 'https://yookassa.test/pay'))
        details = self.details()
        self.assertEqual(details['amount'], {'value': '20500', 'currency': 'RUB'})
        self.assertEqual(details['receipt']['customer'], {'phone': '+79161234567', 'full_name': 'Покупатель'})
        self.assertEqual(details['receipt']['tax_system_code'], Contractor.TAX_SYSTEM_GTS)
        self.assertEqual([(item['description'], item['amount']['value'], item['vat_code']) for item in details['receipt']['items']],
                         [('Janome 1225s', '20000', Contractor.VAT_RATE_20), ('Доставка', '500', Contractor.VAT_RATE_20)])
        self.assertEqual(details['confirmation'], {'type': 'redirect',
                                                   'return_url': f'https://{self.site.domain}/user/orders/{self.order.pk}/'})
        self.assertEqual(details['metadata'], {'order_id': self.order.pk, 'user_id': self.user.pk})
        self.assertTrue(details['capture'])
        self.assertNotIn('payment_method_data', details)
        self.assertEqual(self.account(), ('site-shop', 'site-key'))
        # a new idempotence key for every link
        self.pay()
        keys = [call.args[1] for call in self.payments.create.call_args_list]
        self.assertNotEqual(keys[0], keys[1])

    def test_email_and_installments(self):
        Order.objects.filter(pk=self.order.pk).update(email='buyer@shop.test', payment=Order.PAYMENT_CREDIT)
        self.pay()
        self.assertEqual(self.details()['receipt']['customer']['email'], 'buyer@shop.test')
        self.assertEqual(self.details()['payment_method_data'], {'type': 'installments'})

    def test_no_delivery_item_when_free(self):
        Order.objects.filter(pk=self.order.pk).update(delivery_price=0)
        self.pay()
        self.assertEqual([item['description'] for item in self.details()['receipt']['items']], ['Janome 1225s'])

    def test_order_of_another_user(self):
        other = Order.objects.create(user=ShopUser.objects.create(phone='+79160000000'), site=self.site, seller=self.seller)
        self.assertEqual(self.pay(other).status_code, 403)
        self.payments.create.assert_not_called()

    def test_needs_login(self):
        self.client.logout()
        response = self.pay()
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(response['Location'], 'https://yookassa.test/pay')
        self.payments.create.assert_not_called()

    def test_yookassa_errors_are_passed_on(self):
        rejected = BadRequestError({'type': 'error', 'id': 'e1', 'code': 'invalid_request', 'description': 'Неверный телефон'})
        failed = requests.Response()
        failed.status_code, failed._content = 502, b'Bad Gateway'
        for error, status, content in ((rejected, 400, 'Неверный телефон'),
                                       (requests.exceptions.HTTPError(response=failed), 502, 'Bad Gateway')):
            with self.subTest(status=status):
                self.payments.create.side_effect = error
                response = self.pay()
                self.assertEqual((response.status_code, response.content.decode()), (status, content))


def payment_data(order, user, **fields):
    """ A payment as YooKassa returns it """
    return {
        'id': 'p1', 'status': 'succeeded', 'paid': True, 'amount': {'value': '20500.00', 'currency': 'RUB'},
        'metadata': {'order_id': str(order.pk), 'user_id': str(user.pk)}, **fields,
    }


class CallbackTests(Base):
    """ YooKassa's notifications aren't signed: the order gets what YooKassa answers about the payment """

    def setUp(self):
        super().setUp()
        self.payments = self.enterContext(mock.patch('integrations.yookassa.views.Payment'))
        self.update = self.enterContext(mock.patch('integrations.yookassa.views.update_order'))
        self.receipt = self.enterContext(mock.patch('integrations.yookassa.views.get_receipt'))
        self.fetched_with = []  # the account the payment is fetched with
        self.payments.find_one.side_effect = lambda payment_id: self.fetched_with.append(self.account()) or self.payment
        self.payment = PaymentResponse(payment_data(self.order, self.user))

    def notify(self, event='payment.succeeded', **fields):
        body = {'type': 'notification', 'event': event, 'object': payment_data(self.order, self.user, **fields)}
        return self.client.post(PREFIX + 'callback/', json.dumps(body), content_type='application/json')

    def history(self):
        return [(entry.user, entry.change_message) for entry in LogEntry.objects.all()]

    def assertRefused(self, response):
        self.assertEqual(response.status_code, 403)
        self.update.delay.assert_not_called()
        self.receipt.delay.assert_not_called()
        self.assertEqual(self.history(), [])

    def test_paid(self):
        self.assertEqual(self.notify().status_code, 200)
        self.payments.find_one.assert_called_once_with('p1')
        self.assertEqual(self.fetched_with, [('site-shop', 'site-key')])
        self.update.delay.assert_called_once_with(self.order.pk, {'paid': True, 'meta': {'yookassa': 'p1'}})
        self.receipt.delay.assert_called_once_with(self.order.pk, 'p1')
        self.assertEqual(self.history(), [(self.system, 'Получено уведомление об оплате')])

    def test_notification_is_not_trusted(self):
        """ A forged notice of a payment that isn't paid changes nothing but the payment id """
        self.payment = PaymentResponse(payment_data(self.order, self.user, status='pending', paid=False))
        self.assertEqual(self.notify().status_code, 200)
        self.update.delay.assert_called_once_with(self.order.pk, {'paid': False, 'meta': {'yookassa': 'p1'}})
        self.receipt.delay.assert_not_called()
        self.assertEqual(self.history(), [])

    def test_canceled(self):
        for details, message in (
            ({'party': 'payment_network', 'reason': 'insufficient_funds'}, 'Оплата отклонена: не хватает денег для оплаты'),
            ({'party': 'payment_network', 'reason': 'something_new'}, 'Оплата отклонена: неизвестная причина'),
            (None, 'Оплата отклонена: неизвестная причина'),
        ):
            with self.subTest(details=details):
                LogEntry.objects.all().delete()
                fields = {'status': 'canceled', 'paid': False}
                if details:
                    fields['cancellation_details'] = details
                self.payment = PaymentResponse(payment_data(self.order, self.user, **fields))
                self.assertEqual(self.notify('payment.canceled', **fields).status_code, 200)
                self.assertEqual(self.update.delay.call_args.args, (self.order.pk, {'paid': False, 'meta': {'yookassa': 'p1'}}))
                self.assertEqual(self.history(), [(self.system, message)])
        # A declined payment gets no receipt: get_receipt() would wait for it for 12 hours, then fail
        self.receipt.delay.assert_not_called()

    def test_paid_order_stays_paid(self):
        """ Another attempt to pay a paid order, declined, leaves it the id of the payment that paid it """
        Order.objects.filter(pk=self.order.pk).update(paid=True, meta={'yookassa': 'p0'})
        self.payment = PaymentResponse(payment_data(self.order, self.user, status='canceled', paid=False))
        self.assertEqual(self.notify('payment.canceled').status_code, 200)
        self.update.delay.assert_called_once_with(self.order.pk, {'paid': True})
        self.receipt.delay.assert_not_called()
        self.assertEqual(self.history(), [])

    def test_former_metadata(self):
        """ Payments made through the former Yandex.Kassa protocol name the order and the customer differently """
        metadata = {'orderNumber': str(self.order.pk), 'CustomerNumber': str(self.user.pk)}
        self.payment = PaymentResponse(payment_data(self.order, self.user, metadata=metadata))
        self.assertEqual(self.notify(metadata=metadata).status_code, 200)
        self.update.delay.assert_called_once_with(self.order.pk, {'paid': True, 'meta': {'yookassa': 'p1'}})

    def test_payment_of_another_order(self):
        """ The notice names this order, YooKassa says the payment is of another """
        other = Order.objects.create(user=self.user, site=self.site, seller=self.seller)
        self.payment = PaymentResponse(payment_data(other, self.user))
        with self.assertLogs('yookassa', 'ERROR'):
            self.assertRefused(self.notify())

    def test_payment_of_another_user(self):
        self.payment = PaymentResponse(payment_data(self.order, ShopUser.objects.create(phone='+79160000000')))
        with self.assertLogs('yookassa', 'ERROR'):
            self.assertRefused(self.notify())

    def test_unknown_order(self):
        with self.assertLogs('yookassa', 'ERROR'):
            self.assertRefused(self.notify(metadata={'order_id': '999999', 'user_id': str(self.user.pk)}))
        self.payments.find_one.assert_not_called()

    def test_empty_body(self):
        self.assertRefused(self.client.post(PREFIX + 'callback/', '', content_type='application/json'))

    def test_only_post(self):
        self.assertEqual(self.client.get(PREFIX + 'callback/').status_code, 405)

    def test_refund_is_ignored(self):
        body = {'type': 'notification', 'event': 'refund.succeeded', 'object': {
            'id': 'r1', 'payment_id': 'p1', 'status': 'succeeded', 'amount': {'value': '500.00', 'currency': 'RUB'}}}
        response = self.client.post(PREFIX + 'callback/', json.dumps(body), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.payments.find_one.assert_not_called()
        self.update.delay.assert_not_called()


def receipts(registration='succeeded'):
    """ The receipts of a payment as YooKassa lists them """
    return ReceiptListResponse({'type': 'list', 'items': [{
        'id': 'r1', 'type': 'payment', 'payment_id': 'p1', 'status': 'succeeded', 'receipt_registration': registration,
        'fiscal_document_number': '3986', 'fiscal_storage_number': '9288000100115785', 'fiscal_attribute': '2617603921',
        'fiscal_provider_id': 'provider', 'registered_at': '2026-11-30T10:00:00.000Z',
        'items': [
            {'description': 'Нитки', 'quantity': 2, 'amount': {'value': '100.40', 'currency': 'RUB'}, 'vat_code': 1},
            {'description': 'Доставка', 'quantity': 1, 'amount': {'value': '500.00', 'currency': 'RUB'}, 'vat_code': 1},
        ],
    }]})


FISCAL_INFO = {
    'providerId': 'provider', 'fnNumber': '9288000100115785', 'date': '2026-11-30T10:00:00.000Z', 'checkType': 'payment',
    'fnDocMark': '2617603921', 'fnDocNumber': '3986', 'registration': 'succeeded',
}
TAXCOM_URL = 'https://receipt.taxcom.ru/v01/show?fp=2617603921&s=701'


class ReceiptViewTests(Base):
    """ The fiscal data of the order's payment, which the storefront shows """

    def setUp(self):
        super().setUp()
        self.receipts = self.enterContext(mock.patch('integrations.yookassa.tasks.Receipt'))
        self.receipts.list.return_value = receipts()
        self.update = self.enterContext(mock.patch('integrations.yookassa.views.update_order'))

    def get(self, order=None):
        return self.client.get(f'{PREFIX}receipt/{(order or self.order).pk}/')

    def test_fiscal_data(self):
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {**FISCAL_INFO, 'sum': 701})  # 2 × 100.40 + 500, rounded
        self.receipts.list.assert_called_once_with({'payment_id': 'p1'})
        self.assertEqual(self.account(), ('site-shop', 'site-key'))
        self.update.delay.assert_called_once_with(self.order.pk, {'meta': {'fiscalInfo': {**FISCAL_INFO, 'sum': 701}}})

    def test_fiscal_data_can_be_saved(self):
        """ What update_order() gets, as the worker decodes it, fits order.meta: a Decimal would not """
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        self.get()
        [(order_id, update)] = [call.args for call in self.update.delay.call_args_list]
        update = loads(dumps(update))
        Order.objects.filter(pk=order_id).update(meta={'yookassa': 'p1', **update['meta']})
        self.assertEqual(Order.objects.get(pk=order_id).meta['fiscalInfo']['sum'], 701)

    def test_nothing_without_a_payment_or_receipt(self):
        for meta, listed in ((None, receipts()), ({'other': 1}, receipts()),
                             ({'yookassa': 'p1'}, ReceiptListResponse({'type': 'list', 'items': []}))):
            with self.subTest(meta=meta):
                Order.objects.filter(pk=self.order.pk).update(meta=meta)
                self.receipts.list.return_value = listed
                response = self.get()
                self.assertEqual((response.status_code, response.json()), (200, {}))
        self.update.delay.assert_not_called()

    def test_receipt_not_registered_yet_is_not_kept(self):
        """ The order's receipt link is made of the kept data: get_receipt() keeps it once registered """
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        self.receipts.list.return_value = receipts('pending')
        response = self.get()
        self.assertEqual(response.json()['registration'], 'pending')
        self.update.delay.assert_not_called()

    def test_order_of_another_user(self):
        other = Order.objects.create(user=ShopUser.objects.create(phone='+79160000000'), site=self.site, seller=self.seller,
                                     meta={'yookassa': 'p1'})
        self.assertEqual(self.get(other).status_code, 403)
        self.receipts.list.assert_not_called()

    def test_needs_login(self):
        self.client.logout()
        self.assertEqual(self.get().status_code, 302)
        self.receipts.list.assert_not_called()


class ReceiptApiTests(Base):
    """ The order page's link to the receipt, looked up at YooKassa while the order doesn't keep it """

    def setUp(self):
        super().setUp()
        add_storefront_key()
        self.client = signed_in(self.user)
        self.receipts = self.enterContext(mock.patch('integrations.yookassa.tasks.Receipt'))
        self.receipts.list.return_value = receipts()
        self.update = self.enterContext(mock.patch('sewingworld.api.orders.update_order'))
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_TAXCOM)

    def get(self, order=None, **meta):
        order = order or self.order
        Order.objects.filter(pk=order.pk).update(paid=meta.pop('paid', True), meta=meta or None)
        return self.client.get(f'/api/v0/orders/{order.pk}/receipt/')

    def test_kept_receipt(self):
        response = self.get(fiscalInfo={**FISCAL_INFO, 'sum': 701}, yookassa='p1')
        self.assertEqual(response.json(), {'url': TAXCOM_URL})
        self.receipts.list.assert_not_called()
        self.update.delay.assert_not_called()

    def test_looked_up_and_kept(self):
        response = self.get(yookassa='p1')
        self.assertEqual(response.json(), {'url': TAXCOM_URL})
        self.receipts.list.assert_called_once_with({'payment_id': 'p1'})
        self.assertEqual(self.account(), ('site-shop', 'site-key'))
        self.update.delay.assert_called_once_with(self.order.pk, {'meta': {'fiscalInfo': {**FISCAL_INFO, 'sum': 701}}})

    def test_none_yet(self):
        for name, meta, listed in (
            ('not registered', {'yookassa': 'p1'}, receipts('pending')),
            ('no receipt', {'yookassa': 'p1'}, ReceiptListResponse({'type': 'list', 'items': []})),
        ):
            with self.subTest(name):
                self.receipts.list.return_value = listed
                self.assertEqual(self.get(**meta).json(), {'url': None})
        self.update.delay.assert_not_called()

    def test_nothing_to_look_up(self):
        for name, meta in (('no payment', {}), ('unpaid', {'yookassa': 'p1', 'paid': False})):
            with self.subTest(name):
                self.assertEqual(self.get(**meta).json(), {'url': None})
        self.receipts.list.assert_not_called()

    def test_order_of_another_user(self):
        other = Order.objects.create(user=ShopUser.objects.create(phone='+79160000000'), site=self.site, seller=self.seller)
        self.assertEqual(self.get(other, yookassa='p1').status_code, 404)
        self.receipts.list.assert_not_called()

    def test_anonymous(self):
        response = StorefrontClient().get(f'/api/v0/orders/{self.order.pk}/receipt/')
        self.assertEqual(response.status_code, 403)


class ReceiptTaskTests(Base):
    """ get_receipt(), queued by the notice of a payment: it waits for YooKassa to register the receipt """

    def setUp(self):
        super().setUp()
        self.receipts = self.enterContext(mock.patch('integrations.yookassa.tasks.Receipt'))
        self.update = self.enterContext(mock.patch('integrations.yookassa.tasks.update_order'))

    def test_saves_fiscal_data(self):
        self.receipts.list.return_value = receipts()
        self.assertEqual(get_receipt.run(self.order.pk, 'p1'), '2617603921')
        self.receipts.list.assert_called_once_with({'payment_id': 'p1'})
        self.assertEqual(self.account(), ('site-shop', 'site-key'))
        self.update.delay.assert_called_once_with(self.order.pk, {'meta': {'fiscalInfo': {**FISCAL_INFO, 'sum': 701}}})

    def test_retries_hourly_until_registered(self):
        for listed in (ReceiptListResponse({'type': 'list', 'items': []}), receipts('pending')):
            with self.subTest(listed=listed), mock.patch.object(get_receipt, 'retry', side_effect=Retry()) as retry:
                self.receipts.list.return_value = listed
                with self.assertRaises(Retry):
                    get_receipt.run(self.order.pk, 'p1')
                retry.assert_called_once_with(countdown=3600, max_retries=12)
        self.update.delay.assert_not_called()
