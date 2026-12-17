"""
The storefronts' orders in Yandex Metrika's CRM data, see shop/tasks/metrika.py. See settings.py on how to run.
"""
import io
import json
from importlib import import_module
from unittest import mock
from urllib.error import HTTPError

from django.contrib.sites.models import Site
from django.core.management import CommandError, call_command
from django.apps import apps
from django.test import TestCase, override_settings

from sewingworld.models import SiteProfile
from shop.models import HealthCheck, Order, OrderItem, ShopUser
from shop.tasks import metrika

from .clients import StorefrontClient
from .fixtures import mock_constance
from .test_api_orders import Shop

COUNTER = 12345678
CLIENT_ID = '1700000000123456789'
ACCEPTED = {'uploading': {'uploading_id': 1, 'api_validation_status': 'PASSED'}}


def reply(data=ACCEPTED):
    return io.BytesIO(json.dumps(data).encode())


def sent(urlopen):
    """ The URLs and bodies of the requests made """
    return [(call.args[0].full_url, json.loads(call.args[0].data)) for call in urlopen.call_args_list]


class CheckoutTests(Shop, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.multiple('sewingworld.api.orders', notify_user_order_new_mail=mock.DEFAULT, notify_user_order_new_sms=mock.DEFAULT))
        SiteProfile.objects.filter(site=self.site).update(metrika_counter=COUNTER)

    def checkout(self, cookie=CLIENT_ID):
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 1}, format='json')
        if cookie is not None:
            self.client.cookies[metrika.CLIENT_ID_COOKIE] = cookie
        response = self.client.post('/api/v0/orders/')
        self.assertEqual(response.status_code, 200, response.content)
        return Order.objects.get(pk=response.json()['id'])

    def test_order_keeps_the_visitors_client_id(self):
        self.assertEqual(self.checkout().meta, {'clientID': CLIENT_ID})

    def test_without_the_cookie(self):
        self.assertIsNone(self.checkout(cookie=None).meta)

    def test_cookie_that_is_no_client_id(self):
        self.assertIsNone(self.checkout(cookie='1; drop').meta)

    def test_site_without_a_counter(self):
        SiteProfile.objects.filter(site=self.site).update(metrika_counter=None)
        self.assertIsNone(self.checkout().meta)

    def test_storefront_reads_the_counter(self):
        self.assertEqual(StorefrontClient().get('/api/v0/sites/current/').json()['metrika_counter'], COUNTER)


@override_settings(YM_API_TOKEN='test-token')
class UploadTests(Shop, TestCase):
    def setUp(self):
        super().setUp()
        mock_constance(self)
        SiteProfile.objects.filter(site=self.site).update(metrika_counter=COUNTER)
        self.user.email = 'Buyer@Example.COM'
        self.user.save()
        self.urlopen = self.enterContext(mock.patch('shop.tasks.metrika.urlopen', side_effect=lambda *args, **kwargs: reply()))

    def visited(self, client_id=CLIENT_ID, site=None, **fields):
        order = self.order(meta={'clientID': client_id}, site=site or self.site, **fields)
        OrderItem.objects.create(order=order, product=self.machine, quantity=2, product_price=20000)
        return order

    def test_buyer_as_a_contact(self):
        order = self.visited()
        self.visited('1700000000999999999')
        other_site = Site.objects.create(domain='other.test', name='Other')
        self.visited('1700000000555555555', site=other_site)  # a cookie of another domain, another counter

        result = metrika.ym_upload_user.apply((self.user.id, order.id))

        self.assertEqual(result.status, 'SUCCESS', result.traceback)
        (url, data), = sent(self.urlopen)
        self.assertEqual(url, f'https://api-metrika.yandex.net/cdp/api/v1/counter/{COUNTER}/data/contacts/json?merge_mode=UPDATE')
        self.assertEqual(self.urlopen.call_args.args[0].get_header('Authorization'), 'OAuth test-token')
        contact, = data['contacts']
        self.assertEqual({key: contact[key] for key in ('uniq_id', 'name', 'client_ids', 'emails', 'phones')}, {
            'uniq_id': str(self.user.id),
            'name': 'Покупатель',
            'client_ids': ['1700000000123456789', '1700000000999999999'],
            'emails': ['buyer@example.com'],
            'phones': ['79161234567'],
        })

    def test_buyer_without_an_email(self):
        self.user.email = ''
        self.user.save()
        metrika.ym_upload_user.apply((self.user.id, self.visited().id))
        (url, data), = sent(self.urlopen)
        self.assertNotIn('emails', data['contacts'][0])

    def test_buyer_with_an_address_of_the_old_storefront(self):
        """ Accounts of the old storefront keep addresses with spaces around them, or no address at all: Metrika would refuse the contact """
        order = self.visited()
        for email, emails in ((' Buyer@Example.COM ', ['buyer@example.com']), ('buyer@example,com', None), ('buyer example.com', None)):
            with self.subTest(email=email):
                ShopUser.objects.filter(pk=self.user.pk).update(email=email)
                self.urlopen.reset_mock()
                result = metrika.ym_upload_user.apply((self.user.id, order.id))
                self.assertEqual(result.status, 'SUCCESS', result.traceback)
                (url, data), = sent(self.urlopen)
                contact, = data['contacts']
                self.assertEqual((contact['client_ids'], contact.get('emails')), ([CLIENT_ID], emails))

    def test_order(self):
        order = self.visited()
        result = metrika.ym_upload_order.apply((order.id,))
        self.assertEqual(result.status, 'SUCCESS', result.traceback)
        (url, data), = sent(self.urlopen)
        self.assertEqual(url, f'https://api-metrika.yandex.net/cdp/api/v1/counter/{COUNTER}/data/orders/json?merge_mode=UPDATE')
        row, = data['orders']
        self.assertEqual({key: row[key] for key in ('id', 'client_uniq_id', 'client_type', 'order_status', 'revenue', 'currency')}, {
            'id': str(order.id), 'client_uniq_id': str(self.user.id), 'client_type': 'CONTACT',
            'order_status': str(Order.STATUS_NEW), 'revenue': 40000.0, 'currency': 'RUB',
        })
        self.assertNotIn('finish_date_time', row)
        self.assertEqual(HealthCheck.objects.get(operation='shop.tasks.ym_upload_order').failures, 0)

    def test_finished_order(self):
        order = self.visited(status=Order.STATUS_DONE)
        metrika.ym_upload_order.apply((order.id, True))
        (url, data), = sent(self.urlopen)
        self.assertIn('finish_date_time', data['orders'][0])

    def test_nothing_without_a_client_id_or_a_counter(self):
        metrika.ym_upload_order.apply((self.order().id,))
        order = self.visited()
        SiteProfile.objects.filter(site=self.site).update(metrika_counter=None)
        metrika.ym_upload_order.apply((order.id,))
        metrika.ym_upload_user.apply((self.user.id, order.id))
        self.urlopen.assert_not_called()

    def test_refusal_is_a_failure_of_the_health_check(self):
        body = json.dumps({'errors': [{'error_type': 'invalid_parameter', 'message': 'Wrong field'}], 'code': 400, 'message': 'Wrong field'})
        self.urlopen.side_effect = HTTPError('url', 400, 'Bad Request', {}, io.BytesIO(body.encode()))
        result = metrika.ym_upload_order.apply((self.visited().id,))
        self.assertIsInstance(result.result, metrika.MetrikaFailure)
        self.assertEqual(self.urlopen.call_count, 1)  # not retried
        check = HealthCheck.objects.get(operation='shop.tasks.ym_upload_order')
        self.assertEqual(check.failures, 1)
        self.assertTrue(check.error.startswith('HTTP 400: Wrong field'), check.error)

    def test_failed_validation_is_a_failure(self):
        self.urlopen.side_effect = lambda *args, **kwargs: reply({'uploading': {'api_validation_status': 'FAILED'}})
        result = metrika.ym_upload_order.apply((self.visited().id,))
        self.assertIsInstance(result.result, metrika.MetrikaFailure)

    def test_unavailable_api_is_retried(self):
        self.urlopen.side_effect = HTTPError('url', 503, 'Service Unavailable', {}, io.BytesIO())
        with mock.patch.object(metrika.ym_upload_order, 'retry', side_effect=RuntimeError('retried')) as retry:
            metrika.ym_upload_order.apply((self.visited().id,))
        retry.assert_called_once()

    @override_settings(YM_API_TOKEN='')
    def test_without_a_token(self):
        result = metrika.ym_upload_order.apply((self.visited().id,))
        self.assertIsInstance(result.result, metrika.MetrikaFailure)
        self.urlopen.assert_not_called()

    def test_statuses(self):
        call_command('upload_ym_order_statuses', stdout=io.StringIO())
        (url, data), = sent(self.urlopen)
        self.assertEqual(url, f'https://api-metrika.yandex.net/cdp/api/v1/counter/{COUNTER}/schema/order_statuses')
        types = {status['id']: status['type'] for status in data['order_statuses']}
        self.assertEqual(len(types), len(Order.STATUS_CHOICES))
        self.assertEqual(types[str(Order.STATUS_NEW)], 'IN_PROGRESS')
        self.assertEqual(types[str(Order.STATUS_RESERVED)], 'IN_PROGRESS')
        self.assertEqual(types[str(Order.STATUS_DONE)], 'PAID')
        self.assertEqual(types[str(Order.STATUS_UNCLAIMED)], 'CANCELLED')

    def test_statuses_without_counters(self):
        SiteProfile.objects.update(metrika_counter=None)
        with self.assertRaises(CommandError):
            call_command('upload_ym_order_statuses', stdout=io.StringIO())


class SignalTests(TestCase):
    def setUp(self):
        self.user = ShopUser.objects.create(phone='+79161234567')
        self.upload = self.enterContext(mock.patch('shop.signals.ym_upload_order'))
        self.enterContext(mock.patch('shop.signals.ym_upload_user'))

    def test_order_is_sent_on_each_status_and_finished_once(self):
        with self.captureOnCommitCallbacks(execute=True):
            order = Order.objects.create(user=self.user, site=Site.objects.get_current(), meta={'clientID': CLIENT_ID})
        for status in (Order.STATUS_ACCEPTED, Order.STATUS_DONE, Order.STATUS_DONE):  # the last save changes nothing
            with self.captureOnCommitCallbacks(execute=True):
                order.status = status
                order.save()
        self.assertEqual([call.args[0] for call in self.upload.apply_async_on_commit.call_args_list],
                         [(order.id, False), (order.id, False), (order.id, True)])

    def test_order_without_a_client_id_is_not_sent(self):
        with self.captureOnCommitCallbacks(execute=True):
            Order.objects.create(user=self.user, site=Site.objects.get_current())
        self.upload.apply_async_on_commit.assert_not_called()


class HealthCheckMigrationTests(TestCase):
    migration = import_module('shop.migrations.0293_metrika_health_checks')

    def test_admin_lists_the_checks_before_the_first_upload(self):
        HealthCheck.objects.all().delete()
        HealthCheck.objects.create(operation='shop.tasks.ym_upload_order', failures=2)  # an upload already ran
        self.migration.create_checks(apps, None)
        self.assertEqual(sorted(HealthCheck.objects.values_list('operation', 'failures')),
                         [('shop.tasks.ym_upload_order', 2), ('shop.tasks.ym_upload_user', 0)])
