"""
The basic auth of SberMegaMarket's notifications. Its credentials come from .env and are empty when unset, which must
not let in a request with empty credentials. Its orders, which the exchange of the marketplaces registers and
changes (integrations/orders.py), and what the order tasks write when the API refuses a call or answers.
See settings.py on how to run.
"""
import base64
import io
import json
import uuid
from datetime import date, timedelta
from unittest import mock
from urllib.error import HTTPError

from celery.exceptions import Retry

from django.contrib.admin.models import LogEntry
from django.contrib.sites.models import Site
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import Resolver404, resolve
from django.utils import timezone

from integrations.sber import tasks, views
from sewingworld.models import SiteProfile
from shop.models import Contractor, Integration, Order, ShopUser

from .fixtures import add_product


def basic(user, password):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


@views.auth_required
def notification(request):
    return HttpResponse('ok')


class AuthRequiredTests(SimpleTestCase):
    def call(self, authorization=None):
        headers = {'HTTP_AUTHORIZATION': authorization} if authorization is not None else {}
        return notification(RequestFactory().post('/integrations/sber/order/new', **headers))

    def test_unset_credentials_let_nobody_in(self):
        with mock.patch.dict(views.SBER_MARKET, {'auth_user': '', 'auth_password': ''}):
            self.assertEqual(self.call(basic('', '')).status_code, 403)
            self.assertEqual(self.call().status_code, 403)

    def test_credentials(self):
        with mock.patch.dict(views.SBER_MARKET, {'auth_user': 'sber', 'auth_password': 'secret'}):
            self.assertEqual(self.call(basic('sber', 'secret')).status_code, 200)
            self.assertEqual(self.call(basic('sber', 'wrong')).status_code, 403)
            self.assertEqual(self.call(basic('сбер', 'secret')).status_code, 403)
            self.assertEqual(self.call(basic('', '')).status_code, 403)

    def test_malformed_header_is_forbidden(self):
        with mock.patch.dict(views.SBER_MARKET, {'auth_user': 'sber', 'auth_password': 'secret'}):
            for value in ('not base64!', base64.b64encode(b'no colon').decode(), base64.b64encode(b'\xff:\xfe').decode()):
                with self.subTest(value=value):
                    self.assertEqual(self.call('Basic ' + value).status_code, 403)


class NoShipmentsTests(SimpleTestCase):
    def test_notification_without_shipments_is_refused(self):
        with mock.patch.dict(views.SBER_MARKET, {'auth_user': 'sber', 'auth_password': 'secret'}):
            for view in (views.new_order, views.cancel_order):
                with self.subTest(view=view.__name__):
                    request = RequestFactory().post('/integrations/sber/order/', {'data': {'shipments': []}}, content_type='application/json',
                                                    HTTP_AUTHORIZATION=basic('sber', 'secret'))
                    response = view(request)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(json.loads(response.content)['success'], 0)


class UrlTests(SimpleTestCase):
    def test_callbacks_are_served_under_integrations_only(self):
        for path, view in (('order/new', views.new_order), ('order/cancel', views.cancel_order)):
            with self.subTest(path=path):
                self.assertIs(resolve('/integrations/sber/' + path).func, view)
                with self.assertRaises(Resolver404):  # the former address
                    resolve('/sber/' + path)


def shipment(shipment_id='S1', items=None, **fields):
    """ A shipment of Sber's notification: two units of product 1 and one of product 2 unless the items are given """
    return {
        'shipmentId': shipment_id,
        'items': items if items is not None else [
            {'itemIndex': '1', 'offerId': '1', 'price': 18000, 'quantity': 1},
            {'itemIndex': '2', 'offerId': '1', 'price': 19000, 'quantity': 1},
            {'itemIndex': '3', 'offerId': '2', 'price': 300, 'quantity': 1},
        ],
        'label': {'region': 'Москва', 'city': 'Москва', 'address': 'ул. Тверская, 1', 'fullName': 'Иванов Иван'},
        'shipping': {'shippingDate': '2026-12-20T10:00:00+03:00'},
        **fields,
    }


class OrderExchangeTests(TestCase):
    """ Sber's notifications place and change its orders through the exchange that the marketplaces share """
    def setUp(self):
        self.enterContext(mock.patch.dict(views.SBER_MARKET, {'auth_user': 'sber', 'auth_password': 'secret'}))
        self.calls = self.enterContext(mock.patch.multiple(
            'integrations.sber.signals', confirm_sber_order=mock.DEFAULT, get_sber_order_details=mock.DEFAULT,
            reject_sber_order=mock.DEFAULT))
        site = Site.objects.create(domain='sbermegamarket.ru', name='СберМегаМаркет')
        SiteProfile.objects.create(site=site)
        self.integration = Integration.objects.create(
            name='СберМегаМаркет', utm_source='sber', source_site=site, target_site=Site.objects.get_current(), uses_api=True,
            enabled=True, seller=Contractor.objects.create(code='sber-seller', name='Продавец'))
        ShopUser.objects.create(phone='0001', name='Сбер')
        ShopUser.objects.create(phone='000', name='Система')  # writes the changes
        add_product(1, price=20000, code='machine')
        add_product(2, price=300, code='needles')

    def notify(self, view, *shipments):
        request = RequestFactory().post('/integrations/sber/order/', {'data': {'shipments': list(shipments)}},
                                        content_type='application/json', HTTP_AUTHORIZATION=basic('sber', 'secret'))
        return json.loads(view(request).content)

    def place(self, *shipments):
        answer = self.notify(views.new_order, *shipments)
        self.assertEqual(answer['success'], 1, answer)
        return [Order.objects.get(pk=pk) for pk in answer['meta']['ids']]

    def test_shipment_becomes_an_accepted_order_with_an_item_per_product(self):
        [order] = self.place(shipment())
        self.assertEqual((order.integration, order.integration_number, order.status), (self.integration, 'S1', Order.STATUS_ACCEPTED))
        self.assertEqual((order.name, order.city, order.address, order.delivery_dispatch_date),
                         ('Иванов Иван', 'Москва', 'Москва, ул. Тверская, 1', date(2026, 12, 20)))
        # the units of a product are one item, which keeps Sber's indexes of them, and their discount off its price
        self.assertEqual([(item.product_id, item.quantity, item.val_discount, item.meta) for item in order.items.all()],
                         [(1, 2, 1500, {'itemIndex': ['1', '2']}), (2, 1, 0, {'itemIndex': ['3']})])
        self.assertEqual(order.total, 18000 + 19000 + 300)
        # placed new, so that the managers are told, then accepted in the order's history, which confirms it to Sber
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertEqual((entry.user.phone, entry.change_message), ('000', 'статус: принят в работу'))
        self.calls['confirm_sber_order'].delay_on_commit.assert_called_once_with(order.pk)

    def test_repeated_notification_keeps_its_order(self):
        [order] = self.place(shipment())
        self.assertEqual(self.place(shipment()), [order])
        self.assertEqual(Order.objects.filter(integration=self.integration).count(), 1)
        self.calls['confirm_sber_order'].delay_on_commit.assert_called_once_with(order.pk)

    def test_item_without_a_product_is_an_alert(self):
        [order] = self.place(shipment(items=[{'itemIndex': '1', 'offerId': '999', 'price': 100, 'quantity': 1},
                                             {'itemIndex': '2', 'offerId': '2', 'price': 300, 'quantity': 1}]))
        self.assertEqual([item.product_id for item in order.items.all()], [2])
        self.assertIn('СберМегаМаркет: не удалось добавить товары: 999', order.alert)

    def test_nothing_is_placed_without_an_enabled_integration_or_a_shipment_id(self):
        for enabled, shipment_id in ((False, 'S1'), (True, '')):
            with self.subTest(enabled=enabled, shipment_id=shipment_id):
                Integration.objects.filter(pk=self.integration.pk).update(enabled=enabled)
                self.assertEqual(self.notify(views.new_order, shipment(shipment_id))['success'], 0)
                self.assertFalse(Order.objects.exists())

    def test_cancellation_is_an_alert_once(self):
        [order] = self.place(shipment())
        for _ in range(2):
            self.assertEqual(self.notify(views.cancel_order, shipment(items=[
                {'itemIndex': '2', 'offerId': '1'}, {'itemIndex': '3', 'offerId': '2'}]))['success'], 1)
        order.refresh_from_db()
        self.assertEqual(order.alert, views.ITEMS_CANCELLED.format('machine, needles'))
        self.assertEqual(order.status, Order.STATUS_ACCEPTED)

        self.notify(views.cancel_order, shipment())
        order.refresh_from_db()
        self.assertEqual(order.alert.splitlines(), [views.SHIPMENT_CANCELLED, views.ITEMS_CANCELLED.format('machine, needles')])
        self.calls['reject_sber_order'].delay_on_commit.assert_not_called()

    def test_cancellation_reaches_a_page_holding_the_order_at_once(self):
        [order] = self.place(shipment())
        manager = ShopUser.objects.create(phone='+79990000003', is_staff=True)
        Order.objects.filter(pk=order.pk).update(owner=manager, lock_token=uuid.uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        with mock.patch('shop.order_lock.notify_order') as notify:
            self.notify(views.cancel_order, shipment())
        order.refresh_from_db()
        self.assertEqual((order.alert, order.lock_token), (views.SHIPMENT_CANCELLED, None))
        self.assertEqual(notify.call_args.args[:2], (order.pk, 'lock-lost'))

    def test_cancellation_of_a_unit_the_order_lacks_changes_nothing(self):
        [order] = self.place(shipment())
        answer = self.notify(views.cancel_order, shipment(items=[{'itemIndex': '3', 'offerId': '1'}]))
        self.assertEqual(answer['success'], 0)
        order.refresh_from_db()
        self.assertEqual(order.alert, '')

    def test_calls_name_each_unit(self):
        [order] = self.place(shipment())
        # an order placed before has an index for each item
        order.items.create(product_id=2, product_price=300, meta={'itemIndex': '4'})
        response = mock.Mock()
        response.read.return_value = b'{"data": {"result": 1}}'
        with mock.patch.dict(tasks.SBER_MARKET, {'api': 'https://sber.test', 'token': 'token'}), \
                mock.patch('integrations.sber.tasks.urlopen', return_value=response) as urlopen, self.assertLogs('sber'):
            tasks.confirm_sber_order.run(order.pk)
        [sent] = json.loads(urlopen.call_args.args[0].data)['data']['shipments']
        self.assertEqual(sent['items'], [{'itemIndex': '1', 'offerId': 1}, {'itemIndex': '2', 'offerId': 1},
                                         {'itemIndex': '3', 'offerId': 2}, {'itemIndex': '4', 'offerId': 2}])


class OrderTaskTests(TestCase):
    def setUp(self):
        patcher = mock.patch.dict(tasks.SBER_MARKET, {'api': 'https://sber.test', 'token': 'token'})
        patcher.start()
        self.addCleanup(patcher.stop)
        buyer = ShopUser.objects.create(phone='+79161234567')
        ShopUser.objects.create(phone='000', name='Система')  # writes the changes
        self.order = Order.objects.create(user=buyer, site=Site.objects.get_current(), integration_number='S1',
                                          delivery_info='Курьер')

    def test_refused_call_waits_for_the_lock(self):
        error = HTTPError('https://sber.test', 400, 'Bad Request', {}, io.BytesIO(b'{"error": "closed"}'))
        with mock.patch('integrations.sber.tasks.urlopen', side_effect=error), mock.patch('integrations.sber.tasks.update_order') as update, \
                self.assertLogs('sber', 'ERROR'), self.assertRaises(HTTPError):
            tasks.confirm_sber_order.run(self.order.pk)  # called directly, the retry raises
        update.delay.assert_called_once_with(self.order.pk, {'status': Order.STATUS_PROBLEM},
                                             append={'delivery_info': '{"error": "closed"}'})
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_info, 'Курьер')  # update_order() adds it when it may

    def test_details_write_the_delivery_date_only(self):
        answer = {'success': 1, 'data': {'shipments': [{'deliveryDate': '2026-12-01T10:00:00+03:00'}]}}
        response = mock.Mock()
        response.read.return_value = json.dumps(answer).encode()
        with mock.patch('integrations.sber.tasks.urlopen', return_value=response), CaptureQueriesContext(connection) as queries:
            tasks.get_sber_order_details.run(self.order.pk)
        [update] = [query['sql'] for query in queries if query['sql'].startswith('UPDATE "shop_order"')]
        self.assertIn('"delivery_handing_date"', update)
        self.assertNotIn('"delivery_info"', update)
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_handing_date, date(2026, 12, 1))
        self.assertTrue(LogEntry.objects.filter(object_id=str(self.order.pk)).exists())

    def test_details_wait_while_a_page_holds_the_order(self):
        """ Sber only notifies: no later sync would bring the date, so the task waits for the page, as update_order() does """
        manager = ShopUser.objects.create(phone='+79990000003', is_staff=True)
        Order.objects.filter(pk=self.order.pk).update(owner=manager, lock_token=uuid.uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        response = mock.Mock()
        response.read.return_value = json.dumps({'success': 1, 'data': {'shipments': [{'deliveryDate': '2026-12-01'}]}}).encode()
        with mock.patch('integrations.sber.tasks.urlopen', return_value=response), self.assertRaises(Retry):
            tasks.get_sber_order_details.run(self.order.pk)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.delivery_handing_date)
