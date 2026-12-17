"""
Yandex.Market (ym): orders polled and pushed by notifications, their statuses and boxes. urlopen is mocked with
the operations of the bundled API schemas in tests/data/marketplaces, so nothing reaches the marketplace. See
settings.py on how to run.
"""
import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.sites.models import Site
from django.db import connections
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError
from openapi_schema_validator import OAS30ReadValidator, OAS30WriteValidator

from integrations.ym import tasks
from integrations.ym.tasks import MarketUnavailable, TaskFailure, get_integration_orders, get_orders, notify_order_status, sync_integration_order
from sewingworld.models import SiteProfile
from shop import health
from shop.models import Basket, Box, Contractor, HealthCheck, Integration, Order, ProductIntegration, ShopUser

from .fixtures import add_product, add_products
from .marketplace_api import OpenAPIMock, load_spec, validate_json


MARKET_SPEC = load_spec('marketplaces/yandex_market.json')
NOTIFICATION_SPEC = load_spec('marketplaces/yandex_market_notifications.json')
NOTIFICATION_OPERATION = NOTIFICATION_SPEC['paths']['/notification']['post']
NOTIFICATION_TIME = '2026-11-25T12:00:00Z'
CAMPAIGN = '/v2/campaigns/{campaignId}'
ORDERS = '/v1/businesses/{businessId}/orders'
BOXES = '/v2/campaigns/{campaignId}/orders/{orderId}/boxes'
STATUS = '/v2/campaigns/{campaignId}/orders/{orderId}/status'
STOCKS = '/v2/campaigns/{campaignId}/offers/stocks'
FILTERS = {'campaignIds': [123], 'programTypes': ['FBS'], 'fake': False}
AWAITING_PACKING = {'statuses': ['PROCESSING'], 'substatuses': ['STARTED']}
READY_TO_SHIP = {'status': 'PROCESSING', 'substatus': 'READY_TO_SHIP'}


def item(sku, market_id, count=1, **fields):
    return {'offerId': sku, 'id': market_id, 'offerName': sku, 'count': count, **fields}


def market_order(order_id=789, *, status='PROCESSING', substatus='STARTED', items=(), **fields):
    return {
        'orderId': order_id, 'campaignId': 123, 'programType': 'FBS',
        'status': status, 'substatus': substatus, 'creationDate': '2026-11-25T12:00:00+03:00',
        'paymentType': 'PREPAID', 'paymentMethod': 'YANDEX', 'fake': False, 'items': list(items),
        'delivery': {
            'type': 'DELIVERY', 'serviceName': 'Яндекс Маркет', 'deliveryServiceId': 1,
            'deliveryPartnerType': 'YANDEX_MARKET', 'dates': {'fromDate': '2026-11-30'},
        },
        **fields,
    }


def ready_response():
    # The status operation writes dates as DD-MM-YYYY, unlike the order list
    return {'order': {
        **READY_TO_SHIP,
        'id': 789, 'creationDate': '25-11-2026 12:00:00', 'currency': 'RUR',
        'itemsTotal': 1700, 'deliveryTotal': 0, 'buyerItemsTotalBeforeDiscount': 2000,
        'paymentType': 'PREPAID', 'paymentMethod': 'YANDEX', 'fake': False, 'taxSystem': 'USN', 'buyer': {'type': 'PERSON'},
        'items': [item('machine', 10, 2, price=850, buyerPrice=850, buyerPriceBeforeDiscount=1000)],
        'delivery': {
            'type': 'DELIVERY', 'serviceName': 'Яндекс Маркет', 'deliveryServiceId': 1,
            'deliveryPartnerType': 'YANDEX_MARKET', 'dates': {'fromDate': '30-11-2026'},
        },
    }}


class YandexMarketOrderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        site = Site.objects.create(domain='market.yandex.ru', name='Яндекс Маркет')
        SiteProfile.objects.create(site=site)
        seller = Contractor.objects.create(code='ym-seller', name='Продавец')
        cls.user = ShopUser.objects.create(phone='0000')  # the marketplace's service user, whom its orders are placed for
        cls.integration = Integration.objects.create(
            name='Яндекс Маркет', utm_source='beru', source_site=site, target_site=Site.objects.get_current(),
            uses_api=True, uses_boxes=True, enabled=True, seller=seller, settings={'ym_campaign': '123', 'api_key': 'test-api-key'},
            user=cls.user,
        )
        ShopUser.objects.create(phone='000')  # the system user, under whom the marketplace's changes are recorded
        cls.product = add_product(1, article='machine')

    def setUp(self):
        self.market = OpenAPIMock(self, {'Api-Key': 'test-api-key'})
        self.enterContext(patch('integrations.ym.tasks.urlopen', side_effect=self.market))

    def expect(self, path, method, response, **kwargs):
        params = {'campaignId': 123, 'businessId': 456, 'orderId': 789}
        self.market.expect(MARKET_SPEC, path, method, response, path_params=params, **kwargs)

    def expect_campaign(self, **fields):
        self.expect(CAMPAIGN, 'GET', {
            'campaign': {'id': 123, 'business': {'id': 456, 'name': 'Швейный Мир'}, 'placementType': 'FBS', **fields},
        })

    def expect_orders(self, orders, filters, *, token=None, next_token=None):
        response = {'orders': orders}
        if next_token:
            response['paging'] = {'nextPageToken': next_token}
        query = {'limit': ['50']}
        if token:
            query['pageToken'] = [token]
        self.expect(ORDERS, 'POST', response, body={**FILTERS, **filters}, query=query)

    def poll(self):
        return get_integration_orders.run(self.integration.utm_source, target_site_id=self.integration.target_site_id)

    def local_order(self, market_id=789, status=Order.STATUS_NEW, **fields):
        return Order.objects.create(
            site=self.integration.source_site, integration=self.integration, user=self.user,
            integration_number=str(market_id), status=status, **fields,
        )

    def send_ready(self, order):
        return notify_order_status.run(order.pk, READY_TO_SHIP['status'], READY_TO_SHIP['substatus'])

    def pack_order(self):
        order = self.local_order(status=Order.STATUS_COLLECTED)
        for _ in range(2):
            box = Box.objects.create(order=order)
            order.items.create(product=self.product, product_price=1000, quantity=1, box=box)
        return order

    def test_dispatches_only_enabled_marketplace_api_integrations(self):
        for source, fields in (
            ('disabled', {'enabled': False, 'uses_api': True, 'settings': self.integration.settings}),
            ('feed', {'enabled': True, 'uses_api': False, 'settings': self.integration.settings}),
            ('ozon', {'enabled': True, 'uses_api': True, 'settings': {'client_id': 123}}),
        ):
            Integration.objects.create(
                name=source, utm_source=source, source_site=self.integration.source_site, target_site=self.integration.target_site,
                **fields,
            )
        with patch.object(get_integration_orders, 's') as signature:
            self.assertEqual(get_orders.run(), 1)
        signature.assert_called_once_with('beru', target_site_id=self.integration.target_site_id)
        signature.return_value.apply_async.assert_called_once()

    def test_notification_import_uses_the_same_order_as_polling(self):
        self.integration.settings['notifications'] = True
        self.integration.save(update_fields=['settings'])
        remote = market_order(items=[item('machine', 10)])
        for imported in (True, False):
            self.expect_campaign()
            self.expect_orders([remote], {'orderIds': [789]})
            self.assertEqual(sync_integration_order.run(self.integration.pk, 123, 789), imported)
        self.expect_campaign()
        self.expect_orders([remote], {'orderIds': [789]})
        self.expect_orders([remote], AWAITING_PACKING)
        self.assertEqual(self.poll(), 0)

        order = Order.objects.get(integration=self.integration, integration_number='789')
        self.assertEqual((order.status, order.items.get().product), (Order.STATUS_NEW, self.product))
        self.assertEqual(Basket.objects.filter(secondary=True).count(), 1)
        self.assertEqual(order.delivery_tracking_number, '')  # left for a tracking code

    def test_notification_sync_uses_current_market_status_and_detects_campaign_change(self):
        self.integration.settings['notifications'] = True
        self.integration.save(update_fields=['settings'])
        order = self.local_order()
        self.assertFalse(sync_integration_order.run(self.integration.pk, 124, 789))

        self.expect_campaign()
        self.expect_orders([market_order(790), market_order(status='CANCELLED', substatus='USER_CHANGED_MIND')], {'orderIds': [789]})
        self.assertTrue(sync_integration_order.run(self.integration.pk, 123, 789))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_CANCELED)
        self.assertFalse(Order.objects.filter(integration_number='790').exists())

    def test_notification_retries_when_polling_holds_the_import_lock(self):
        self.integration.settings['notifications'] = True
        self.integration.save(update_fields=['settings'])
        with patch('integrations.ym.tasks.Lock') as lock, patch.object(sync_integration_order, 'retry', side_effect=lambda *, exc, **kw: exc) as retry:
            lock.return_value.locked = False
            with self.assertRaises(MarketUnavailable):
                sync_integration_order.run(self.integration.pk, 123, 789)
        lock.assert_called_once_with('ym.get_integration_orders', self.integration.pk)
        retry.assert_called_once()

    def test_a_second_status_notification_retries_rather_than_waits_for_the_first(self):
        order = self.pack_order()
        first = connections.create_connection('default')  # the worker sending the first notification
        try:
            with first.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock(hashtext(%s), %s)', ['ym.notify_order_status', order.pk])
            # a wait would run into lock_timeout and fail with an OperationalError
            with patch.object(notify_order_status, 'retry', side_effect=lambda *, exc, **kw: exc) as retry:
                with self.assertRaises(MarketUnavailable):
                    self.send_ready(order)  # and asks Market nothing
        finally:
            first.close()
        retry.assert_called_once()

    def test_paginates_and_imports_valid_lines_with_discounts_and_an_alert(self):
        prices = {
            'payment': {'value': 1510, 'currencyId': 'RUR'},
            'cashback': {'value': 17, 'currencyId': 'RUR'},
            'subsidy': {'value': 172, 'currencyId': 'RUR'},
        }
        incomplete = market_order(items=[item('machine', 10, 2, prices=prices), item('missing', 11)], notes='Комментарий')
        incomplete['delivery'].update(
            shipment={'id': 110, 'shipmentDate': '2026-11-26'},
            courier={'region': {'id': 2, 'name': 'Москва', 'type': 'CITY', 'parent': {'id': 1, 'name': 'Россия', 'type': 'COUNTRY'}}},
        )
        incomplete['delivery']['dates'].update(fromTime='12:00:00', toTime='18:00:00')
        second = market_order(790, items=[item('machine', 12)])
        self.expect_campaign()
        self.expect_orders([incomplete], AWAITING_PACKING, next_token='page/+2')
        self.expect_orders([
            second,
            market_order(791, substatus='READY_TO_SHIP'),
            market_order(792, fake=True),
            market_order(793, programType='EXPRESS'),
        ], AWAITING_PACKING, token='page/+2')
        with self.assertLogs('ym', 'WARNING'):
            self.assertEqual(self.poll(), 2)

        order = Order.objects.get(integration=self.integration, integration_number='789')
        self.assertEqual((order.status, order.paid, order.user, order.site),
                         (Order.STATUS_NEW, True, self.user, self.integration.source_site))
        self.assertEqual((order.city, order.address, order.comment), ('Москва', 'Москва, Россия', 'Комментарий'))
        self.assertEqual((order.delivery_dispatch_date, order.delivery_handing_date), (date(2026, 11, 26), date(2026, 11, 30)))
        self.assertEqual((order.delivery_time_from, order.delivery_time_till), (time(12), time(18)))
        self.assertIn('missing', order.alert)
        line = order.items.get()
        self.assertEqual((line.product, line.quantity, line.val_discount), (self.product, 2, Decimal('150.50')))
        self.assertEqual(Order.objects.get(integration=self.integration, integration_number='790').items.get().val_discount, 0)

        # Market's shipment date doesn't override the dispatch date set by a manager
        order.delivery_dispatch_date = date(2026, 11, 28)
        order.save(update_fields=['delivery_dispatch_date'])
        self.expect_campaign()
        self.expect_orders([incomplete, second], {'orderIds': [789, 790]})
        self.expect_orders([incomplete, second], AWAITING_PACKING)
        self.assertEqual(self.poll(), 0)
        order.refresh_from_db()
        self.assertEqual(order.delivery_dispatch_date, date(2026, 11, 28))
        self.assertEqual(Basket.objects.filter(secondary=True).count(), 2)

    def test_updates_legacy_orders_and_preserves_local_packing(self):
        order = self.local_order(status=Order.STATUS_COLLECTING, comment='Из старого API')
        # Market delivers the orders: shipped and in delivery, they aren't sent by us
        for status, substatus, expected, changed in (
            ('PROCESSING', 'READY_TO_SHIP', Order.STATUS_COLLECTING, 1),
            ('PROCESSING', 'SHIPPED', Order.STATUS_COLLECTING, 0),
            ('DELIVERY', 'DELIVERY_SERVICE_RECEIVED', Order.STATUS_COLLECTING, 0),
            ('PICKUP', 'PICKUP_SERVICE_RECEIVED', Order.STATUS_DELIVERED, 1),
            ('DELIVERED', 'USER_RECEIVED', Order.STATUS_DONE, 1),
        ):
            with self.subTest(status=status):
                self.expect_campaign()
                self.expect_orders([market_order(status=status, substatus=substatus)], {'orderIds': [789]})
                self.expect_orders([], AWAITING_PACKING)
                with patch.object(notify_order_status, 'delay') as outbound, self.captureOnCommitCallbacks(execute=True):
                    self.assertEqual(self.poll(), changed)
                outbound.assert_not_called()
                order.refresh_from_db()
                self.assertEqual((order.status, order.comment), (expected, 'Из старого API'))
        self.assertFalse(Basket.objects.exists())

    def test_cancels_new_orders_and_flags_cancellation_during_fulfillment(self):
        new = self.local_order()
        # a manager's page holds the order: it is left to the next sync while the page's lease lasts
        manager = ShopUser.objects.create(phone='+79990000003', is_staff=True)
        token = uuid.uuid4()
        collecting = self.local_order(790, status=Order.STATUS_COLLECTING, owner=manager, lock_token=token,
                                      locked_until=timezone.now() + timedelta(minutes=5))
        failed = self.local_order(791)
        cancelled = [
            market_order(789, status='CANCELLED', substatus='USER_CHANGED_MIND'),
            market_order(790, status='CANCELLED', substatus='USER_CHANGED_MIND'),
            market_order(791, status='CANCELLED', substatus='SHOP_FAILED'),
        ]
        self.expect_campaign()
        self.expect_orders(cancelled, {'orderIds': [789, 790, 791]})
        self.expect_orders([], AWAITING_PACKING)
        self.assertEqual(self.poll(), 2)
        new.refresh_from_db()
        collecting.refresh_from_db()
        failed.refresh_from_db()
        self.assertEqual(new.status, Order.STATUS_CANCELED)
        self.assertEqual(failed.status, Order.STATUS_PROBLEM)
        self.assertEqual(collecting.alert, '')

        # once its lease has ended, the page loses the lock to Market's change, and is told
        Order.objects.filter(pk=collecting.pk).update(locked_until=timezone.now() - timedelta(seconds=1))
        for count in (1, 0):
            self.expect_campaign()
            self.expect_orders(cancelled[1:], {'orderIds': [790, 791]})
            self.expect_orders([], AWAITING_PACKING)
            with patch('shop.order_lock.notify_order') as notify:
                self.assertEqual(self.poll(), count)
            if count:
                notify.assert_called_once()
                self.assertEqual(notify.call_args.kwargs['token'], str(token))
                self.assertIn('Заказ изменён Яндекс Маркетом', notify.call_args.kwargs['message'])
        collecting.refresh_from_db()
        self.assertEqual((collecting.owner, collecting.lock_token, collecting.locked_until), (None, None, None))
        entry = LogEntry.objects.get(object_id=str(collecting.pk))
        self.assertEqual(entry.user.phone, '000')
        failed.refresh_from_db()
        self.assertEqual(collecting.status, Order.STATUS_COLLECTING)
        self.assertEqual(collecting.alert, new.delivery_info)
        self.assertEqual(collecting.delivery_info, new.delivery_info)
        self.assertEqual(failed.delivery_info.count('\n'), 0)

        # an alert the manager cleared isn't raised again
        collecting.alert = ''
        collecting.save(update_fields=['alert'])
        self.expect_campaign()
        self.expect_orders(cancelled[1:], {'orderIds': [790, 791]})
        self.expect_orders([], AWAITING_PACKING)
        self.assertEqual(self.poll(), 0)
        collecting.refresh_from_db()
        self.assertEqual(collecting.alert, '')

    def test_batches_tracked_orders_and_ignores_nonnumeric_numbers(self):
        Order.objects.bulk_create(
            Order(site=self.integration.source_site, integration=self.integration, user=self.user, integration_number=str(number))
            for number in range(1, 52)
        )
        self.local_order('local-only')
        self.local_order(52, status=Order.STATUS_DONE)
        self.expect_campaign()
        self.expect_orders([], {'orderIds': list(range(1, 51))})
        self.expect_orders([], {'orderIds': [51]})
        self.expect_orders([], AWAITING_PACKING)
        with self.assertLogs('ym', 'WARNING') as logs:
            self.assertEqual(self.poll(), 0)
        self.assertIn("Order number 'local-only' of integration", logs.output[0])

    def test_rejects_a_malformed_order_page(self):
        self.expect_campaign()
        self.expect(ORDERS, 'POST', b'<html>unexpected response</html>',
                    body={**FILTERS, **AWAITING_PACKING}, query={'limit': ['50']})
        with self.assertRaisesRegex(MarketUnavailable, 'invalid JSON'):
            self.poll()
        self.assertFalse(Order.objects.exists())

    def test_uploads_boxes_and_reuses_them_after_a_transient_status_failure(self):
        order = self.pack_order()
        remote = market_order(items=[item('machine', 10, 2)])
        boxes = [{'items': [{'id': 10, 'fullCount': 1}]}] * 2
        self.expect_campaign()
        self.expect_orders([remote], {'orderIds': [789]})
        self.expect(BOXES, 'PUT', {'status': 'OK'}, body={'boxes': boxes, 'allowRemove': False})
        self.expect(STATUS, 'PUT', {'status': 'ERROR', 'errors': [{'code': 'SERVICE_ERROR'}]},
                    status=500, body={'order': READY_TO_SHIP})
        with self.assertLogs('ym', 'ERROR'), self.assertRaisesRegex(MarketUnavailable, 'HTTP 500'):
            self.send_ready(order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_COLLECTED)

        remote['delivery']['boxesLayout'] = [
            {**box, 'boxId': index, 'barcode': f'MARKET-{index}'} for index, box in enumerate(boxes, start=1)
        ]
        self.expect_campaign()
        self.expect_orders([remote], {'orderIds': [789]})
        self.expect(STATUS, 'PUT', ready_response(), body={'order': READY_TO_SHIP})
        self.assertEqual(self.send_ready(order), '789: PROCESSING READY_TO_SHIP')

        self.expect_campaign()
        self.expect_orders([market_order(substatus='READY_TO_SHIP')], {'orderIds': [789]})
        self.assertIsNone(self.send_ready(order))

    def test_incomplete_packing_is_visible_in_admin_and_sends_no_updates(self):
        order = self.pack_order()
        self.expect_campaign()
        self.expect_orders([market_order(items=[item('machine', 10, 2), item('missing', 11)])], {'orderIds': [789]})
        with self.assertRaisesRegex(TaskFailure, 'Комплектация коробок'):
            self.send_ready(order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_PROBLEM)
        self.assertIn('Комплектация коробок', order.delivery_info)

    def test_a_packing_failure_takes_the_lock_of_the_page_that_collected_the_order(self):
        order = self.pack_order()
        manager = ShopUser.objects.create(phone='+79990000003', is_staff=True)
        Order.objects.filter(pk=order.pk).update(owner=manager, lock_token=uuid.uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        self.expect_campaign()
        self.expect_orders([market_order(items=[item('machine', 10, 2), item('missing', 11)])], {'orderIds': [789]})
        with patch('shop.order_lock.notify_order') as notify, self.assertRaises(tasks.PackingFailure):
            self.send_ready(order)
        order.refresh_from_db()
        self.assertEqual((order.status, order.owner, order.lock_token), (Order.STATUS_PROBLEM, None, None))
        self.assertIn('Комплектация коробок', notify.call_args.kwargs['message'])
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertIn('блокировка', entry.change_message)

    def test_market_rejection_is_reported_without_including_the_response_body(self):
        order = self.pack_order()
        self.expect_campaign()
        self.expect_orders([market_order(items=[item('machine', 10, 2)])], {'orderIds': [789]})
        self.expect(
            BOXES, 'PUT', {'status': 'ERROR', 'errors': [{'code': 'BAD_REQUEST', 'message': 'raw details'}]},
            body={'boxes': [{'items': [{'id': 10, 'fullCount': 1}]}] * 2, 'allowRemove': False}, status=400,
        )
        with self.assertLogs('ym', 'ERROR'), self.assertRaisesRegex(TaskFailure, 'HTTP 400'):
            self.send_ready(order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_PROBLEM)
        self.assertIn('HTTP 400', order.delivery_info)
        self.assertNotIn('raw details', order.delivery_info)
        # the managers read the whole reply in the integration's health
        check = self.health('notify_order_status')
        self.assertEqual(check.failures, 1)
        self.assertIn('raw details', check.error)

    def test_ignores_queued_shipped_calls(self):
        self.assertIsNone(notify_order_status.run(42, 'PROCESSING', 'SHIPPED'))

    def health(self, task):
        return HealthCheck.objects.get(integration=self.integration, operation=f'integrations.ym.tasks.{task}')

    def test_tasks_exchanging_with_market_have_their_health_labelled(self):
        for task in (get_integration_orders, sync_integration_order, notify_order_status, tasks.notify_product_stocks):
            self.assertIn(task.name, health.OPERATIONS)
        # polling runs on schedule, so it goes stale when it stops
        self.assertIsNotNone(health.OPERATIONS[get_integration_orders.name].max_age)

    def test_polling_records_the_reply_as_the_integrations_failure_until_a_success(self):
        self.expect(CAMPAIGN, 'GET', {'status': 'ERROR', 'errors': [{'code': 'UNAUTHORIZED', 'message': 'Api-Key is revoked'}]}, status=401)
        with self.assertLogs('ym', 'ERROR'), self.assertRaisesRegex(TaskFailure, 'HTTP 401'):
            self.poll()
        check = self.health('get_integration_orders')
        self.assertEqual(check.failures, 1)
        self.assertIn('HTTP 401', check.error)
        self.assertIn('Api-Key is revoked', check.error)

        self.expect_campaign()
        self.expect_orders([], AWAITING_PACKING)
        self.assertEqual(self.poll(), 0)
        check.refresh_from_db()
        self.assertEqual((check.failures, check.error), (0, ''))
        self.assertIsNotNone(check.last_success_at)

    def test_polling_raises_a_campaign_whose_api_market_disabled(self):
        # Market still lists the business's orders, so polling would pass and see none
        self.expect_campaign(apiAvailability='DISABLED_BY_INACTIVITY')
        with self.assertRaisesRegex(TaskFailure, 'отключил API кампании 123: магазин не размещал товары'):
            self.poll()
        check = self.health('get_integration_orders')
        self.assertEqual(check.failures, 1)
        self.assertIn('не размещал товары на витрине больше 90 дней', check.error)

        self.expect_campaign(apiAvailability='AVAILABLE')
        self.expect_orders([], AWAITING_PACKING)
        self.assertEqual(self.poll(), 0)
        check.refresh_from_db()
        self.assertEqual((check.failures, check.error), (0, ''))

    def test_order_of_a_disabled_campaign_is_a_problem_with_the_reason(self):
        order = self.pack_order()
        self.expect_campaign(apiAvailability='MANUALLY_DISABLED')
        with self.assertRaises(TaskFailure):
            self.send_ready(order)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_PROBLEM)
        self.assertIn('интеграция выключена вручную', order.delivery_info)
        self.assertEqual(self.health('notify_order_status').failures, 1)

    def test_notification_sync_records_its_health(self):
        self.integration.settings['notifications'] = True
        self.integration.save(update_fields=['settings'])
        self.expect_campaign()
        self.expect_orders([], {'orderIds': [789]})
        self.assertFalse(sync_integration_order.run(self.integration.pk, 123, 789))
        self.assertIsNotNone(self.health('sync_integration_order').last_success_at)

        self.expect(CAMPAIGN, 'GET', {'status': 'ERROR', 'errors': [{'code': 'INTERNAL_ERROR'}]}, status=500)
        with self.assertLogs('ym', 'ERROR'), self.assertRaises(MarketUnavailable):
            sync_integration_order.run(self.integration.pk, 123, 789)
        self.assertEqual(self.health('sync_integration_order').failures, 1)

    def test_wrong_packing_is_no_failure_of_the_exchange(self):
        order = self.pack_order()
        self.expect_campaign()
        self.expect_orders([market_order(items=[item('machine', 10, 2), item('missing', 11)])], {'orderIds': [789]})
        with self.assertRaises(tasks.PackingFailure):
            self.send_ready(order)
        check = self.health('notify_order_status')
        self.assertEqual(check.failures, 0)
        self.assertIsNotNone(check.last_success_at)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_PROBLEM)

    def test_label_data_of_an_order(self):
        """ The operation is not in the bundled schema: Market's reply is given here """
        order = self.local_order(status=Order.STATUS_COLLECTED)
        reply = {'status': 'OK', 'result': {'orderId': 789, 'parcelBoxLabels': [{'fulfilmentId': 'F1', 'place': '1/1'}]}}
        with patch('integrations.ym.tasks.urlopen', return_value=BytesIO(json.dumps(reply).encode())) as urlopen:
            self.assertEqual(tasks.get_labels_data(order.pk), reply['result'])
        request = urlopen.call_args.args[0]
        self.assertEqual((request.get_method(), request.full_url),
                         ('GET', 'https://api.partner.market.yandex.ru/v2/campaigns/123/orders/789/delivery/labels/data'))
        self.assertEqual(request.get_header('Api-key'), 'test-api-key')
        self.assertGreater(urlopen.call_args.kwargs['timeout'], 0)

        with patch('integrations.ym.tasks.urlopen', side_effect=TimeoutError('timed out')), self.assertRaises(OSError):
            tasks.get_labels_data(order.pk)  # the labels page shows it

    def send_stock(self):
        with patch('integrations.ym.tasks.datetime') as clock:
            clock.now.return_value = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
            return tasks.notify_product_stocks.run([self.product.pk], self.integration.utm_source, target_site_id=self.integration.target_site_id)

    def expect_stock_update(self, response, status=200):
        skus = [{'sku': 'machine', 'items': [{'count': 0, 'updatedAt': '2026-11-29T12:00:00+00:00'}]}]
        self.expect(STOCKS, 'PUT', response, body={'skus': skus}, status=status)

    def test_sends_stock_and_records_its_health(self):
        link = ProductIntegration.objects.create(product=self.product, integration=self.integration, notify_stock=True)
        self.expect_stock_update({'status': 'OK'})
        self.assertEqual(self.send_stock(), {'status': 'OK'})
        link.refresh_from_db()
        self.assertFalse(link.notify_stock)
        self.assertIsNotNone(self.health('notify_product_stocks').last_success_at)

    def test_rejected_stock_stays_pending_and_is_the_integrations_failure(self):
        link = ProductIntegration.objects.create(product=self.product, integration=self.integration, notify_stock=True)
        self.expect_stock_update({'status': 'ERROR', 'errors': [{'code': 'BAD_REQUEST', 'message': 'Unknown sku'}]}, status=400)
        with self.assertLogs('ym', 'ERROR'), self.assertRaisesRegex(TaskFailure, 'HTTP 400'):
            self.send_stock()
        link.refresh_from_db()
        self.assertTrue(link.notify_stock)
        check = self.health('notify_product_stocks')
        self.assertEqual(check.failures, 1)
        self.assertIn('Unknown sku', check.error)

    def test_marked_products_go_in_requests_the_schema_allows(self):
        products = add_products(2, 3)
        for product in (self.product, *products):
            ProductIntegration.objects.create(product=product, integration=self.integration, notify_stock=True)
        with patch.object(tasks, 'STOCK_REQUEST_LIMIT', 2), patch.object(tasks.notify_product_stocks, 's') as task:
            self.assertEqual(tasks.notify_marked_stocks.run(), 3)
        chunks = [call.args[0] for call in task.call_args_list]
        self.assertEqual([len(chunk) for chunk in chunks], [2, 1])
        self.assertEqual(sorted(pk for chunk in chunks for pk in chunk), [1, 2, 3])

    def test_sends_no_stock_for_products_gone(self):
        self.assertIsNone(tasks.notify_product_stocks.run([0], self.integration.utm_source, target_site_id=self.integration.target_site_id))
        self.assertFalse(HealthCheck.objects.filter(integration=self.integration).exists())


class YandexMarketNotificationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.integration = Integration.objects.create(
            name='Яндекс Маркет', utm_source='beru', source_site=Site.objects.create(domain='market.yandex.ru'),
            target_site=Site.objects.get_current(), uses_api=True, enabled=True,
            settings={'ym_campaign': '123', 'api_key': 'test-api-key', 'notifications': True},
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.publish = self.enterContext(patch('integrations.ym.views.sync_integration_order.apply_async'))

    # The default sender is in MARKET_NETWORKS of integrations/ym/views.py, the addresses the market notifies from
    def notify(self, payload, *, sender='5.45.207.42', **headers):
        url = reverse('ym-notification', args=[self.integration.pk])
        return self.client.post(url, payload, content_type='application/json', REMOTE_ADDR=sender, **headers)

    def assert_contract_response(self, response, status):
        self.assertEqual(response.status_code, status)
        validate_json(NOTIFICATION_SPEC, OAS30ReadValidator, NOTIFICATION_OPERATION['responses'][str(status)], response.json())

    def notify_valid(self, payload, status=200):
        validate_json(NOTIFICATION_SPEC, OAS30WriteValidator, NOTIFICATION_OPERATION['requestBody'], payload)
        response = self.notify(payload)
        self.assert_contract_response(response, status)
        return response

    def test_ping_returns_the_market_connection_check_response(self):
        now = datetime(2026, 11, 25, 12, tzinfo=UTC)
        # Market posts to the registered URL with /notification appended
        self.assertEqual(reverse('ym-notification', args=[self.integration.pk]),
                         f'/integrations/ym/{self.integration.pk}/notification')
        with patch('integrations.ym.views.timezone.now', return_value=now):
            response = self.notify_valid({'notificationType': 'PING', 'time': NOTIFICATION_TIME})
        self.assertEqual(response.json(), {'version': '1.0', 'name': 'Sewing World', 'time': NOTIFICATION_TIME})
        self.publish.assert_not_called()

    def test_queues_supported_order_events_with_only_routing_parameters(self):
        cases = {
            'ORDER_CREATED': {'items': [{'offerId': 'machine', 'count': 1}], 'createdAt': NOTIFICATION_TIME},
            'ORDER_STATUS_UPDATED': {'status': 'PROCESSING', 'substatus': 'STARTED', 'updatedAt': NOTIFICATION_TIME},
            'ORDER_CANCELLED': {'items': [], 'cancelledAt': NOTIFICATION_TIME},
            'ORDER_UPDATED': {'updateType': 'DELIVERY_DATE_UPDATED', 'updatedAt': NOTIFICATION_TIME},
        }
        for event, payload in cases.items():
            with self.subTest(event=event):
                self.notify_valid({'notificationType': event, 'campaignId': 123, 'orderId': 789, **payload})
                self.publish.assert_called_once_with((self.integration.pk, 123, 789), retry=False)
                self.publish.reset_mock()

    def test_acknowledges_events_for_other_campaigns_and_unhandled_types(self):
        self.notify_valid({
            'notificationType': 'ORDER_CREATED', 'campaignId': 124, 'orderId': 789,
            'items': [], 'createdAt': NOTIFICATION_TIME,
        })
        self.assert_contract_response(self.notify({'notificationType': 'FUTURE_EVENT'}), 200)
        self.publish.assert_not_called()

    def test_rejects_invalid_payloads_and_untrusted_requests(self):
        ping = {'notificationType': 'PING', 'time': NOTIFICATION_TIME}
        self.assert_forbidden('sender 127.0.0.1 outside the Market networks',
                              ping, sender='127.0.0.1', HTTP_X_FORWARDED_FOR='5.45.207.42')
        for payload in (b'{', [], {}, {'notificationType': 'ORDER_CREATED', 'campaignId': 123, 'orderId': True}):
            with self.subTest(payload=payload):
                self.assert_contract_response(self.notify(payload), 400)
        for settings in ({'ym_campaign': '123'}, {'ym_campaign': '123', 'notifications': 'false'}, {'notifications': True}):
            with self.subTest(settings=settings):
                self.integration.settings = settings
                self.integration.save(update_fields=['settings'])
                self.assert_forbidden('integration has no ym_campaign or notifications off', ping)
        self.integration.enabled = False
        self.integration.save(update_fields=['enabled'])
        self.assert_forbidden('no enabled API integration', ping)
        self.publish.assert_not_called()

    # The reply is the same for every rejection; the reason is only logged
    def assert_forbidden(self, reason, payload, **kwargs):
        with self.assertLogs('ym', 'WARNING') as logs:
            self.assertEqual(self.notify(payload, **kwargs).status_code, 403)
        self.assertEqual(logs.output, [
            f'WARNING:ym:Rejected Yandex.Market notification for integration {self.integration.pk}: {reason}',
        ])

    def test_returns_market_error_when_broker_is_unavailable(self):
        self.publish.side_effect = OperationalError
        with self.assertLogs('ym', 'ERROR'):
            response = self.notify_valid({
                'notificationType': 'ORDER_CANCELLED', 'campaignId': 123, 'orderId': 789,
                'items': [], 'cancelledAt': NOTIFICATION_TIME,
            }, status=500)
        self.assertEqual(response.json()['error']['type'], 'UNKNOWN')
