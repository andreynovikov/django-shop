"""
Wildberries: new orders and those of other warehouses, their statuses, and stock updates. urlopen is mocked with the
operations of the bundled API schemas in tests/data/marketplaces, so nothing reaches the marketplace. See settings.py
on how to run.
"""
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.admin.models import LogEntry
from django.contrib.sites.models import Site
from django.test import TestCase

from sewingworld.models import SiteProfile
from shop.models import Basket, Contractor, Integration, HealthCheck, Order, Product, ProductIntegration, ShopUser, \
    StaffNotification
from integrations.wb import tasks

from .fixtures import add_marketplace_sites, add_product, mock_constance
from .marketplace_api import OpenAPIMock, load_spec


ITEMS = load_spec('marketplaces/wb_items.json')
ORDERS = load_spec('marketplaces/wb_orders.json')
WAREHOUSES = '/api/v3/warehouses'
NEW_ORDERS = '/api/v3/orders/new'
ORDER_LIST = '/api/v3/orders'
STATUSES = '/api/v3/orders/status'
CARDS = '/content/v2/get/cards/list'
STOCKS = '/api/v3/stocks/{warehouseId}'
NOW = datetime(2026, 11, 25, 12, tzinfo=UTC)


def server_error(body):
    return HTTPError('https://marketplace-api.wildberries.ru', 503, 'Service Unavailable', {}, BytesIO(body.encode()))


def order_data(order_id, warehouse_id, *skus):
    return {
        'id': order_id, 'warehouseId': warehouse_id, 'skus': list(skus),
        'deliveryType': 'fbs', 'createdAt': '2026-11-25T11:55:00Z', 'comment': 'Комментарий',
    }


class WildberriesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        add_marketplace_sites()
        site = Site.objects.get(domain='wildberries.ru')
        SiteProfile.objects.create(site=site, manager_phones='+79990000001')
        seller = Contractor.objects.create(code='wb-seller', name='Продавец')
        cls.user = ShopUser.objects.create(phone='0003')  # the marketplace's service user, whom its orders are placed for
        cls.integration = Integration.objects.create(
            name='Wildberries', utm_source='wb', source_site=site, target_site=Site.objects.get_current(),
            uses_api=True, enabled=True, seller=seller, settings={'warehouse_id': 101, 'api_key': 'test-wb-key'},
            manager_phones='+79990000002, +79990000001', user=cls.user,
        )
        ShopUser.objects.create(phone='000')  # the system user, under whom the marketplace's changes are recorded
        cls.product = add_product(1, article='machine', gtin='4603743187500', gtins=['4603743187517'])
        cls.product_link = ProductIntegration.objects.create(product=cls.product, integration=cls.integration, notify_stock=True)

    def setUp(self):
        mock_constance(self)
        self.market = OpenAPIMock(self, {'Authorization': 'test-wb-key'})
        self.enterContext(patch('integrations.wb.tasks.urlopen', side_effect=self.market))

    def run_task(self, task, *args, **kwargs):
        return task.run(*args, self.integration.utm_source, target_site_id=self.integration.target_site_id, **kwargs)

    def expect_warehouses(self, *, detached=True):
        warehouses = [{'id': 101, 'name': 'Основной склад'}]
        if detached:
            warehouses.append({'id': 102, 'name': 'Другой склад'})
        self.market.expect(ITEMS, WAREHOUSES, 'GET', warehouses)

    def local_order(self, market_id, status=Order.STATUS_NEW):
        return Order.objects.create(
            user=self.user, site=self.integration.source_site, integration=self.integration,
            integration_number=str(market_id), status=status,
        )

    def test_imports_new_orders_by_gtin_or_alternate_sku_and_flags_missing_products(self):
        main = order_data(555, 101, self.product.gtin)
        detached = order_data(556, 102, self.product.gtins[0], '4603743187524')
        # The same GTIN can exist outside this marketplace's catalog.
        add_product(2, gtin=self.product.gtin)
        self.expect_warehouses()
        self.market.expect(ORDERS, NEW_ORDERS, 'GET', {'orders': [main, detached]})
        with self.assertLogs('wb', 'WARNING'):
            self.assertEqual(self.run_task(tasks.get_integration_new_orders), 2)

        first = Order.objects.get(integration=self.integration, integration_number='555')
        self.assertEqual((first.user, first.site, first.status),
                         (self.user, self.integration.source_site, Order.STATUS_NEW))
        self.assertEqual(first.delivery_tracking_number, '')  # left for a tracking code
        self.assertEqual(first.items.get().product, self.product)
        second = Order.objects.get(integration=self.integration, integration_number='556')
        self.assertEqual((second.status, second.manager_comment, second.comment),
                         (Order.STATUS_DELIVERED_STORE, 'Другой склад', 'Комментарий'))
        self.assertEqual(second.items.get().product, self.product)
        self.assertEqual(second.alert, 'Wildberries: не удалось добавить товары: 4603743187524')

        self.expect_warehouses()
        self.market.expect(ORDERS, NEW_ORDERS, 'GET', {'orders': [main, detached]})
        self.assertEqual(self.run_task(tasks.get_integration_new_orders), 0)
        self.assertEqual(Basket.objects.filter(secondary=True).count(), 2)

    def test_imports_only_other_warehouses_from_recent_order_list(self):
        self.expect_warehouses()
        result = {'next': 0, 'orders': [order_data(555, 101, self.product.gtin), order_data(556, 102, self.product.gtin)]}
        query = {'limit': ['1000'], 'next': ['0'], 'dateFrom': [str(int(NOW.timestamp()) - 30 * 60)]}
        self.market.expect(ORDERS, ORDER_LIST, 'GET', result, query=query)
        with patch('integrations.wb.tasks.datetime') as clock:
            clock.now.return_value = NOW
            self.assertEqual(self.run_task(tasks.get_integration_detached_orders), 1)

        order = Order.objects.get(integration=self.integration)
        self.assertEqual((order.integration_number, order.status, order.manager_comment),
                         ('556', Order.STATUS_DELIVERED_STORE, 'Другой склад'))
        self.assertEqual(order.items.get().product, self.product)

    def test_records_an_expired_token_as_the_integrations_failure_until_a_success(self):
        reply = {'title': 'unauthorized', 'detail': 'token expired', 'status': 401, 'origin': 's2s-api-auth-marketplace'}
        self.market.expect(ITEMS, WAREHOUSES, 'GET', reply, status=401)
        with self.assertLogs('wb', 'ERROR'), self.assertRaisesRegex(tasks.TaskFailure, 'token expired'):
            self.run_task(tasks.get_integration_new_orders)
        check = HealthCheck.objects.get(integration=self.integration, operation='integrations.wb.tasks.get_integration_new_orders')
        self.assertEqual(check.failures, 1)
        self.assertEqual(check.error.splitlines()[0], 'HTTP 401: token expired')
        self.assertIn('"origin": "s2s-api-auth-marketplace"', check.error)

        self.expect_warehouses()
        self.market.expect(ORDERS, NEW_ORDERS, 'GET', {'orders': []})
        self.assertEqual(self.run_task(tasks.get_integration_new_orders), 0)
        check.refresh_from_db()
        self.assertEqual(check.failures, 0)

    def test_retries_an_error_reply_that_is_not_wildberries_json(self):
        self.market.expect(ITEMS, WAREHOUSES, 'GET', b'<html>Bad gateway</html>', status=429)
        with self.assertRaises(OSError) as raised:  # which the tasks retry
            self.run_task(tasks.get_integration_new_orders)
        self.assertEqual(raised.exception.status, 429)
        check = HealthCheck.objects.get(integration=self.integration, operation='integrations.wb.tasks.get_integration_new_orders')
        self.assertIn('<html>Bad gateway</html>', check.error)

    def test_retries_a_rate_limit_or_a_server_error_whatever_the_body(self):
        self.expect_warehouses()
        self.market.expect(ORDERS, NEW_ORDERS, 'GET', {'status': 429, 'detail': 'Rate limit reached'}, status=429)
        with self.assertLogs('wb', 'ERROR'), self.assertRaisesRegex(OSError, 'Rate limit reached') as raised:  # retried
            self.run_task(tasks.get_integration_new_orders)
        self.assertEqual(raised.exception.status, 429)
        self.assertFalse(Order.objects.exists())

        # a server error, which the schemas don't describe
        with patch('integrations.wb.tasks.urlopen', side_effect=server_error('{"detail": "Maintenance"}')), \
                self.assertLogs('wb', 'ERROR'), self.assertRaisesRegex(OSError, 'Maintenance') as raised:
            self.run_task(tasks.get_integration_new_orders)
        self.assertEqual(raised.exception.status, 503)
        check = HealthCheck.objects.get(integration=self.integration, operation='integrations.wb.tasks.get_integration_new_orders')
        self.assertEqual(check.error.splitlines()[0], 'HTTP 503: Maintenance')

    def expect_status(self, status, *order_ids):
        order_ids = order_ids or (555,)
        self.market.expect(ORDERS, STATUSES, 'POST', {
            'orders': [{'id': order_id, 'supplierStatus': 'complete', 'wbStatus': status} for order_id in order_ids],
        }, body={'orders': list(order_ids)})

    def test_applies_statuses_to_open_orders(self):
        self.local_order(554, status=Order.STATUS_CANCELED)  # closed: not polled
        cases = (
            (Order.STATUS_NEW, 'sold', Order.STATUS_DONE, '', 1),
            (Order.STATUS_NEW, 'canceled_by_client', Order.STATUS_CANCELED, '', 1),
            (Order.STATUS_COLLECTING, 'canceled_by_client', Order.STATUS_COLLECTING, tasks.WB_CANCELLATIONS['canceled_by_client'], 1),
            (Order.STATUS_COLLECTING, 'ready_for_pickup', Order.STATUS_DELIVERED_STORE, '', 1),
            (Order.STATUS_DELIVERED, 'ready_for_pickup', Order.STATUS_DELIVERED, '', 0),  # statuses only move forward
            (Order.STATUS_COLLECTING, 'waiting', Order.STATUS_COLLECTING, '', 0),
        )
        for number, (local, remote, status, alert, changed) in enumerate(cases, start=555):
            with self.subTest(local=local, remote=remote):
                order = self.local_order(number, status=local)
                self.expect_status(remote, number)
                self.assertEqual(self.run_task(tasks.get_integration_order_statuses), changed)
                order.refresh_from_db()
                self.assertEqual((order.status, order.alert), (status, alert))
                Order.objects.filter(pk=order.pk).update(status=Order.STATUS_DONE)  # out of the next cases' polls

    def test_flags_a_cancellation_during_fulfillment_once_and_records_it(self):
        order = self.local_order(555, status=Order.STATUS_COLLECTING)
        order.alert = 'Ошибка при добавлении товара в заказ'
        order.save(update_fields=['alert'])
        reason = tasks.WB_CANCELLATIONS['canceled_by_client']
        for changed in (1, 0):
            self.expect_status('canceled_by_client')
            self.assertEqual(self.run_task(tasks.get_integration_order_statuses), changed)
        order.refresh_from_db()
        self.assertEqual(order.alert.splitlines(), [reason, 'Ошибка при добавлении товара в заказ'])
        self.assertEqual(order.delivery_info, reason)
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertEqual(entry.user.phone, '000')
        self.assertIn('Wildberries', entry.change_message)

        # an alert the manager cleared isn't raised again
        order.alert = ''
        order.save(update_fields=['alert'])
        self.expect_status('canceled_by_client')
        self.assertEqual(self.run_task(tasks.get_integration_order_statuses), 0)
        order.refresh_from_db()
        self.assertEqual(order.alert, '')

    def test_polls_open_orders_in_batches_and_skips_numbers_that_are_no_ids(self):
        Order.objects.bulk_create(
            Order(user=self.user, site=self.integration.source_site, integration=self.integration, integration_number=str(number))
            for number in range(1, 1002)
        )
        self.local_order('', status=Order.STATUS_COLLECTING)  # as an edit in the admin can leave it
        self.local_order(1002, status=Order.STATUS_CANCELED)
        self.expect_status('waiting', *range(1, 1001))
        self.expect_status('waiting', 1001)
        with self.assertLogs('wb', 'WARNING') as logs:
            self.assertEqual(self.run_task(tasks.get_integration_order_statuses), 0)
        self.assertIn("Order number '' of integration", logs.output[0])

    def expect_card_lookup(self, response, *, status=200):
        query = {'settings': {'filter': {'textSearch': self.product.gtin, 'withPhoto': -1}}}
        self.market.expect(ITEMS, CARDS, 'POST', response, body=query, status=status)

    def expect_stock(self, *, amount):
        self.market.expect(ITEMS, STOCKS, 'PUT', None, status=204, path_params={'warehouseId': 101},
                           body={'stocks': [{'chrtId': 42, 'amount': amount}]})

    def test_resolves_size_id_uploads_stock_and_reuses_the_cached_id(self):
        self.expect_card_lookup({'cards': [{'sizes': [
            {'chrtID': 41, 'skus': ['4603743187524']},
            {'chrtID': 42, 'skus': [self.product.gtin]},
        ]}]})
        self.expect_stock(amount=20)
        with patch('integrations.wb.tasks.sleep'), patch.object(Product, 'get_stocks', return_value={self.product.pk: 25}) as count:
            self.assertTrue(self.run_task(tasks.notify_product_stocks, [self.product.pk]))
        count.assert_called_once_with([self.product.pk], integration=self.integration)
        self.product_link.refresh_from_db()
        self.assertEqual(self.product_link.meta, {'chrtID': 42})
        self.assertFalse(self.product_link.notify_stock)

        self.expect_stock(amount=0)
        with patch.object(Product, 'get_stocks') as count:
            self.assertTrue(self.run_task(tasks.notify_product_stocks, [self.product.pk], zero_out=True))
        count.assert_not_called()

    def test_unlinks_a_product_without_gtin_and_texts_the_site_and_integration_managers(self):
        Product.objects.filter(pk=self.product.pk).update(gtin='')
        with patch('integrations.wb.tasks.send_message.s') as message:
            self.assertFalse(self.run_task(tasks.notify_product_stocks, [self.product.pk]))
        self.assertEqual([call.args[0] for call in message.call_args_list], ['+79990000001', '+79990000002'])
        self.assertFalse(ProductIntegration.objects.filter(pk=self.product_link.pk).exists())

    def test_texts_nobody_when_the_managers_turned_it_off(self):
        StaffNotification.objects.create(event=StaffNotification.MARKETPLACE, sms=False)
        Product.objects.filter(pk=self.product.pk).update(gtin='')
        with patch('integrations.wb.tasks.send_message.s') as message:
            self.assertFalse(self.run_task(tasks.notify_product_stocks, [self.product.pk]))
        message.assert_not_called()
        self.assertFalse(ProductIntegration.objects.filter(pk=self.product_link.pk).exists())

    def test_keeps_stock_pending_when_card_lookup_is_rate_limited(self):
        self.expect_card_lookup({'status': 429, 'detail': 'Rate limit reached'}, status=429)
        with patch('integrations.wb.tasks.sleep'), self.assertLogs('wb', 'ERROR'):
            self.assertFalse(self.run_task(tasks.notify_product_stocks, [self.product.pk]))
        self.product_link.refresh_from_db()
        self.assertTrue(self.product_link.notify_stock)
        self.assertIsNone(self.product_link.meta)

    def test_a_key_the_card_lookup_refuses_is_the_integrations_failure(self):
        """ Such as one without the Content scope: the products would go without stock while health stayed green """
        for status in (401, 403):
            with self.subTest(status=status):
                self.expect_card_lookup({'title': 'unauthorized', 'detail': 'No access to content', 'status': status}, status=status)
                with patch('integrations.wb.tasks.sleep'), self.assertLogs('wb', 'ERROR'), \
                        self.assertRaisesRegex(tasks.TaskFailure, 'No access to content'):
                    self.run_task(tasks.notify_product_stocks, [self.product.pk])
                self.product_link.refresh_from_db()
                self.assertTrue(self.product_link.notify_stock)
        self.assertEqual(HealthCheck.objects.get(operation='integrations.wb.tasks.notify_product_stocks').failures, 2)

    def test_a_card_lookup_refused_for_the_product_waits_for_the_next_run(self):
        self.expect_card_lookup({'title': 'bad request', 'detail': 'Invalid filter', 'status': 400}, status=400)
        with patch('integrations.wb.tasks.sleep'), self.assertLogs('wb', 'ERROR'):
            self.assertFalse(self.run_task(tasks.notify_product_stocks, [self.product.pk]))
        self.product_link.refresh_from_db()
        self.assertTrue(self.product_link.notify_stock)
        self.assertEqual(HealthCheck.objects.get(operation='integrations.wb.tasks.notify_product_stocks').failures, 0)

    def test_retries_a_server_error_of_the_card_lookup(self):
        with patch('integrations.wb.tasks.urlopen', side_effect=server_error('{"detail": "Maintenance"}')), \
                patch('integrations.wb.tasks.sleep'), self.assertLogs('wb', 'ERROR'), self.assertRaises(OSError):
            self.run_task(tasks.notify_product_stocks, [self.product.pk])
        self.product_link.refresh_from_db()
        self.assertTrue(self.product_link.notify_stock)

    def test_retries_zeroing_that_wildberries_limits_by_the_rate(self):
        """ It is queued once, when the product leaves the integration: a failure would leave its stock there """
        self.market.expect(ITEMS, STOCKS, 'PUT', {'title': 'too many requests', 'detail': 'Rate limit reached', 'status': 429},
                           status=429, path_params={'warehouseId': 101}, body={'stocks': [{'chrtId': 42, 'amount': 0}]})
        with self.assertLogs('wb', 'ERROR'), self.assertRaises(OSError):
            self.run_task(tasks.zero_out_stocks, [42])

    def test_zeroes_the_stock_of_sizes_by_their_ids(self):
        self.expect_stock(amount=0)
        self.assertTrue(self.run_task(tasks.zero_out_stocks, [42]))
        self.assertEqual(HealthCheck.objects.get(operation='integrations.wb.tasks.zero_out_stocks').failures, 0)

    def test_a_size_wildberries_does_not_know_has_no_stock_to_zero(self):
        self.market.expect(ITEMS, STOCKS, 'PUT', [{'code': 'NotFound', 'message': 'Not found', 'data': [{'sku': '', 'chrtId': 42, 'amount': 0}]}],
                           status=409, path_params={'warehouseId': 101}, body={'stocks': [{'chrtId': 42, 'amount': 0}]})
        with self.assertLogs('wb', 'INFO'):
            self.assertTrue(self.run_task(tasks.zero_out_stocks, [42]))
        self.assertEqual(HealthCheck.objects.get(operation='integrations.wb.tasks.zero_out_stocks').failures, 0)

    def test_stock_zeroing_queued_before_the_link_went_finds_nothing(self):
        """ What the former receiver queued, the size's id to be read from the link, which the removal deleted """
        self.product_link.delete()
        self.assertFalse(self.run_task(tasks.notify_product_stocks, [self.product.pk], zero_out=True))


class ProductRemovalTests(TestCase):
    """ A product taken out of a Wildberries integration has its stock there zeroed, by the size its link kept """

    def setUp(self):
        add_marketplace_sites()
        self.integration = Integration.objects.create(
            name='Wildberries', utm_source='wb', source_site=Site.objects.get(domain='wildberries.ru'),
            target_site=Site.objects.get_current(), uses_api=True, enabled=True, settings={'warehouse_id': 101})
        self.product = add_product(1, gtin='4603743187500')
        self.link = ProductIntegration.objects.create(product=self.product, integration=self.integration, meta={'chrtID': 42})
        self.zero_out = self.enterContext(patch('integrations.wb.signals.zero_out_stocks'))

    def removed(self, remove):
        """ The sizes whose stock was zeroed once remove() committed, none before """
        with self.captureOnCommitCallbacks(execute=True):
            remove()
            self.zero_out.s.assert_not_called()
        return [call.args[0] for call in self.zero_out.s.call_args_list]

    def test_every_way_of_taking_it_out(self):
        # deleting the product too, which the tests can't: it reaches the legacy forum tables
        for name, remove in (
            ('list', lambda: self.product.integrations.set([])),
            ('action', lambda: self.integration.products.remove(self.product)),
            ('page', lambda: ProductIntegration.objects.get(pk=self.link.pk).delete()),
        ):
            with self.subTest(name):
                self.zero_out.reset_mock()
                self.assertEqual(self.removed(remove), [[42]])
                self.zero_out.s.assert_called_once_with([42], 'wb', target_site_id=self.integration.target_site_id)
                self.link = ProductIntegration.objects.create(product=self.product, integration=self.integration, meta={'chrtID': 42})

    def test_not_without_stock_sent_or_a_warehouse(self):
        ProductIntegration.objects.filter(pk=self.link.pk).update(meta=None)
        self.assertEqual(self.removed(lambda: self.product.integrations.clear()), [])
        self.link = ProductIntegration.objects.create(product=self.product, integration=self.integration, meta={'chrtID': 42})
        Integration.objects.filter(pk=self.integration.pk).update(settings={})
        self.assertEqual(self.removed(lambda: self.product.integrations.clear()), [])

    def test_not_when_the_integration_goes_too(self):
        self.assertEqual(self.removed(lambda: Integration.objects.filter(pk=self.integration.pk).delete()), [])


class OtherIntegrationsOfTheSiteTests(TestCase):
    """
    An integration on Wildberries' site without the API, such as one of the goods staff send to its warehouse (FBO),
    takes no part in the exchange: it has none of its settings
    """

    def setUp(self):
        add_marketplace_sites()
        site, storefront = Site.objects.get(domain='wildberries.ru'), Site.objects.get_current()
        self.integration = Integration.objects.create(name='Wildberries', utm_source='wb', source_site=site, target_site=storefront,
                                                      uses_api=True, enabled=True, settings={'warehouse_id': 101})
        fbo = Integration.objects.create(name='WB FBO', utm_source='wb_fbo', source_site=site, target_site=storefront, enabled=True,
                                         manual_orders=True, uses_fbo=True)
        product = add_product(1, gtin='4603743187500')
        for integration in (self.integration, fbo):
            ProductIntegration.objects.create(product=product, integration=integration, notify_stock=True)

    def test_polls_and_stock_take_only_the_integrations_of_the_api(self):
        for poll, task in ((tasks.get_new_orders, 'get_integration_new_orders'), (tasks.get_detached_orders, 'get_integration_detached_orders'),
                           (tasks.get_order_statuses, 'get_integration_order_statuses')):
            with self.subTest(task), patch(f'integrations.wb.tasks.{task}') as polled:
                self.assertEqual(poll.run(), 1)
                polled.s.assert_called_once_with('wb', target_site_id=self.integration.target_site_id)
        with patch('integrations.wb.tasks.notify_product_stocks') as notify:
            self.assertEqual((tasks.notify_marked_stocks.run(), tasks.notify_integration_stocks.run()), (1, 1))
        self.assertEqual({call.args[1] for call in notify.s.call_args_list}, {'wb'})
