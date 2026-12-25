"""
YooKassa (integrations.yookassa): the payment of an order (the API's orders/<id>/pay/), the payment notification, which
is not signed and is checked against the payment that YooKassa returns, and the fiscal receipt of a paid order. The SDK's
requests to YooKassa are mocked, its objects are built from the JSON that YooKassa sends. See settings.py on how to run.
"""
import base64
import json
import socket
import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import requests
from celery.exceptions import Retry
from kombu.utils.json import dumps, loads
from django.contrib.admin.models import LogEntry
from django.contrib.sites.models import Site
from django.core import mail
from django.db import OperationalError
from django.test import TestCase
from django.urls import Resolver404, resolve
from django.utils import timezone
from yookassa import Configuration, Payment, Receipt
from yookassa.domain.exceptions.bad_request_error import BadRequestError
from yookassa.domain.response import PaymentResponse, ReceiptListResponse

from sewingworld.api.orders import PAYMENT_FAILED
from sewingworld.models import SiteProfile
from shop.models import Contractor, Order, PosTerminal, ShopUser
from shop.tasks.admin import notify_staff
from errors.recorder import collect_frames
from integrations.yookassa import account_lock, configure_yookassa, exchange, order_account, views
from integrations.yookassa.payments import ALREADY_PAID, NOT_COLLECTED, NOT_PAYABLE
from integrations.yookassa.tasks import (
    PAYMENT_AFTER_MARK_ALERT, PAYMENT_CANCELED_ALERT, PAYMENT_OVER_ALERT, PAYMENT_REPEATED_ALERT, PAYMENT_SHORT_ALERT, get_receipt,
    notify_unpayable, record_payment,
)

from .clients import StorefrontClient, add_storefront_key, signed_in
from .fixtures import add_product

PREFIX = '/integrations/yookassa/'
PAYMENT_ID = '2f1a3c44-000f-5000-9000-1b2c3d4e5f60'
OTHER_PAYMENT_ID = '2f1a3c44-000f-5000-9000-1b2c3d4e5f61'


def locked_elsewhere():
    """ Whether another thread holds the SDK's account, or would have to wait for it """
    result = []

    def try_lock():
        acquired = account_lock.acquire(blocking=False)
        if acquired:
            account_lock.release()
        result.append(not acquired)

    thread = threading.Thread(target=try_lock)
    thread.start()
    thread.join()
    return result[0]


class Base(TestCase):
    def setUp(self):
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
                                          status=Order.STATUS_COLLECTED, name='Покупатель', phone='+79161234567',
                                          delivery_price=500)
        self.order.items.create(product=add_product(1, title='Janome 1225s', price=20000), product_price=20000)

    def account(self):
        return Configuration.account_id, Configuration.secret_key


class UrlTests(TestCase):
    def test_views_are_under_integrations(self):
        for path, view in (('callback/', views.callback), ('receipt/5/', views.receipt)):
            with self.subTest(path=path):
                self.assertIs(resolve(PREFIX + path).func, view)

    def test_payments_are_made_through_the_api_only(self):
        """ The page that made a payment on a GET is gone: orders/<id>/pay/ checks the order first """
        with self.assertRaises(Resolver404):
            resolve(PREFIX + 'payment/5/')


class AccountTests(Base):
    def test_site_account_comes_first(self):
        configure_yookassa(self.order)
        self.assertEqual(self.account(), ('site-shop', 'site-key'))

    def test_seller_account_without_site_one(self):
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='', yookassa_key='')
        configure_yookassa(Order.objects.get(pk=self.order.pk))
        self.assertEqual(self.account(), ('seller-shop', 'seller-key'))

    def test_seller_account_on_a_site_without_a_profile(self):
        site = Site.objects.create(domain='noprofile.test', name='noprofile')
        configure_yookassa(Order.objects.create(user=self.user, site=site, seller=self.seller))
        self.assertEqual(self.account(), ('seller-shop', 'seller-key'))

    def test_exchange_holds_the_account(self):
        with order_account(self.order):
            self.assertEqual(self.account(), ('site-shop', 'site-key'))
            self.assertTrue(locked_elsewhere())
        self.assertFalse(locked_elsewhere())

    def test_exchange_hides_the_account_from_error_reports(self):
        """
        YooKassa can't be reached: urllib3's frames keep the request's Authorization header, which the errors app's
        ErrorTrace (collect_frames()) must not keep, whatever error the exchange ends with
        """
        token = base64.b64encode(b'site-shop:site-key').decode()

        def listing(params):
            """ An exchange whose error keeps the SDK's, and so the frames of the request """
            try:
                return Receipt.list(params)
            except AttributeError as e:
                raise RuntimeError('YooKassa failed') from e

        def reported(call, *args):
            """
            The frames that the errors app keeps of the error the call ends with, collected at once, as its middleware
            does: assertRaises() clears the frames, the decorator's among them
            """
            try:
                call(*args)
            except RuntimeError as error:
                return collect_frames(error, error.__traceback__)
            self.fail('The exchange succeeded')

        with mock.patch.multiple(Configuration, api_url='https://127.0.0.1:1/v3', max_attempts=1):
            # outside exchange() the report would keep it
            with order_account(self.order):
                bare = reported(listing, {'payment_id': PAYMENT_ID})
            frames = reported(exchange, self.order, listing, {'payment_id': PAYMENT_ID})
        self.assertIn(token, json.dumps([frame['vars'] for frame in bare], default=str))
        self.assertIn('urlopen', [frame['function'] for frame in frames])
        variables = json.dumps([frame['vars'] for frame in frames], default=str)
        self.assertNotIn(token, variables)
        self.assertNotIn('site-key', variables)
        self.assertFalse(locked_elsewhere())

    def test_failed_connection_is_an_os_error(self):
        """ The SDK's own error, an AttributeError, is raised as the connection's, which the tasks retry """
        with mock.patch.multiple(Configuration, api_url='https://127.0.0.1:1/v3', max_attempts=1), \
                self.assertRaises(requests.ConnectionError):
            exchange(self.order, Receipt.list, {'payment_id': PAYMENT_ID})

    def silent_yookassa(self):
        """ A server that takes connections and never answers; returns its API address and the connections it took """
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen()
        server.settimeout(0.1)
        connections = []
        done = threading.Event()

        def accept():
            while not done.is_set():
                try:
                    connections.append(server.accept()[0])
                except TimeoutError:
                    pass

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()

        def stop():
            done.set()
            thread.join()
            for connection in connections:
                connection.close()
            server.close()

        self.addCleanup(stop)
        return f'https://127.0.0.1:{server.getsockname()[1]}/v3', connections

    def test_yookassa_that_doesnt_answer(self):
        """
        The SDK sets no timeout of its own: a request that YooKassa doesn't answer would hold the worker, and the
        account lock with it, for good. It fails in the time that REQUEST_TIMEOUT gives, once: the SDK's retries would
        send a payment again as often as they connect, and take the exchange past uWSGI's harakiri. The silent server
        never completes a TLS handshake, which the connect timeout bounds; over plain HTTP, which the SDK's retries
        aren't mounted on, the request is sent and its answer never comes, which the read timeout bounds.
        """
        url, connections = self.silent_yookassa()
        self.order.site.profile, self.order.seller  # read before the thread, which doesn't see the test's transaction
        details = {'amount': {'value': '100.00', 'currency': 'RUB'}, 'capture': True,
                   'confirmation': {'type': 'redirect', 'return_url': 'https://shop.test/'}}
        for name, api_url, call, args in (
            ('receipts, a GET', url, Receipt.list, ({'payment_id': PAYMENT_ID},)),
            ('payment, a POST', url, Payment.create, (details, str(uuid.uuid4()))),
            ('payment sent, its answer never comes', url.replace('https://', 'http://'), Payment.create,
             (details, str(uuid.uuid4()))),
        ):
            with self.subTest(name):
                connections.clear()
                raised = []

                def ask():
                    try:
                        exchange(self.order, call, *args)
                    except Exception as e:
                        raised.append(e)

                with mock.patch.multiple(Configuration, api_url=api_url, max_attempts=3, timeout=0), \
                        mock.patch('integrations.yookassa.REQUEST_TIMEOUT', (0.5, 0.5)):
                    thread = threading.Thread(target=ask, daemon=True)
                    thread.start()
                    thread.join(10)
                self.assertFalse(thread.is_alive(), 'The request is still waiting')
                [error] = raised
                self.assertIsInstance(error, requests.Timeout)
                self.assertEqual(len(connections), 1)
                self.assertFalse(locked_elsewhere())

    def test_threads_keep_their_accounts(self):
        """
        uWSGI serves requests in several threads of a process, and the SDK's configuration is global to it: each
        exchange runs on its own order's account to the end
        """
        site = Site(domain='other.test')
        site.profile = SiteProfile(yookassa_id='')
        other = Order(site=site, seller=Contractor(yookassa_id='other-shop', yookassa_key='other-key'))
        self.order.site.profile, self.order.seller  # read before the threads, which don't see the test's transaction
        seen = []

        def exchange(order):
            with order_account(order):
                configured = Configuration.account_id
                time.sleep(0.01)  # the request to YooKassa, while the other thread configures
                seen.append((configured, Configuration.account_id))

        threads = [threading.Thread(target=exchange, args=(order,)) for order in (self.order, other) * 5]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(set(seen)), [('other-shop', 'other-shop'), ('site-shop', 'site-shop')])


class PaymentTests(Base):
    """ orders/<id>/pay/: the payment page of YooKassa that the storefront sends the customer to """

    def setUp(self):
        super().setUp()
        add_storefront_key()
        self.client = signed_in(self.user)
        self.payments = self.enterContext(mock.patch('integrations.yookassa.payments.Payment'))
        self.created_with = []  # the account the payment is created with, and whether the exchange held it

        def create(details, key):
            self.created_with.append((self.account(), locked_elsewhere()))
            return SimpleNamespace(confirmation=SimpleNamespace(confirmation_url='https://yookassa.test/pay'))

        self.payments.create.side_effect = create

    def pay(self, order=None, **body):
        return self.client.post(f'/api/v0/orders/{(order or self.order).pk}/pay/', body, format='json')

    def details(self):
        return self.payments.create.call_args.args[0]

    def receipt(self):
        return [(item['description'], item['quantity'], item['amount']['value']) for item in self.details()['receipt']['items']]

    def test_payment_page(self):
        response = self.pay()
        self.assertEqual((response.status_code, response.json()), (200, {'location': 'https://yookassa.test/pay'}))
        details = self.details()
        self.assertEqual(details['amount'], {'value': '20500.00', 'currency': 'RUB'})
        self.assertEqual(details['receipt']['customer'], {'phone': '+79161234567', 'full_name': 'Покупатель'})
        self.assertEqual(details['receipt']['tax_system_code'], Contractor.TAX_SYSTEM_GTS)
        self.assertEqual(self.receipt(), [('Janome 1225s', 1, '20000.00'), ('Доставка', 1, '500.00')])
        self.assertEqual({item['vat_code'] for item in details['receipt']['items']}, {Contractor.VAT_RATE_20})
        self.assertEqual(details['confirmation'], {'type': 'redirect',
                                                   'return_url': f'https://{self.site.domain}/user/orders/{self.order.pk}/'})
        self.assertEqual(details['metadata'], {'order_id': self.order.pk, 'user_id': self.user.pk})
        self.assertTrue(details['capture'])
        self.assertNotIn('payment_method_data', details)
        self.assertEqual(self.created_with, [(('site-shop', 'site-key'), True)])
        # a new idempotence key for every payment, or a declined one would be returned again
        self.pay()
        keys = [call.args[1] for call in self.payments.create.call_args_list]
        self.assertNotEqual(keys[0], keys[1])

    def test_email_and_installments(self):
        Order.objects.filter(pk=self.order.pk).update(email='buyer@shop.test', payment=Order.PAYMENT_CREDIT)
        self.pay()
        self.assertEqual(self.details()['receipt']['customer']['email'], 'buyer@shop.test')
        self.assertEqual(self.details()['payment_method_data'], {'type': 'installments'})

    def test_email_of_the_old_storefront(self):
        """ Accounts of the old storefront keep addresses with spaces around them, or no address at all, which orders copy """
        for email, receipt_email in ((' buyer@shop.test ', 'buyer@shop.test'), ('buyer@shop,test', None)):
            with self.subTest(email=email):
                Order.objects.filter(pk=self.order.pk).update(email=email)
                self.pay()
                self.assertEqual(self.details()['receipt']['customer'].get('email'), receipt_email)

    def test_bank_transfer_can_be_paid_by_card(self):
        """ The order page has the bill as well """
        Order.objects.filter(pk=self.order.pk).update(payment=Order.PAYMENT_TRANSFER)
        self.assertEqual(self.pay().status_code, 200)
        self.assertEqual(self.details()['amount']['value'], '20500.00')
        self.assertNotIn('payment_method_data', self.details())

    def test_seller_account_without_site_one(self):
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='', yookassa_key='')
        self.assertEqual(self.pay().status_code, 200)
        self.assertEqual(self.created_with, [(('seller-shop', 'seller-key'), True)])

    def test_seller_account_on_a_site_without_a_profile(self):
        site = Site.objects.create(domain='noprofile.test', name='noprofile')
        Order.objects.filter(pk=self.order.pk).update(site=site)
        self.assertEqual(self.pay().status_code, 200)
        self.assertEqual(self.created_with, [(('seller-shop', 'seller-key'), True)])

    def test_receipt_that_doesnt_add_up_to_the_total(self):
        """ A delivery below zero, or a line with a price and no quantity: staff correct the order first """
        for name, change in (
            ('delivery below zero', lambda: Order.objects.filter(pk=self.order.pk).update(delivery_price=-100)),
            ('line without a quantity', lambda: self.order.items.create(product_id=1, product_price=300, quantity=0, total=300)),
        ):
            with self.subTest(name):
                change()
                with self.assertLogs('yookassa', 'ERROR'):
                    response = self.pay()
                self.assertEqual((response.status_code, response.json()), (409, {'detail': NOT_PAYABLE}))
                Order.objects.filter(pk=self.order.pk).update(delivery_price=500)
        self.payments.create.assert_not_called()

    def test_no_delivery_item_when_free(self):
        Order.objects.filter(pk=self.order.pk).update(delivery_price=0)
        self.pay()
        self.assertEqual(self.receipt(), [('Janome 1225s', 1, '20000.00')])

    def test_receipt_adds_up_to_the_amount(self):
        """
        The parts of a set that come several to a set have the line's sum in total and the discount for the whole
        line, as in SetOrderTests: their unit price is what the line costs over its quantity, and a sum that doesn't
        divide evenly becomes two positions a kopeck apart. YooKassa refuses a receipt that doesn't add up.
        """
        self.order.items.all().delete()
        self.order.items.create(product=add_product(11, title='Машина'), product_price=600, quantity=2, val_discount=60)
        self.order.items.create(product=add_product(12, title='Лапка'), product_price=200, quantity=4, total=800, val_discount=80)
        self.order.items.create(product=add_product(13, title='Нитки'), product_price=Decimal('333.33'), quantity=3, total=1000)
        self.assertEqual([item.cost for item in self.order.items.all()], [540, 180, Decimal('333.33')])
        self.pay()
        self.assertEqual(self.receipt(), [('Машина', 2, '540.00'), ('Лапка', 4, '180.00'),
                                          ('Нитки', 2, '333.33'), ('Нитки', 1, '333.34'), ('Доставка', 1, '500.00')])
        self.assertEqual(self.details()['amount']['value'], '3300.00')
        self.assertEqual(Order.objects.get(pk=self.order.pk).total, Decimal('3300.00'))

    def test_receipt_without_what_is_free(self):
        """ YooKassa wants sums above zero, and a gift must not keep the buyer from paying """
        self.order.items.create(product=add_product(11, title='Зажимы'), product_price=2880, pct_discount=100, quantity=2)
        self.order.items.create(product=add_product(12, title='Иглы'), product_price=0)
        self.pay()
        self.assertEqual(self.receipt(), [('Janome 1225s', 1, '20000.00'), ('Доставка', 1, '500.00')])
        self.assertEqual(self.details()['amount']['value'], '20500.00')

    def test_wholesale_kopecks_are_charged(self):
        Order.objects.filter(pk=self.order.pk).update(delivery_price=Decimal('500.40'))
        self.order.items.update(product_price=Decimal('19999.99'))
        self.pay()
        self.assertEqual(self.details()['amount']['value'], '20500.39')
        self.assertEqual(self.receipt(), [('Janome 1225s', 1, '19999.99'), ('Доставка', 1, '500.40')])

    def test_return_address_on_the_storefront(self):
        domain = self.site.domain
        for url, kept in (
            (f'https://{domain}/user/orders/{self.order.pk}/?from=list', True),
            (f'https://{domain.upper()}/user/orders/', True),
            ('https://evil.test/', False),
            (f'http://{domain}/user/orders/', False),
            (f'https://{domain}:8443/user/orders/', False),
            (f'https://someone@{domain}/', False),
            (f'https://{domain}.evil.test/', False),
            ('javascript:alert(1)', False),
            ('https://[::1', False),  # urlsplit() refuses it
            (12345, False),
        ):
            with self.subTest(url=url):
                if kept:
                    self.pay(return_url=url)
                else:
                    with self.assertLogs('yookassa', 'WARNING'):
                        self.pay(return_url=url)
                expected = url if kept else f'https://{domain}/user/orders/{self.order.pk}/'
                self.assertEqual(self.details()['confirmation']['return_url'], expected)

    def test_orders_that_cant_be_paid_online(self):
        site = Site.objects.create(domain='noaccount.test', name='noaccount')
        SiteProfile.objects.create(site=site)
        no_account = Contractor.objects.create(code='cash', name='Наличные')
        for name, fields, message in (
            ('paid', {'paid': True}, ALREADY_PAID),
            ('cash on delivery', {'payment': Order.PAYMENT_COD}, NOT_PAYABLE),
            ('new', {'status': Order.STATUS_NEW}, NOT_COLLECTED),
            ('delivered', {'status': Order.STATUS_DONE}, NOT_COLLECTED),
            ('without a seller', {'seller': None}, NOT_PAYABLE),
            ('without an account', {'site': site, 'seller': no_account}, NOT_PAYABLE),
            ('free', {'delivery_price': 0}, NOT_PAYABLE),
        ):
            with self.subTest(name):
                order = Order.objects.create(user=self.user, **{'site': self.site, 'seller': self.seller,
                                                                'payment': Order.PAYMENT_CARD,
                                                                'status': Order.STATUS_COLLECTED, **fields})
                if name == 'free':
                    order.items.create(product_id=1, product_price=0)
                else:
                    order.items.create(product_id=1, product_price=20000)
                if name in ('without a seller', 'without an account'):
                    with self.assertLogs('yookassa', 'ERROR'):
                        response = self.pay(order)
                else:
                    response = self.pay(order)
                self.assertEqual((response.status_code, response.json()), (409, {'detail': message}))
        self.payments.create.assert_not_called()

    def test_order_of_another_user(self):
        other = Order.objects.create(user=ShopUser.objects.create(phone='+79160000000'), site=self.site, seller=self.seller,
                                     payment=Order.PAYMENT_CARD, status=Order.STATUS_COLLECTED)
        self.assertEqual(self.pay(other).status_code, 404)
        self.payments.create.assert_not_called()

    def test_needs_login(self):
        response = StorefrontClient().post(f'/api/v0/orders/{self.order.pk}/pay/', {}, format='json')
        self.assertEqual(response.status_code, 403)
        self.payments.create.assert_not_called()

    def test_yookassa_failures(self):
        """ YooKassa's description is for developers: the customer is told the payment failed, the log keeps it """
        rejected = BadRequestError({'type': 'error', 'id': 'e1', 'code': 'invalid_request', 'description': 'Receipt is missing or illegal'})
        failed = requests.Response()
        failed.status_code, failed._content = 502, b'Bad Gateway'
        for error in (rejected, requests.exceptions.HTTPError(response=failed), requests.exceptions.ConnectionError('reset'),
                      AttributeError("'NoneType' object has no attribute 'confirmation_url'")):
            with self.subTest(error=type(error).__name__):
                self.payments.create.side_effect = error
                with self.assertLogs('yookassa', 'WARNING') as logs:
                    response = self.pay()
                self.assertEqual((response.status_code, response.json()), (502, {'detail': PAYMENT_FAILED}))
                self.assertIn(type(error).__name__, logs.output[0])
        self.assertFalse(locked_elsewhere())


def payment_data(order, user, **fields):
    """ A payment as YooKassa returns it """
    return {
        'id': PAYMENT_ID, 'status': 'succeeded', 'paid': True, 'amount': {'value': '20500.00', 'currency': 'RUB'},
        'metadata': {'order_id': str(order.pk), 'user_id': str(user.pk)}, **fields,
    }


class CallbackTests(Base):
    """
    YooKassa's notifications aren't signed: the order gets what YooKassa answers about the payment. The notice queues
    record_payment(), which decides on the order as it is when it runs, see apply().
    """

    def setUp(self):
        super().setUp()
        self.payments = self.enterContext(mock.patch('integrations.yookassa.views.Payment'))
        self.record = self.enterContext(mock.patch('integrations.yookassa.views.record_payment'))
        self.receipt = self.enterContext(mock.patch('integrations.yookassa.tasks.get_receipt'))
        self.fetched_with = []  # the account the payment is fetched with, and whether the exchange held it
        self.payments.find_one.side_effect = lambda payment_id: self.fetched_with.append((self.account(), locked_elsewhere())) or self.payment
        self.payment = PaymentResponse(payment_data(self.order, self.user))

    def notify(self, event='payment.succeeded', **fields):
        body = {'type': 'notification', 'event': event, 'object': payment_data(self.order, self.user, **fields)}
        return self.post(json.dumps(body))

    def post(self, body):
        return self.client.post(PREFIX + 'callback/', body, content_type='application/json')

    def paid_with(self, value, **fields):
        self.payment = PaymentResponse(payment_data(self.order, self.user, amount={'value': value, 'currency': 'RUB'}, **fields))

    def history(self):
        return [(entry.user, entry.change_message) for entry in LogEntry.objects.order_by('pk')]

    def queued(self):
        return [call.args for call in self.record.delay.call_args_list]

    def apply(self):
        """ Runs the payments queued so far as the worker does, in turn, and returns the change messages """
        queued = self.queued()
        self.record.delay.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            return [record_payment.apply(args=args).get() for args in queued]

    def state(self):
        order = Order.objects.get(pk=self.order.pk)
        return order.paid, order.meta, order.alert

    def noticed(self, amount='20500.00', payment_id=PAYMENT_ID):
        return (self.system, f'Получено уведомление об оплате {amount} руб., платёж {payment_id}')

    def assertRefused(self, response, status=403):
        self.assertEqual(response.status_code, status)
        self.record.delay.assert_not_called()
        self.assertEqual(self.history(), [])

    def test_paid(self):
        self.assertEqual(self.notify().status_code, 200)
        self.payments.find_one.assert_called_once_with(PAYMENT_ID)
        self.assertEqual(self.fetched_with, [(('site-shop', 'site-key'), True)])
        self.assertEqual(self.queued(), [(self.order.pk, PAYMENT_ID, '20500.00')])
        self.assertEqual(self.history(), [self.noticed()])
        self.assertEqual(self.apply(), ['оплачен: True; meta: yookassa'])
        self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, ''))
        self.receipt.delay.assert_called_once_with(self.order.pk, PAYMENT_ID)
        self.assertEqual(self.history(), [self.noticed(), (self.system, 'оплачен: True; meta: yookassa')])

    def test_seller_account_without_site_one(self):
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='', yookassa_key='')
        self.assertEqual(self.notify().status_code, 200)
        self.assertEqual(self.fetched_with, [(('seller-shop', 'seller-key'), True)])

    def test_notification_is_not_trusted(self):
        """ A forged notice of a payment that isn't paid changes nothing """
        self.payment = PaymentResponse(payment_data(self.order, self.user, status='pending', paid=False))
        self.assertRefused(self.notify(), status=200)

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
                self.assertEqual(self.history(), [(self.system, message)])
        # A declined attempt changes nothing in the order: it could undo a payment that went through. It has no receipt
        # either, get_receipt() would wait for it for 12 hours, then fail.
        self.record.delay.assert_not_called()

    def test_paid_order_stays_paid(self):
        """ Another attempt to pay a paid order, declined, leaves the order as it is """
        Order.objects.filter(pk=self.order.pk).update(paid=True, meta={'yookassa': OTHER_PAYMENT_ID})
        self.payment = PaymentResponse(payment_data(self.order, self.user, status='canceled', paid=False))
        self.assertRefused(self.notify('payment.canceled'), status=200)

    def test_notice_repeated(self):
        """ YooKassa sends the notice of the payment that paid the order again """
        Order.objects.filter(pk=self.order.pk).update(paid=True, meta={'yookassa': PAYMENT_ID})
        self.assertRefused(self.notify(), status=200)

    def test_notice_repeated_before_it_is_applied(self):
        self.notify()
        self.notify()
        self.assertEqual(self.apply(), ['оплачен: True; meta: yookassa', 'unchanged'])
        self.receipt.delay.assert_called_once_with(self.order.pk, PAYMENT_ID)

    def test_paid_twice(self):
        """ Another payment of a paid order went through: the managers refund it """
        Order.objects.filter(pk=self.order.pk).update(paid=True, meta={'yookassa': OTHER_PAYMENT_ID}, alert='Позвонить')
        self.assertEqual(self.notify().status_code, 200)
        self.apply()
        self.assertEqual(self.state(), (True, {'yookassa': OTHER_PAYMENT_ID}, f'{PAYMENT_REPEATED_ALERT}\nПозвонить'))
        self.receipt.delay.assert_not_called()
        self.assertEqual(self.history()[0], self.noticed())

    def test_second_payment_before_the_first_is_applied(self):
        """
        The order is paid twice, and both notices come before the first payment is applied, as while a staff page holds
        the order: the second payment still alerts the managers, and the order keeps the first one's receipt
        """
        self.notify()
        self.payment = PaymentResponse(payment_data(self.order, self.user, id=OTHER_PAYMENT_ID))
        self.notify(id=OTHER_PAYMENT_ID)
        self.apply()
        self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, PAYMENT_REPEATED_ALERT))
        self.receipt.delay.assert_called_once_with(self.order.pk, PAYMENT_ID)
        # the history tells the payments apart
        self.assertEqual(self.history()[:2], [self.noticed(), self.noticed(payment_id=OTHER_PAYMENT_ID)])

    def test_marked_paid_before_the_notice(self):
        """
        Staff marked the order paid before its payment was applied: the payment's receipt is the order's, and the
        managers check that the order wasn't paid another way as well. A receipt of another payment, at a courier's
        terminal, makes it a payment twice.
        """
        Order.objects.filter(pk=self.order.pk).update(paid=True)
        self.notify()
        self.apply()
        self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, PAYMENT_AFTER_MARK_ALERT))
        self.receipt.delay.assert_called_once_with(self.order.pk, PAYMENT_ID)

        Order.objects.filter(pk=self.order.pk).update(meta={'fiscalInfo': FISCAL_INFO}, alert='')
        self.receipt.reset_mock()
        self.notify()
        self.apply()
        self.assertEqual(self.state(), (True, {'fiscalInfo': FISCAL_INFO}, PAYMENT_REPEATED_ALERT))
        self.receipt.delay.assert_not_called()

    def test_payment_short_of_the_total(self):
        """ The total went up after the payment was made: the order stays unpaid, the managers sort it out """
        self.paid_with('20000.00')
        self.assertEqual(self.notify().status_code, 200)
        self.apply()
        self.assertEqual(self.state(), (False, None, PAYMENT_SHORT_ALERT))
        self.receipt.delay.assert_not_called()
        self.assertEqual(self.history()[0], self.noticed('20000.00'))

    def test_payment_over_the_total(self):
        self.paid_with('21000.00')
        self.assertEqual(self.notify().status_code, 200)
        self.apply()
        self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, PAYMENT_OVER_ALERT))
        self.receipt.delay.assert_called_once_with(self.order.pk, PAYMENT_ID)

    def test_alert_as_staff_left_it(self):
        """ The alert line is added to the alert as it is when the payment is applied, not when its notice came """
        Order.objects.filter(pk=self.order.pk).update(alert='Позвонить')
        self.paid_with('20000.00')
        self.notify()
        Order.objects.filter(pk=self.order.pk).update(alert='Перезвонить завтра')
        self.apply()
        self.assertEqual(self.state()[2], f'{PAYMENT_SHORT_ALERT}\nПерезвонить завтра')

    def test_payment_rounded_to_roubles(self):
        """ Payments made before the receipts were exact to the kopeck charged the total rounded to roubles """
        Order.objects.filter(pk=self.order.pk).update(delivery_price=Decimal('500.40'))
        self.assertEqual(self.notify().status_code, 200)
        self.apply()
        self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, ''))

    def test_totals_with_kopecks(self):
        """ Payments are exact to the kopeck now: the total matches, a kopeck short or over doesn't """
        for delivery, value, alert in (
            ('500.01', '20500.01', ''),
            ('500.40', '20500.40', ''),
            ('500.50', '20500.50', ''),
            ('500.99', '20500.99', ''),
            ('500.40', '20500.39', PAYMENT_SHORT_ALERT),
            ('500.99', '20500.98', PAYMENT_SHORT_ALERT),
            ('500.01', '20500.02', PAYMENT_OVER_ALERT),
            ('500.40', '20500.43', PAYMENT_OVER_ALERT),
            ('500.50', '20501.00', PAYMENT_OVER_ALERT),  # rounded half to even, a former payment was 20500
            ('500.99', '20501.00', ''),  # the total rounded to roubles, as a former payment
        ):
            with self.subTest(total=f'205{delivery[1:]}', paid=value):
                Order.objects.filter(pk=self.order.pk).update(delivery_price=Decimal(delivery), paid=False, meta=None, alert='')
                self.paid_with(value)
                self.assertEqual(self.notify().status_code, 200)
                self.apply()
                paid = alert != PAYMENT_SHORT_ALERT
                self.assertEqual(self.state(), (paid, {'yookassa': PAYMENT_ID} if paid else None, alert))

    def test_canceled_order_paid(self):
        """
        The customer paid while staff canceled the order: the payment went through, so the order is paid and gets its
        receipt, and the managers refund it or bring the order back
        """
        Order.objects.filter(pk=self.order.pk).update(status=Order.STATUS_CANCELED)
        self.assertEqual(self.notify().status_code, 200)
        self.apply()
        self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, PAYMENT_CANCELED_ALERT))
        self.receipt.delay.assert_called_once_with(self.order.pk, PAYMENT_ID)
        # and over its total as well
        Order.objects.filter(pk=self.order.pk).update(paid=False, meta=None, alert='')
        self.paid_with('21000.00')
        self.notify()
        self.apply()
        self.assertEqual(self.state()[2], f'{PAYMENT_CANCELED_ALERT}\n{PAYMENT_OVER_ALERT}')

    def test_refunded_payment(self):
        """ The notice of a payment that was refunded since, delivered late or once more, pays for nothing """
        self.paid_with('20500.00', refunded_amount={'value': '20500.00', 'currency': 'RUB'})
        self.assertEqual(self.notify().status_code, 200)
        self.record.delay.assert_not_called()
        self.assertEqual(self.history(), [(self.system, 'Получено уведомление об оплате 20500.00 руб., возвращённой на '
                                                        f'20500.00 руб., платёж {PAYMENT_ID}')])

    def test_notices_in_any_order(self):
        """ Both the success and a declined attempt were noticed while the order was unpaid, in either order """
        canceled = PaymentResponse(payment_data(self.order, self.user, id=OTHER_PAYMENT_ID, status='canceled', paid=False))
        succeeded = self.payment
        for notices in ((succeeded, canceled), (canceled, succeeded)):
            with self.subTest(first=notices[0].status):
                Order.objects.filter(pk=self.order.pk).update(paid=False, meta=None)
                for payment in notices:
                    self.payment = payment
                    self.assertEqual(self.notify(id=payment.id).status_code, 200)
                self.apply()
                self.assertEqual(self.state(), (True, {'yookassa': PAYMENT_ID}, ''))

    def test_waits_while_a_staff_page_holds_the_order(self):
        """ As update_order() does: the last attempt takes the lock, see test_order_lock """
        staff = ShopUser.objects.create(phone='+79990000001', name='Анна', is_staff=True)
        Order.objects.filter(pk=self.order.pk).update(owner=staff, lock_token=uuid.uuid4(),
                                                      locked_until=timezone.now() + timedelta(minutes=3))
        with mock.patch.object(record_payment, 'retry', side_effect=Retry()) as retry, self.assertRaises(Retry):
            record_payment.run(self.order.pk, PAYMENT_ID, '20500.00')
        retry.assert_called_once_with(countdown=600)
        self.assertEqual(self.state(), (False, None, ''))
        self.assertEqual(mail.outbox, [])  # it isn't a failure

    def test_mail_when_it_fails_for_good(self):
        """
        A payment that can't be recorded, after the retries, is mailed to the admins with its id and amount, once: the
        managers mark the order paid by hand
        """
        self.notify()
        [args] = self.queued()
        with mock.patch('integrations.yookassa.tasks.apply_payment', side_effect=OperationalError('lock timeout')) as apply:
            result = record_payment.apply(args=args, throw=False)
        self.assertIsInstance(result.result, OperationalError)
        self.assertEqual(apply.call_count, 1 + record_payment.max_retries)
        [message] = mail.outbox
        self.assertIn(str(self.order.pk), message.subject)
        self.assertIn(PAYMENT_ID, message.body)
        self.assertIn('20500.00', message.body)
        self.assertEqual(self.state(), (False, None, ''))

    def test_mail_when_it_fails_otherwise(self):
        """ An error that isn't retried is mailed at once """
        self.notify()
        [args] = self.queued()
        with mock.patch('integrations.yookassa.tasks.apply_payment', side_effect=ValueError('broken')) as apply:
            result = record_payment.apply(args=args, throw=False)
        self.assertIsInstance(result.result, ValueError)
        self.assertEqual(apply.call_count, 1)
        [message] = mail.outbox
        self.assertIn(PAYMENT_ID, message.body)

    def test_former_metadata(self):
        """ Payments made through the former Yandex.Kassa protocol name the order and the customer differently """
        metadata = {'orderNumber': str(self.order.pk), 'CustomerNumber': str(self.user.pk)}
        self.payment = PaymentResponse(payment_data(self.order, self.user, metadata=metadata))
        self.assertEqual(self.notify(metadata=metadata).status_code, 200)
        self.assertEqual(self.queued(), [(self.order.pk, PAYMENT_ID, '20500.00')])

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

    def test_malformed_notices(self):
        def notice(**fields):
            return json.dumps({'type': 'notification', 'event': 'payment.succeeded', 'object': payment_data(self.order, self.user, **fields)})

        for name, body in (
            ('empty', ''),
            ('not JSON', '{"type": "notification", '),
            ('not a notification', '[]'),
            ('without an object', json.dumps({'type': 'notification', 'event': 'payment.succeeded'})),
            ('unknown order number', json.dumps({'type': 'notification', 'event': 'payment.succeeded',
                                                 'object': {'id': PAYMENT_ID, 'metadata': {'order_id': 'x'}}})),
            ('id not of a payment', notice(id='../me')),
            ('id of another form', notice(id='p1')),
            # the id must be all of it, the SDK puts it into the path of its request
            ('id with a path after it', notice(id=PAYMENT_ID + '/../me')),
            ('id with a line after it', notice(id=PAYMENT_ID + '\n')),
        ):
            with self.subTest(name), self.assertLogs('yookassa', 'WARNING'):
                self.assertRefused(self.post(body), status=400)
        self.payments.find_one.assert_not_called()

    def test_only_post(self):
        self.assertEqual(self.client.get(PREFIX + 'callback/').status_code, 405)

    def test_refund_is_ignored(self):
        body = {'type': 'notification', 'event': 'refund.succeeded', 'object': {
            'id': 'r1', 'payment_id': PAYMENT_ID, 'status': 'succeeded', 'amount': {'value': '500.00', 'currency': 'RUB'}}}
        response = self.post(json.dumps(body))
        self.assertEqual(response.status_code, 200)
        self.payments.find_one.assert_not_called()
        self.record.delay.assert_not_called()


class UnpayableNoticeTests(Base):
    """ notify_unpayable(): the managers learn of a collected order that its page can't offer to pay, and why """

    def setUp(self):
        super().setUp()
        self.notice = self.enterContext(mock.patch.object(notify_staff, 'delay'))

    def collected(self, **fields):
        order = Order.objects.create(**{'user': self.user, 'site': self.site, 'seller': self.seller, 'payment': Order.PAYMENT_CARD,
                                        'status': Order.STATUS_COLLECTED, 'delivery_price': 500, **fields})
        order.items.create(product_id=1, product_price=20000)
        return order

    def test_told_why(self):
        for name, fields, reason in (
            ('without a seller', {'seller': None}, 'у заказа нет продавца'),
            ('seller without a shop', {'seller': Contractor.objects.create(code='other', name='ООО Другой')}, None),
            ('delivery below zero', {'delivery_price': -100}, 'в чеке позиция дешевле нуля, или позиции не сходятся с суммой заказа'),
            ('credit', {'payment': Order.PAYMENT_CREDIT, 'delivery_price': -100},
             'в чеке позиция дешевле нуля, или позиции не сходятся с суммой заказа'),
        ):
            with self.subTest(name):
                self.notice.reset_mock()
                order = self.collected(**fields)
                self.assertEqual(notify_unpayable(order.id), reason)
                if reason is None:
                    self.notice.assert_not_called()  # the site's shop takes it
                    continue
                self.notice.assert_called_once_with(f'Заказ №{order.id} собран, но оплатить его онлайн нельзя: {reason}\n'
                                                    f'https://admin.sewing-world.ru/admin/shop/order/{order.id}/change/')
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='', yookassa_key='')
        self.notice.reset_mock()
        order = self.collected(seller=Contractor.objects.get(code='other'))
        self.assertEqual(notify_unpayable(order.id), 'ни у сайта, ни у продавца нет магазина ЮKassa')
        self.notice.assert_called_once()

    def test_nothing_to_tell(self):
        """ The order can be paid, is paid, has its bill, or is no longer what it was when it was collected """
        for name, fields in (
            ('payable', {}),
            ('paid', {'paid': True}),
            ('bank transfer', {'payment': Order.PAYMENT_TRANSFER, 'seller': None}),
            ('not collected now', {'status': Order.STATUS_ACCEPTED, 'seller': None}),
            ('nothing to pay', {'delivery_price': -20500}),
        ):
            with self.subTest(name):
                self.assertIsNone(notify_unpayable(self.collected(**fields).id))
        self.assertIsNone(notify_unpayable(999999))  # deleted
        self.notice.assert_not_called()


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
TAXCOM_URL = 'https://receipt.taxcom.ru/v01/show?fp=2617603921&s=700.80'


class ReceiptViewTests(Base):
    """ The fiscal data of the order's payment, which the storefront shows """

    def setUp(self):
        super().setUp()
        self.receipts = self.enterContext(mock.patch('integrations.yookassa.tasks.Receipt'))
        self.listed_with = []  # the account the receipts are listed with, and whether the exchange held it
        self.receipts.list.side_effect = lambda params: self.listed_with.append((self.account(), locked_elsewhere())) or receipts()
        self.update = self.enterContext(mock.patch('integrations.yookassa.views.update_order'))

    def get(self, order=None):
        return self.client.get(f'{PREFIX}receipt/{(order or self.order).pk}/')

    def test_fiscal_data(self):
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {**FISCAL_INFO, 'sum': '700.80'})  # 2 × 100.40 + 500
        self.receipts.list.assert_called_once_with({'payment_id': 'p1'})
        self.assertEqual(self.listed_with, [(('site-shop', 'site-key'), True)])
        self.update.delay.assert_called_once_with(self.order.pk, {'meta': {'fiscalInfo': {**FISCAL_INFO, 'sum': '700.80'}}})

    def test_fiscal_data_can_be_saved(self):
        """ What update_order() gets, as the worker decodes it, fits order.meta: a Decimal would not """
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        self.get()
        [(order_id, update)] = [call.args for call in self.update.delay.call_args_list]
        update = loads(dumps(update))
        Order.objects.filter(pk=order_id).update(meta={'yookassa': 'p1', **update['meta']})
        self.assertEqual(Order.objects.get(pk=order_id).meta['fiscalInfo']['sum'], '700.80')

    def test_nothing_without_a_payment_or_receipt(self):
        for meta, listed in ((None, receipts()), ({'other': 1}, receipts()),
                             ({'yookassa': 'p1'}, ReceiptListResponse({'type': 'list', 'items': []}))):
            with self.subTest(meta=meta):
                Order.objects.filter(pk=self.order.pk).update(meta=meta)
                self.receipts.list.side_effect = None
                self.receipts.list.return_value = listed
                response = self.get()
                self.assertEqual((response.status_code, response.json()), (200, {}))
        self.update.delay.assert_not_called()

    def test_nothing_while_yookassa_cant_be_reached(self):
        """ The page asks again on its next visit """
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        self.receipts.list.side_effect = requests.exceptions.ConnectionError('reset')
        with self.assertLogs('yookassa', 'WARNING'):
            response = self.get()
        self.assertEqual((response.status_code, response.json()), (200, {}))
        self.update.delay.assert_not_called()

    def test_receipt_not_registered_yet_is_not_kept(self):
        """ The order's receipt link is made of the kept data: get_receipt() keeps it once registered """
        Order.objects.filter(pk=self.order.pk).update(meta={'yookassa': 'p1'})
        self.receipts.list.side_effect = None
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
        self.listed_with = []  # the account the receipts are listed with, and whether the exchange held it
        self.receipts.list.side_effect = lambda params: self.listed_with.append((self.account(), locked_elsewhere())) or receipts()
        self.update = self.enterContext(mock.patch('sewingworld.api.orders.update_order'))
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_TAXCOM)

    def get(self, order=None, **meta):
        order = order or self.order
        Order.objects.filter(pk=order.pk).update(paid=meta.pop('paid', True), meta=meta or None)
        return self.client.get(f'/api/v0/orders/{order.pk}/receipt/')

    def test_kept_receipt(self):
        response = self.get(fiscalInfo={**FISCAL_INFO, 'sum': '700.80'}, yookassa='p1')
        self.assertEqual(response.json(), {'url': TAXCOM_URL})
        self.receipts.list.assert_not_called()
        self.update.delay.assert_not_called()

    def test_looked_up_and_kept(self):
        response = self.get(yookassa='p1')
        self.assertEqual(response.json(), {'url': TAXCOM_URL})
        self.receipts.list.assert_called_once_with({'payment_id': 'p1'})
        self.assertEqual(self.listed_with, [(('site-shop', 'site-key'), True)])
        self.update.delay.assert_called_once_with(self.order.pk, {'meta': {'fiscalInfo': {**FISCAL_INFO, 'sum': '700.80'}}})

    def test_none_while_yookassa_cant_be_reached(self):
        self.receipts.list.side_effect = requests.exceptions.ConnectionError('reset')
        with self.assertLogs('yookassa', 'WARNING'):
            self.assertEqual(self.get(yookassa='p1').json(), {'url': None})
        self.update.delay.assert_not_called()

    def test_none_yet(self):
        for name, meta, listed in (
            ('not registered', {'yookassa': 'p1'}, receipts('pending')),
            ('no receipt', {'yookassa': 'p1'}, ReceiptListResponse({'type': 'list', 'items': []})),
        ):
            with self.subTest(name):
                self.receipts.list.side_effect = None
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
        self.receipts.list.side_effect = lambda params: self.assertTrue(locked_elsewhere()) or receipts()
        self.assertEqual(get_receipt.run(self.order.pk, 'p1'), '2617603921')
        self.receipts.list.assert_called_once_with({'payment_id': 'p1'})
        self.assertEqual(self.account(), ('site-shop', 'site-key'))
        self.update.delay.assert_called_once_with(self.order.pk, {'meta': {'fiscalInfo': {**FISCAL_INFO, 'sum': '700.80'}}})

    def test_retried_while_yookassa_cant_be_reached(self):
        """ The SDK fails a connection with an AttributeError, exchange() raises the connection's error, an OSError """
        def fail(params):
            try:
                raise requests.exceptions.ConnectionError('reset')
            except requests.exceptions.ConnectionError:
                raise AttributeError("'NoneType' object has no attribute 'status_code'")  # the SDK's error handling

        self.receipts.list.side_effect = fail
        with mock.patch.object(get_receipt, 'retry', side_effect=Retry()) as retry, self.assertRaises(Retry):
            get_receipt.run(self.order.pk, 'p1')
        self.assertIsInstance(retry.call_args.kwargs['exc'], requests.exceptions.ConnectionError)

    def test_retries_hourly_until_registered(self):
        for listed in (ReceiptListResponse({'type': 'list', 'items': []}), receipts('pending')):
            with self.subTest(listed=listed), mock.patch.object(get_receipt, 'retry', side_effect=Retry()) as retry:
                self.receipts.list.return_value = listed
                with self.assertRaises(Retry):
                    get_receipt.run(self.order.pk, 'p1')
                retry.assert_called_once_with(countdown=3600, max_retries=12)
        self.update.delay.assert_not_called()
