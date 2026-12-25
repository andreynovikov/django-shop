"""
CDEK: the client's token and errors, the tracking of orders by the statuses of their shipments, the webhook, the
attachment of the numbers staff type into orders, and the subscriptions to the statuses. urlopen is mocked with the
operations of the bundled API schema in tests/data/marketplaces, so nothing reaches CDEK. See settings.py on how to run.
"""
import importlib
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import UUID, uuid4

from django.apps import apps
from django.contrib.admin.models import LogEntry
from django.contrib.admin.sites import site as admin_site
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django_celery_beat.models import PeriodicTask
from kombu.exceptions import OperationalError

from integrations.cdek import client, tasks, tracking
from shop import health, order_lock
from shop.models import CdekAccount, Contractor, HealthCheck, Order, Shipment, ShopUser

from .fixtures import mock_constance
from .marketplace_api import OpenAPIMock, load_spec

SPEC = load_spec('marketplaces/cdek.json')
TOKEN = '/v2/oauth/token'
ORDERS = '/v2/orders'
ORDER = '/v2/orders/{uuid}'
WEBHOOKS = '/v2/webhooks'
WEBHOOK = '/v2/webhooks/{uuid}'
FIRST = UUID('72753031-0e4a-4c4d-a1b4-000000000001')
SECOND = UUID('72753031-0e4a-4c4d-a1b4-000000000002')
NUMBER = '1106000001'
KEYS = {'grant_type': 'client_credentials', 'client_id': 'client-id', 'client_secret': 'client-secret'}
OTHER_KEYS = {**KEYS, 'client_id': 'other-id', 'client_secret': 'other-secret'}
# CDEK's reply to a token it doesn't take
EXPIRED = (b'{"requests":[{"type":"AUTH","date_time":"2026-12-22T08:41:18+0000","state":"INVALID",'
           b'"errors":[{"code":"v2_authorization_incorrect","message":"Authorization header is incorrect"}]}]}')


def moment(day, hour=10):
    """ A moment of December 2026 as CDEK writes it, with an offset without a colon """
    return f'2026-12-{day:02}T{hour:02}:00:00+0000'


def status(code, day, hour=10, **fields):
    return {'code': code, 'name': tracking.status_name(code), 'date_time': moment(day, hour), 'city': 'Москва', **fields}


def cdek_order(uuid, number, *statuses):
    """ CDEK's order, with its statuses newest first, as CDEK lists them """
    return {
        'uuid': str(uuid), 'type': 1, 'number': '1', 'cdek_number': number, 'tariff_code': 136,
        'is_return': False, 'is_reverse': False, 'is_client_return': False,
        'from_location': {'code': 44, 'city': 'Москва', 'country_code': 'RU'},
        'to_location': {'code': 438, 'city': 'Калуга', 'country_code': 'RU'},
        'packages': [{'number': '1', 'weight': 5000}], 'recipient': {'name': 'Покупатель'},
        'sender': {'name': 'ИП Продавец'}, 'statuses': list(statuses),
    }


def reply(entity):
    request = {'request_uuid': str(uuid4()), 'type': 'CREATE', 'date_time': moment(19), 'state': 'SUCCESSFUL'}
    return {'entity': entity, 'requests': [request], 'related_entities': []}


def refusal(code, message):
    """ CDEK's reply to a request of an order it doesn't know """
    errors = [{'code': code, 'additional_code': '0x7B234F39', 'message': message}]
    return {'requests': [{'type': 'GET', 'date_time': moment(22), 'state': 'INVALID', 'errors': errors}], 'related_entities': []}


class CdekTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        ShopUser.objects.create(phone='000')  # the system user, under whom CDEK's changes are recorded
        cls.seller = Contractor.objects.create(code='seller', name='ИП Продавец', is_seller=True)
        cls.account = CdekAccount.objects.create(seller=cls.seller, enabled=True, client_id='client-id', client_secret='client-secret')
        cls.customer = ShopUser.objects.create(phone='+79161234567', name='Покупатель')

    def setUp(self):
        mock_constance(self)
        cache.clear()
        self.addCleanup(cache.clear)
        self.cdek = OpenAPIMock(self, {'Authorization': 'Bearer token-1', 'Accept': 'application/json'})
        self.enterContext(patch('integrations.cdek.client.urlopen', side_effect=self.cdek))

    def order(self, **fields):
        return Order.objects.create(**{
            'user': self.customer, 'site': Site.objects.get_current(), 'seller': self.seller,
            'delivery': Order.DELIVERY_CDEK, 'delivery_tracking_number': NUMBER, 'status': Order.STATUS_COLLECTED, **fields,
        })

    def shipment(self, order, **fields):
        return Shipment.objects.create(**{
            'order': order, 'account': self.account, 'origin': Shipment.ORIGIN_ATTACHED, 'uuid': FIRST,
            'cdek_number': NUMBER, **fields,
        })

    def other_account(self, enabled=True):
        """ Another seller's account, with keys of its own """
        seller = Contractor.objects.create(code='other', name='ООО Другой', is_seller=True)
        return CdekAccount.objects.create(seller=seller, enabled=enabled, client_id='other-id', client_secret='other-secret')

    def expect_token(self, token='token-1', keys=KEYS, status=200):
        response = {'access_token': token, 'expires_in': 3599, 'token_type': 'bearer', 'scope': 'order:all', 'jti': str(uuid4())}
        if status != 200:
            response = {'error': 'invalid_client'}
        self.cdek.expect(SPEC, TOKEN, 'POST', response, form=keys, status=status, headers={'Authorization': None})

    def expect_order(self, entity, uuid=FIRST):
        self.cdek.expect(SPEC, ORDER, 'GET', reply(entity), path_params={'uuid': uuid})


class ClientTests(CdekTestCase):
    def test_takes_a_token_once_and_keeps_it_while_it_lives(self):
        self.expect_token()
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [])
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [])
        self.assertEqual(client.request(self.account, 'GET', WEBHOOKS), [])
        self.assertEqual(client.request(self.account, 'GET', WEBHOOKS), [])

        with patch.object(client, 'cache') as kept:
            kept.get.return_value = None
            self.expect_token('token-2')
            self.assertEqual(client.token(self.account), 'token-2')
        kept.set.assert_called_once_with(client.token_key(self.account), 'token-2', 3599 - client.TOKEN_MARGIN)

    def test_changed_keys_take_a_new_token(self):
        before = client.token_key(self.account)
        self.account.client_secret = 'other-secret'
        self.assertNotEqual(client.token_key(self.account), before)
        self.account.client_secret = 'client-secret'
        self.account.test = True
        self.assertNotEqual(client.token_key(self.account), before)

    def test_a_test_account_goes_to_the_test_environment(self):
        self.assertEqual(client.base_url(CdekAccount(test=True)), 'https://api.edu.cdek.ru')
        self.assertEqual(client.base_url(CdekAccount(test=False)), 'https://api.cdek.ru')

    def test_renews_once_a_token_that_cdek_no_longer_takes(self):
        cache.set(client.token_key(self.account), 'old-token')
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', EXPIRED, status=401, headers={'Authorization': 'Bearer old-token'})
        self.expect_token('token-2')
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [], headers={'Authorization': 'Bearer token-2'})
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(client.request(self.account, 'GET', WEBHOOKS), [])
        self.assertEqual(cache.get(client.token_key(self.account)), 'token-2')

        self.cdek.expect(SPEC, WEBHOOKS, 'GET', EXPIRED, status=401, headers={'Authorization': 'Bearer token-2'})
        self.expect_token('token-3')
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', EXPIRED, status=401, headers={'Authorization': 'Bearer token-3'})
        with self.assertLogs('cdek', 'WARNING'), self.assertRaises(client.CdekError) as raised:
            client.request(self.account, 'GET', WEBHOOKS)
        self.assertEqual((raised.exception.status, raised.exception.codes), (401, ('v2_authorization_incorrect',)))

    def test_wrong_keys_raise_cdeks_error_once(self):
        self.cdek.expect(SPEC, TOKEN, 'POST', {'error': 'invalid_client'}, form=KEYS, status=401, headers={'Authorization': None})
        with self.assertLogs('cdek', 'WARNING') as logs, self.assertRaises(client.CdekError) as raised:
            client.request(self.account, 'GET', WEBHOOKS)
        self.assertEqual((str(raised.exception), raised.exception.status), ('invalid_client', 401))
        self.assertNotIn('client-secret', '\n'.join(logs.output))

    def test_refusals_raise_cdeks_errors_and_failures_of_the_moment_an_os_error(self):
        self.expect_token()
        self.cdek.expect(SPEC, ORDER, 'GET', refusal('v2_entity_not_found', f'Entity is not found by uuid {FIRST}'),
                         path_params={'uuid': FIRST}, status=404)
        with self.assertLogs('cdek', 'WARNING'), self.assertRaises(client.CdekError) as raised:
            client.request(self.account, 'GET', f'/v2/orders/{FIRST}')
        error = raised.exception
        self.assertEqual((str(error), error.status, error.codes), (f'Entity is not found by uuid {FIRST}', 404, ('v2_entity_not_found',)))
        self.assertTrue(error.not_found)

        for code in (429, 502):
            with self.subTest(code=code):
                self.cdek.expect(SPEC, WEBHOOKS, 'GET', b'Bad gateway', status=code)
                with self.assertRaises(HTTPError) as raised:
                    client.request(self.account, 'GET', WEBHOOKS)
                self.assertIsInstance(raised.exception, OSError)  # which the tasks retry

    def test_reads_the_errors_of_either_place(self):
        self.assertEqual(client.errors('{"errors": [{"code": "v2_bad_request", "message": "Плохо"}]}'), (['Плохо'], ['v2_bad_request']))
        self.assertEqual(client.errors('{"error": "invalid_client", "error_description": "Bad"}'), (['Bad'], ['invalid_client']))
        self.assertEqual(client.errors('<html>'), ([], []))
        self.assertEqual(client.errors('[]'), ([], []))


class TrackingTests(CdekTestCase):
    def sync(self, shipment, *statuses, number=NUMBER):
        return tracking.sync(shipment.pk, reply(cdek_order(shipment.uuid, number, *statuses)))

    def test_statuses_move_the_order_forward_and_give_its_dates(self):
        order = self.order()
        shipment = self.shipment(order, cdek_number='')
        created = status('CREATED', 19)
        self.assertFalse(self.sync(shipment, created))
        shipment.refresh_from_db()
        self.assertEqual((shipment.status, shipment.status_at, shipment.cdek_number), ('CREATED', datetime(2026, 12, 19, 10, tzinfo=UTC), NUMBER))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_COLLECTED)

        received = status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)
        self.assertTrue(self.sync(shipment, received, created))
        order.refresh_from_db()
        self.assertEqual((order.status, order.delivery_dispatch_date, order.delivery_handing_date), (Order.STATUS_SENT, date(2026, 12, 20), None))
        entry = LogEntry.objects.get(content_type__model='order', object_id=str(order.pk))
        self.assertEqual(entry.user, ShopUser.objects.system_user())

        waiting = status('ACCEPTED_AT_PICK_UP_POINT', 21)
        self.assertTrue(self.sync(shipment, waiting, status('TAKEN_BY_TRANSPORTER_FROM_SENDER_CITY', 20, 15), received, created))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_DELIVERED)

        self.assertTrue(self.sync(shipment, status('DELIVERED', 23), waiting, received, created))
        order.refresh_from_db()
        self.assertEqual((order.status, order.delivery_dispatch_date, order.delivery_handing_date),
                         (Order.STATUS_DONE, date(2026, 12, 20), date(2026, 12, 23)))
        shipment.refresh_from_db()
        self.assertEqual((shipment.status, shipment.state), ('DELIVERED', Shipment.STATE_REGISTERED))

    def test_the_dates_staff_gave_stay(self):
        order = self.order(status=Order.STATUS_DELIVERED, delivery_dispatch_date=date(2026, 12, 18), delivery_handing_date=date(2026, 12, 25))
        self.assertTrue(self.sync(self.shipment(order), status('DELIVERED', 23), status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)))
        order.refresh_from_db()
        self.assertEqual((order.status, order.delivery_dispatch_date, order.delivery_handing_date),
                         (Order.STATUS_DONE, date(2026, 12, 18), date(2026, 12, 25)))

    def test_statuses_never_move_an_order_back_or_change_a_closed_one(self):
        for order_status, code in (
            (Order.STATUS_DELIVERED, 'RECEIVED_AT_SHIPMENT_WAREHOUSE'),
            (Order.STATUS_DONE, 'NOT_DELIVERED'),
            (Order.STATUS_CANCELED, 'DELIVERED'),
            (Order.STATUS_PROBLEM, 'DELIVERED'),
        ):
            with self.subTest(status=order_status, code=code):
                order = self.order(status=order_status)
                shipment = self.shipment(order, uuid=uuid4())
                self.assertFalse(self.sync(shipment, status(code, 21)))
                order.refresh_from_db()
                self.assertEqual((order.status, order.alert, order.delivery_dispatch_date), (order_status, '', None))
                shipment.refresh_from_db()
                self.assertEqual(shipment.status, code)

    def test_a_parcel_not_handed_alerts_the_managers_once(self):
        order = self.order(status=Order.STATUS_DELIVERED, alert='Позвонить')
        shipment = self.shipment(order)
        not_handed = status('NOT_DELIVERED', 28)
        self.assertTrue(self.sync(shipment, not_handed, status('ACCEPTED_AT_PICK_UP_POINT', 21)))
        order.refresh_from_db()
        self.assertEqual((order.status, order.alert), (Order.STATUS_RETURNING, f'{tracking.RETURN_ALERT}\nПозвонить'))

        Order.objects.filter(pk=order.pk).update(alert='')  # a manager clears it
        self.assertFalse(self.sync(shipment, not_handed))
        order.refresh_from_db()
        self.assertEqual(order.alert, '')

    def test_a_change_waits_while_a_staff_page_holds_the_order(self):
        staff = ShopUser.objects.create(phone='+79990000000', is_staff=True)
        order = self.order(owner=staff, lock_token=uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        shipment = self.shipment(order, status='CREATED')
        with self.assertLogs('cdek', 'INFO'):
            self.assertIsNone(self.sync(shipment, status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)))
        shipment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((shipment.status, order.status, order.owner), ('CREATED', Order.STATUS_COLLECTED, staff))

        Order.objects.filter(pk=order.pk).update(locked_until=timezone.now() - timedelta(minutes=1))  # the lease ended
        self.assertTrue(self.sync(shipment, status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)))
        order.refresh_from_db()
        self.assertEqual((order.status, order.owner, order.lock_token), (Order.STATUS_SENT, None, None))

    def test_an_invalid_cdek_order_ends_the_shipment(self):
        order = self.order()
        shipment = self.shipment(order)
        self.assertFalse(self.sync(shipment, status('INVALID', 20), status('CREATED', 19)))
        shipment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((shipment.state, shipment.status, order.status), (Shipment.STATE_FAILED, 'INVALID', Order.STATUS_COLLECTED))

    def test_a_cdek_order_deleted_in_cdeks_own_account_takes_its_number_away(self):
        order = self.order(alert='Позвонить')
        shipment = self.shipment(order)
        self.assertTrue(self.sync(shipment, status('REMOVED', 20), status('CREATED', 19)))
        shipment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((shipment.state, shipment.status), (Shipment.STATE_CANCELLED, 'REMOVED'))
        self.assertEqual((order.status, order.delivery_tracking_number, order.alert),
                         (Order.STATUS_COLLECTED, '', f'СДЭК: заказ {NUMBER} удалён\nПозвонить'))

    def test_of_statuses_set_in_the_same_second_the_one_cdek_lists_first_is_the_latest(self):
        order = self.order(status=Order.STATUS_SENT)
        self.assertTrue(self.sync(self.shipment(order), status('DELIVERED', 23), status('ACCEPTED_AT_PICK_UP_POINT', 23),
                                  status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_DONE)

    def test_a_moment_without_an_offset_is_utcs(self):
        entity = {'statuses': [{'code': 'RECEIVED_AT_SHIPMENT_WAREHOUSE', 'date_time': moment(20)},
                               {'code': 'CREATED', 'date_time': '2026-12-19T10:00:00'}]}
        self.assertEqual(tracking.statuses(entity), [('CREATED', datetime(2026, 12, 19, 10, tzinfo=UTC)),
                                                     ('RECEIVED_AT_SHIPMENT_WAREHOUSE', datetime(2026, 12, 20, 10, tzinfo=UTC))])

    def test_a_number_that_is_not_one_is_not_taken(self):
        shipment = self.shipment(self.order())
        self.sync(shipment, status('CREATED', 19), number=True)
        shipment.refresh_from_db()
        self.assertEqual(shipment.cdek_number, NUMBER)

    def test_statuses_cdek_deleted_and_cancelled_shipments_are_ignored(self):
        order = self.order()
        shipment = self.shipment(order)
        self.assertTrue(self.sync(shipment, status('DELIVERED', 23, deleted=True), status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_SENT)

        Shipment.objects.filter(pk=shipment.pk).update(state=Shipment.STATE_CANCELLED)
        self.assertFalse(self.sync(shipment, status('DELIVERED', 23)))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_SENT)


class SyncTaskTests(CdekTestCase):
    def test_reads_the_shipments_cdek_order_and_records_the_exchange(self):
        order = self.order()
        shipment = self.shipment(order)
        self.expect_token()
        self.expect_order(cdek_order(FIRST, NUMBER, status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)))
        self.assertTrue(tasks.sync_shipment.run(shipment.pk))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_SENT)
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.sync_shipment')
        self.assertEqual((check.failures, check.error), (0, ''))
        self.assertIsNotNone(check.last_success_at)
        self.assertEqual((health.subject(check), health.name(check)), ('СДЭК', 'уведомления о статусах отправлений СДЭК'))

    def test_a_shipment_cdek_no_longer_has_fails(self):
        shipment = self.shipment(self.order())
        self.expect_token()
        self.cdek.expect(SPEC, ORDER, 'GET', refusal('v2_entity_not_found', 'Entity is not found'), path_params={'uuid': FIRST}, status=404)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertFalse(tasks.sync_shipment.run(shipment.pk))
        shipment.refresh_from_db()
        self.assertEqual(shipment.state, Shipment.STATE_FAILED)
        self.assertFalse(tasks.sync_shipment.run(shipment.pk))  # no longer polled

    def test_retries_a_failure_of_the_moment(self):
        shipment = self.shipment(self.order())
        self.expect_token()
        self.cdek.expect(SPEC, ORDER, 'GET', b'Service unavailable', path_params={'uuid': FIRST}, status=503)
        with patch.object(tasks.sync_shipment, 'retry', side_effect=lambda *, exc, **kwargs: exc) as retry:
            with self.assertRaises(HTTPError):
                tasks.sync_shipment.run(shipment.pk)
        self.assertEqual(retry.call_args.kwargs['exc'].code, 503)
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.sync_shipment')
        self.assertEqual(check.failures, 1)

    def test_polls_the_shipments_on_their_way(self):
        other_seller = Contractor.objects.create(code='other', name='ООО Другой', is_seller=True)
        disabled = CdekAccount.objects.create(seller=other_seller, enabled=False, client_id='other', client_secret='other')
        on_the_way = self.shipment(self.order(), status='RECEIVED_AT_SHIPMENT_WAREHOUSE')
        self.shipment(self.order(), uuid=uuid4(), status='DELIVERED')
        self.shipment(self.order(), uuid=uuid4(), state=Shipment.STATE_CANCELLED)
        self.shipment(self.order(), uuid=uuid4(), state=Shipment.STATE_FAILED)
        self.shipment(self.order(), uuid=None)
        self.shipment(self.order(seller=other_seller), uuid=uuid4(), account=disabled)
        old = self.shipment(self.order(), uuid=uuid4())
        Shipment.objects.filter(pk=old.pk).update(created=timezone.now() - tasks.POLLED_FOR - timedelta(days=1))

        self.expect_token()
        self.expect_order(cdek_order(FIRST, NUMBER, status('ACCEPTED_AT_PICK_UP_POINT', 21)))
        self.assertEqual(tasks.sync_open_shipments.run(), 1)
        on_the_way.order.refresh_from_db()
        self.assertEqual(on_the_way.order.status, Order.STATUS_DELIVERED)
        self.assertTrue(HealthCheck.objects.filter(integration=None, operation='integrations.cdek.tasks.sync_open_shipments').exists())

    def test_a_refusal_holds_up_no_other_shipment_or_account(self):
        other = self.other_account()
        refused = self.shipment(self.order(), status='CREATED')
        on_the_way = self.shipment(self.order(), uuid=SECOND, status='CREATED')
        for _ in range(2):  # shipments of an account whose keys CDEK refuses: the second isn't asked for
            self.shipment(self.order(seller=other.seller), uuid=uuid4(), account=other)

        self.expect_token()
        self.cdek.expect(SPEC, ORDER, 'GET', refusal('v2_internal_error', 'Ошибка'), path_params={'uuid': FIRST}, status=400)
        self.expect_order(cdek_order(SECOND, NUMBER, status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20)), uuid=SECOND)
        self.expect_token(keys=OTHER_KEYS, status=401)
        with self.assertLogs('cdek', 'WARNING'), self.assertRaises(client.CdekError) as raised:
            tasks.sync_open_shipments.run()
        self.assertEqual(raised.exception.codes, ('v2_internal_error',))
        on_the_way.order.refresh_from_db()
        self.assertEqual(on_the_way.order.status, Order.STATUS_SENT)
        refused.refresh_from_db()
        self.assertEqual((refused.state, refused.status), (Shipment.STATE_REGISTERED, 'CREATED'))
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.sync_open_shipments')
        self.assertEqual((check.failures, check.error.splitlines()[0]), (1, 'HTTP 400: Ошибка'))


class AttachTests(CdekTestCase):
    def setUp(self):
        super().setUp()
        self.alert_order = self.enterContext(patch('integrations.cdek.tasks.alert_order'))

    def expect_lookup(self, number, entity=None, *, status=200):
        response = reply(entity) if status == 200 else refusal('v2_order_not_found', f'Order not found by cdek_number {number}')
        self.cdek.expect(SPEC, ORDERS, 'GET', response, query={'cdek_number': [number]}, status=status)

    def test_attaches_the_number_staff_typed_and_tracks_it(self):
        order = self.order()
        self.expect_token()
        self.expect_lookup(NUMBER, cdek_order(FIRST, NUMBER, status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20), status('CREATED', 19)))
        self.assertEqual(tasks.attach_shipment.run(order.pk), 'attached')
        shipment = order.shipments.get()
        self.assertEqual((shipment.account, shipment.origin, shipment.state, shipment.uuid, shipment.cdek_number, shipment.status),
                         (self.account, Shipment.ORIGIN_ATTACHED, Shipment.STATE_REGISTERED, FIRST, NUMBER, 'RECEIVED_AT_SHIPMENT_WAREHOUSE'))
        order.refresh_from_db()
        self.assertEqual((order.status, order.delivery_dispatch_date), (Order.STATUS_SENT, date(2026, 12, 20)))
        self.assertTrue(HealthCheck.objects.filter(integration=None, operation='integrations.cdek.tasks.attach_shipment').exists())

        self.assertEqual(tasks.attach_shipment.run(order.pk), 'attached')  # once
        self.assertEqual(order.shipments.count(), 1)

    def test_the_buyers_draft_becomes_the_attached_shipment(self):
        order = self.order(status=Order.STATUS_ACCEPTED)
        draft = self.shipment(order, origin=Shipment.ORIGIN_BUYER, state=Shipment.STATE_DRAFT, uuid=None, cdek_number='',
                              mode=Shipment.MODE_OFFICE, point_code='KLG1', point_address='Калуга, ул. Глаголева, 2А',
                              city_code=438, city='Калуга')
        self.expect_token()
        self.expect_lookup(NUMBER, cdek_order(FIRST, NUMBER, status('CREATED', 21)))
        self.assertEqual(tasks.attach_shipment.run(order.pk), 'attached')
        shipment = order.shipments.get()
        self.assertEqual(shipment.pk, draft.pk)
        self.assertEqual((shipment.origin, shipment.state, shipment.uuid, shipment.cdek_number, shipment.point_code, shipment.city_code),
                         (Shipment.ORIGIN_ATTACHED, Shipment.STATE_REGISTERED, FIRST, NUMBER, 'KLG1', 438))

    def test_a_changed_number_replaces_the_shipment(self):
        order = self.order(delivery_tracking_number=' 1106000002 ')
        before = self.shipment(order)
        self.expect_token()
        self.expect_lookup('1106000002', cdek_order(SECOND, '1106000002', status('CREATED', 21)))
        self.assertEqual(tasks.attach_shipment.run(order.pk), 'attached')
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_CANCELLED)
        self.assertEqual(order.shipments.exclude(state=Shipment.STATE_CANCELLED).get().uuid, SECOND)

    def test_a_changed_seller_attaches_the_number_through_its_own_account(self):
        other = self.other_account()
        order = self.order(seller=other.seller)
        before = self.shipment(order)
        self.expect_token('token-2', keys=OTHER_KEYS)
        self.cdek.expect(SPEC, ORDERS, 'GET', reply(cdek_order(SECOND, NUMBER, status('CREATED', 21))), query={'cdek_number': [NUMBER]},
                         headers={'Authorization': 'Bearer token-2'})
        self.assertEqual(tasks.attach_shipment.run(order.pk), 'attached')
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_CANCELLED)
        self.assertEqual(order.shipments.exclude(state=Shipment.STATE_CANCELLED).get().account, other)

    def test_a_shipment_whose_number_or_seller_is_gone_stops_moving_the_order(self):
        order = self.order(delivery_tracking_number='1106000002')
        before = self.shipment(order)
        self.expect_token()
        self.expect_lookup('1106000002', status=400)
        with self.assertLogs('cdek', 'INFO'):
            self.assertEqual(tasks.attach_shipment.run(order.pk), 'not found')
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_CANCELLED)

        order = self.order(seller=self.other_account(enabled=False).seller)
        before = self.shipment(order, uuid=SECOND)
        self.assertEqual(tasks.attach_shipment.run(order.pk), 'detached')
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_CANCELLED)

    def test_an_order_without_a_number_account_or_delivery_by_cdek_is_no_longer_tracked(self):
        for fields in ({'delivery_tracking_number': ''}, {'delivery': Order.DELIVERY_COURIER}):
            with self.subTest(fields=fields):
                order = self.order(**fields)
                shipment = self.shipment(order, uuid=uuid4())
                self.assertEqual(tasks.attach_shipment.run(order.pk), 'detached')
                shipment.refresh_from_db()
                self.assertEqual(shipment.state, Shipment.STATE_CANCELLED)
                self.assertIsNone(tasks.attach_shipment.run(order.pk))

        CdekAccount.objects.filter(pk=self.account.pk).update(enabled=False)
        self.assertIsNone(tasks.attach_shipment.run(self.order().pk))
        seller = Contractor.objects.create(code='other', name='ООО Без договора', is_seller=True)
        self.assertIsNone(tasks.attach_shipment.run(self.order(seller=seller).pk))
        self.assertIsNone(tasks.attach_shipment.run(0))
        self.alert_order.delay_on_commit.assert_not_called()

    def test_a_number_cdek_does_not_know_raises_an_alert(self):
        order = self.order(alert='Позвонить')
        self.expect_token()
        self.expect_lookup(NUMBER, status=400)
        with self.assertLogs('cdek', 'INFO'):
            self.assertEqual(tasks.attach_shipment.run(order.pk), 'not found')
        self.alert_order.delay_on_commit.assert_called_once_with(order.pk, NUMBER, f'СДЭК: заказ {NUMBER} не найден')
        self.assertFalse(order.shipments.exists())
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.attach_shipment')
        self.assertEqual(check.failures, 0)  # the order's problem, not the exchange's

        Order.objects.filter(pk=order.pk).update(alert=f'СДЭК: заказ {NUMBER} не найден')
        self.expect_lookup(NUMBER, status=400)
        with self.assertLogs('cdek', 'INFO'):
            tasks.attach_shipment.run(order.pk)
        self.alert_order.delay_on_commit.assert_called_once()

    def test_a_number_of_another_contract_raises_an_alert(self):
        order = self.order()
        before = self.shipment(order, cdek_number='1106000009')  # of the number the order had before
        self.expect_token()
        self.cdek.expect(SPEC, ORDERS, 'GET', refusal('v2_entity_forbidden', f'Entity is forbidden {SECOND}'),
                         query={'cdek_number': [NUMBER]}, status=400)
        with self.assertLogs('cdek', 'INFO'):
            self.assertEqual(tasks.attach_shipment.run(order.pk), 'not found')
        self.alert_order.delay_on_commit.assert_called_once_with(
            order.pk, NUMBER, f'СДЭК: заказ {NUMBER} не по нашему договору, статусы не отслеживаются')
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_CANCELLED)
        self.assertFalse(order.shipments.exclude(state=Shipment.STATE_CANCELLED).exists())
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.attach_shipment')
        self.assertEqual(check.failures, 0)  # the order's problem, not the exchange's

    def test_a_number_that_is_not_cdeks_raises_an_alert_without_asking_cdek(self):
        for number in ('RU123456789CN', '1' * 19):
            with self.subTest(number=number):
                order = self.order(delivery_tracking_number=number)
                before = self.shipment(order, uuid=uuid4())
                self.assertEqual(tasks.attach_shipment.run(order.pk), 'not found')
                self.alert_order.delay_on_commit.assert_called_once_with(order.pk, number, f'СДЭК: {number} не номер заказа СДЭК')
                self.alert_order.reset_mock()
                before.refresh_from_db()
                self.assertEqual(before.state, Shipment.STATE_CANCELLED)

    def test_cdeks_other_refusals_are_the_exchanges_failure(self):
        order = self.order()
        before = self.shipment(order, cdek_number='1106000009')
        self.expect_token(status=400)  # refused keys, as CDEK's description has it
        with self.assertRaises(client.CdekError) as raised, self.assertLogs('cdek', 'WARNING'):
            tasks.attach_shipment.run(order.pk)
        self.assertEqual(raised.exception.status, 400)

        self.expect_token()
        self.cdek.expect(SPEC, ORDERS, 'GET', refusal('v2_internal_error', 'Ошибка'), query={'cdek_number': [NUMBER]}, status=400)
        with self.assertRaises(client.CdekError), self.assertLogs('cdek', 'WARNING'):
            tasks.attach_shipment.run(order.pk)

        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.attach_shipment')
        self.assertEqual(check.failures, 2)
        self.alert_order.delay_on_commit.assert_not_called()
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_REGISTERED)

    def test_a_seller_given_an_account_meanwhile_keeps_the_shipment_attached_through_it(self):
        seller = Contractor.objects.create(code='other', name='ООО Без договора', is_seller=True)
        order = self.order(seller=seller)
        locked = order_lock.locked_order

        def meanwhile(order_id, **filters):
            # the seller changes, and the attachment its change queued attaches the number, before this task locks
            Order.objects.filter(pk=order_id).update(seller=self.seller)
            self.shipment(Order.objects.get(pk=order_id))
            return locked(order_id, **filters)

        with patch.object(order_lock, 'locked_order', side_effect=meanwhile):
            self.assertIsNone(tasks.attach_shipment.run(order.pk))
        self.assertEqual(order.shipments.get().state, Shipment.STATE_REGISTERED)

    def test_a_number_staff_change_during_the_lookup_is_left_to_its_own_attachment(self):
        order = self.order()
        before = self.shipment(order, uuid=SECOND, cdek_number='1106000009')

        def lookup(request, **kwargs):
            Order.objects.filter(pk=order.pk).update(delivery_tracking_number='1106000002')  # a manager fixes a typo
            return self.cdek(request, **kwargs)

        self.expect_token()
        self.expect_lookup(NUMBER, status=400)
        with patch('integrations.cdek.client.urlopen', side_effect=lookup), self.assertLogs('cdek', 'INFO'):
            self.assertIsNone(tasks.attach_shipment.run(order.pk))
        self.alert_order.delay_on_commit.assert_not_called()
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_REGISTERED)

    def test_a_reply_without_a_valid_uuid_is_the_exchanges_failure(self):
        order = self.order()
        self.expect_token()
        self.cdek.expect(SPEC, ORDERS, 'GET', b'{"entity": {"uuid": "1106000001"}, "requests": []}', query={'cdek_number': [NUMBER]})
        with self.assertRaises(client.CdekError):
            tasks.attach_shipment.run(order.pk)
        self.assertFalse(order.shipments.exists())
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.attach_shipment')
        self.assertEqual(check.failures, 1)

    def test_a_number_of_another_order_raises_an_alert(self):
        other = self.order()
        self.shipment(other)
        order = self.order()
        before = self.shipment(order, uuid=SECOND, cdek_number='1106000002')
        self.expect_token()
        self.expect_lookup(NUMBER, cdek_order(FIRST, NUMBER, status('CREATED', 19)))
        self.assertEqual(tasks.attach_shipment.run(order.pk), 'taken')
        self.assertFalse(order.shipments.exclude(state=Shipment.STATE_CANCELLED).exists())
        before.refresh_from_db()
        self.assertEqual(before.state, Shipment.STATE_CANCELLED)
        self.alert_order.delay_on_commit.assert_called_once_with(order.pk, NUMBER, f'СДЭК: заказ {NUMBER} указан в заказе {other.pk}')


class AlertTests(CdekTestCase):
    def test_puts_the_line_first_in_the_alert_the_order_has_then_once(self):
        order = self.order(alert='Позвонить')
        text = f'СДЭК: заказ {NUMBER} не найден'
        self.assertNotEqual(tasks.alert_order.run(order.pk, NUMBER, text), 'unchanged')
        order.refresh_from_db()
        self.assertEqual(order.alert, f'{text}\nПозвонить')
        entry = LogEntry.objects.get(content_type__model='order', object_id=str(order.pk))
        self.assertEqual(entry.user, ShopUser.objects.system_user())
        self.assertEqual(tasks.alert_order.run(order.pk, NUMBER, text), 'unchanged')

    def test_a_number_staff_changed_since_gets_no_alert(self):
        order = self.order(delivery_tracking_number='1106000002')
        self.assertEqual(tasks.alert_order.run(order.pk, NUMBER, f'СДЭК: заказ {NUMBER} не найден'), 'unchanged')
        order.refresh_from_db()
        self.assertEqual(order.alert, '')

    def test_waits_while_a_staff_page_holds_the_order(self):
        staff = ShopUser.objects.create(phone='+79990000000', is_staff=True)
        order = self.order(owner=staff, lock_token=uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        with patch.object(tasks.alert_order, 'retry', side_effect=lambda **kwargs: RuntimeError(kwargs)) as retry, \
                self.assertRaises(RuntimeError):
            tasks.alert_order.run(order.pk, NUMBER, f'СДЭК: заказ {NUMBER} не найден')
        retry.assert_called_once_with(countdown=600)
        order.refresh_from_db()
        self.assertEqual((order.alert, order.owner), ('', staff))


class SignalTests(CdekTestCase):
    def setUp(self):
        super().setUp()
        self.attach = self.enterContext(patch('integrations.cdek.signals.attach_shipment'))
        self.subscribe = self.enterContext(patch('integrations.cdek.signals.ensure_webhooks'))

    def test_a_cdek_number_typed_or_taken_away_queues_its_attachment(self):
        order = self.order()
        self.attach.delay_on_commit.assert_called_once_with(order.pk)
        for fields in (
            {'delivery_tracking_number': '1106000002'},
            {'seller': Contractor.objects.create(code='other', name='ООО Другой')},
            {'delivery': Order.DELIVERY_COURIER},
        ):
            with self.subTest(fields=fields):
                self.attach.reset_mock()
                for name, value in fields.items():
                    setattr(order, name, value)
                order.save()
                self.attach.delay_on_commit.assert_called_once_with(order.pk)

        self.attach.reset_mock()
        order.delivery_tracking_number = '1106000003'  # of another carrier now
        order.comment = 'Перезвонить'
        order.save()
        self.attach.delay_on_commit.assert_not_called()

    def test_other_orders_and_changes_queue_nothing(self):
        order = self.order(delivery_tracking_number='')
        Order.objects.create(user=self.customer, site=Site.objects.get_current(), delivery=Order.DELIVERY_COURIER,
                             delivery_tracking_number=NUMBER)
        order.manager_comment = 'Собран'
        order.save()
        self.attach.delay_on_commit.assert_not_called()

    def test_an_enabled_account_is_subscribed_at_once(self):
        self.account.save()
        self.subscribe.delay_on_commit.assert_called_once_with()
        self.subscribe.reset_mock()
        self.account.enabled = False
        self.account.save()
        self.subscribe.delay_on_commit.assert_not_called()


class WebhookTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        seller = Contractor.objects.create(code='seller', name='ИП Продавец', is_seller=True)
        cls.account = CdekAccount.objects.create(seller=seller, enabled=True, client_id='client-id', client_secret='client-secret')
        order = Order.objects.create(user=ShopUser.objects.create(phone='+79161234567'), site=Site.objects.get_current(), seller=seller)
        cls.shipment = Shipment.objects.create(order=order, account=cls.account, origin=Shipment.ORIGIN_ATTACHED, uuid=FIRST, cdek_number=NUMBER)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.publish = self.enterContext(patch('integrations.cdek.views.sync_shipment.apply_async'))

    def post(self, payload, *, token=None):
        query = {'token': self.account.webhook_token if token is None else token}
        return self.client.post(reverse('cdek-webhook', query=query), payload, content_type='application/json')

    def notice(self, uuid=FIRST, kind='ORDER_STATUS'):
        attributes = {'is_return': False, 'cdek_number': NUMBER, 'number': '1', 'status_code': '3', 'code': 'RECEIVED_AT_SHIPMENT_WAREHOUSE',
                      'status_date_time': moment(20)}
        return {'type': kind, 'date_time': moment(20), 'uuid': str(uuid), 'attributes': attributes}

    def test_queues_the_sync_of_the_shipment(self):
        self.assertEqual(reverse('cdek-webhook'), tasks.WEBHOOK_PATH)
        self.assertEqual(self.post(self.notice()).status_code, 200)
        self.publish.assert_called_once_with((self.shipment.pk,), retry=False)

    def test_refuses_a_wrong_token_and_a_disabled_account(self):
        for token in ('wrong', ''):
            with self.subTest(token=token):
                self.assertEqual(self.post(self.notice(), token=token).status_code, 403)
        self.assertEqual(self.client.post(tasks.WEBHOOK_PATH, self.notice(), content_type='application/json').status_code, 403)
        CdekAccount.objects.filter(pk=self.account.pk).update(enabled=False)
        self.assertEqual(self.post(self.notice()).status_code, 403)
        self.assertEqual(self.client.get(reverse('cdek-webhook', query={'token': self.account.webhook_token})).status_code, 405)
        self.publish.assert_not_called()

    def test_acknowledges_other_events_and_orders_it_does_not_track(self):
        seller = Contractor.objects.create(code='other', name='ООО Другой', is_seller=True)
        other = CdekAccount.objects.create(seller=seller, enabled=True, client_id='other', client_secret='other')
        cancelled = Shipment.objects.create(order=self.shipment.order, account=self.account, origin=Shipment.ORIGIN_ATTACHED,
                                            uuid=SECOND, state=Shipment.STATE_CANCELLED)
        for payload, token in (
            (self.notice(kind='PRINT_FORM'), None),
            (self.notice(uuid4()), None),
            (self.notice(cancelled.uuid), None),
            (self.notice(), other.webhook_token),  # another account's order
        ):
            with self.subTest(payload=payload, token=token):
                self.assertEqual(self.post(payload, token=token).status_code, 200)
        self.publish.assert_not_called()

    def test_refuses_malformed_posts(self):
        for payload in (b'{', [], {'type': 'ORDER_STATUS', 'uuid': 'not-a-uuid'}, {'type': 'ORDER_STATUS'}):
            with self.subTest(payload=payload):
                self.assertEqual(self.post(payload).status_code, 400)
        self.publish.assert_not_called()

    def test_answers_503_when_the_sync_cannot_be_queued(self):
        self.publish.side_effect = OperationalError
        with self.assertLogs('cdek', 'ERROR'):
            self.assertEqual(self.post(self.notice()).status_code, 503)


class SubscriptionTests(CdekTestCase):
    def test_renews_the_subscription_of_each_enabled_account(self):
        seller = Contractor.objects.create(code='other', name='ООО Другой', is_seller=True)
        CdekAccount.objects.create(seller=seller, enabled=False, client_id='other', client_secret='other')
        url = f'https://{Site.objects.get_current().domain}{tasks.WEBHOOK_PATH}?token={self.account.webhook_token}'
        ours, print_forms, others = uuid4(), uuid4(), uuid4()
        self.expect_token()
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [
            {'uuid': str(ours), 'type': 'ORDER_STATUS', 'url': url.replace(self.account.webhook_token, 'old-token')},
            {'uuid': str(print_forms), 'type': 'PRINT_FORM', 'url': url},
            {'uuid': str(others), 'type': 'ORDER_STATUS', 'url': 'https://crm.example/cdek/'},
        ])
        self.cdek.expect(SPEC, WEBHOOK, 'DELETE', {'entity': {'uuid': str(ours)}, 'requests': []}, path_params={'uuid': ours})
        self.cdek.expect(SPEC, WEBHOOKS, 'POST', {'entity': {'uuid': str(uuid4())}, 'requests': []},
                         body={'type': 'ORDER_STATUS', 'url': url})
        self.assertEqual(tasks.ensure_webhooks.run(), 1)
        self.assertTrue(HealthCheck.objects.filter(integration=None, operation='integrations.cdek.tasks.ensure_webhooks').exists())

    def test_a_subscription_cdek_did_not_make_is_the_runs_failure(self):
        url = tasks.webhook_url(self.account)
        self.expect_token()
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [])
        errors = [{'code': 'v2_field_is_invalid', 'message': 'Неверный адрес'}]
        self.cdek.expect(SPEC, WEBHOOKS, 'POST', {'requests': [{'type': 'CREATE', 'state': 'INVALID', 'date_time': moment(22), 'errors': errors}]},
                         body={'type': 'ORDER_STATUS', 'url': url})
        with self.assertRaises(client.CdekError) as raised:
            tasks.ensure_webhooks.run()
        self.assertEqual((str(raised.exception), raised.exception.codes), ('Неверный адрес', ('v2_field_is_invalid',)))
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.ensure_webhooks')
        self.assertEqual(check.failures, 1)

    def test_a_subscription_another_run_deleted_first_is_gone_already(self):
        url = tasks.webhook_url(self.account)
        ours = uuid4()
        self.expect_token()
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [{'uuid': str(ours), 'type': 'ORDER_STATUS', 'url': url}])
        gone = [{'code': 'v2_entity_not_found', 'message': 'Entity is not found'}]
        self.cdek.expect(SPEC, WEBHOOK, 'DELETE', {'requests': [{'type': 'DELETE', 'state': 'INVALID', 'date_time': moment(22), 'errors': gone}]},
                         path_params={'uuid': ours}, status=400)
        self.cdek.expect(SPEC, WEBHOOKS, 'POST', {'entity': {'uuid': str(uuid4())}, 'requests': []},
                         body={'type': 'ORDER_STATUS', 'url': url})
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(tasks.ensure_webhooks.run(), 1)
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.ensure_webhooks')
        self.assertEqual(check.failures, 0)

    def test_a_refused_account_holds_up_no_other(self):
        CdekAccount.objects.filter(pk=self.account.pk).update(client_id='other-id', client_secret='other-secret')
        working = self.other_account()
        CdekAccount.objects.filter(pk=working.pk).update(client_id='client-id', client_secret='client-secret')
        working.refresh_from_db()
        self.expect_token(keys=OTHER_KEYS, status=401)
        self.expect_token()
        self.cdek.expect(SPEC, WEBHOOKS, 'GET', [])
        self.cdek.expect(SPEC, WEBHOOKS, 'POST', {'entity': {'uuid': str(uuid4())}, 'requests': []},
                         body={'type': 'ORDER_STATUS', 'url': tasks.webhook_url(working)})
        with self.assertLogs('cdek', 'WARNING'), self.assertRaises(client.CdekError):
            tasks.ensure_webhooks.run()
        check = HealthCheck.objects.get(integration=None, operation='integrations.cdek.tasks.ensure_webhooks')
        self.assertEqual((check.failures, check.error.splitlines()[0]), (1, 'HTTP 401: invalid_client'))


@override_settings(ROOT_URLCONF='tests.test_order_admin')  # the admin's URLs
class AdminTests(CdekTestCase):
    def setUp(self):
        super().setUp()
        self.admin = admin_site._registry[Order]
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)

    def fields(self, order):
        request = RequestFactory().get('/')
        request.user = self.staff
        request.session = SessionStore()
        return [field for name, options in self.admin.get_fieldsets(request, order)
                for row in options['fields'] for field in ([row] if isinstance(row, str) else row)]

    def test_shows_the_cdek_status_of_orders_shipped_by_cdek(self):
        order = self.order()
        self.assertIn('cdek_status', self.fields(order))
        self.assertNotIn('cdek_status', self.fields(self.order(delivery=Order.DELIVERY_COURIER)))
        self.assertEqual(self.admin.cdek_status(order), 'не отслеживается')

        shipment = self.shipment(order)
        self.assertTrue(self.admin.cdek_status(order).startswith('зарегистрирован <a '))
        tracking.sync(shipment.pk, reply(cdek_order(FIRST, NUMBER, status('RECEIVED_AT_SHIPMENT_WAREHOUSE', 20))))
        shipment.refresh_from_db()
        moment_shown = date_format(timezone.localtime(shipment.status_at), 'SHORT_DATETIME_FORMAT')
        self.assertTrue(self.admin.cdek_status(order).startswith(f'Принят на склад отправителя, {moment_shown} <a '))
        for form in ('waybill', 'label'):
            self.assertIn(reverse('admin:shop_order_cdek_print', args=[order.pk, form]), self.admin.cdek_status(order))

        Shipment.objects.filter(pk=shipment.pk).update(state=Shipment.STATE_FAILED, errors='Нет <пункта>')
        self.assertEqual(self.admin.cdek_status(order), '<span class="sw-c" style="--c: red">ошибка</span>'
                                                        '<br/><span style="color: var(--error-fg)">Нет &lt;пункта&gt;</span>')

    def test_only_a_sellers_page_has_its_cdek_account(self):
        contractors = admin_site._registry[Contractor]
        request = RequestFactory().get('/')
        request.user = self.staff
        buyer = Contractor.objects.create(code='buyer', name='ООО Покупатель', is_seller=False)
        self.assertEqual([inline.model for inline in contractors.get_inline_instances(request, self.seller)], [CdekAccount])
        self.assertEqual(contractors.get_inline_instances(request, buyer), [])
        self.assertEqual(contractors.get_inline_instances(request, None), [])


class ScheduleMigrationTests(TestCase):
    def test_schedules_the_poll_and_the_subscriptions_once_and_takes_them_back(self):
        migration = importlib.import_module('shop.migrations.0309_cdek_shipments')
        names = set(migration.SCHEDULE)
        PeriodicTask.objects.filter(task__in=names).delete()
        migration.schedule(apps, None)
        migration.schedule(apps, None)
        scheduled = {task.task: (task.interval.every, task.interval.period) for task in PeriodicTask.objects.filter(task__in=names)}
        self.assertEqual(scheduled, {'integrations.cdek.tasks.sync_open_shipments': (30, 'minutes'),
                                     'integrations.cdek.tasks.ensure_webhooks': (6, 'hours')})
        migration.unschedule(apps, None)
        self.assertFalse(PeriodicTask.objects.filter(task__in=names).exists())
