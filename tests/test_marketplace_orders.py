"""
The order exchange that the marketplaces share (integrations/orders.py): an order is registered once and never
without its items. The marketplaces' own tests (test_ozon.py, test_wb.py, test_ym.py) cover the rest through their
tasks. See settings.py on how to run.
"""
import threading
import time
from importlib import import_module
from unittest import mock

from django.apps import apps
from django.contrib.sites.models import Site
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase

from integrations.orders import OrderExchange
from sewingworld.models import SiteProfile
from shop.models import Basket, Integration, Order, OrderItem, ShopUser

from .fixtures import add_marketplace_sites, add_product


class ExchangeSetup:
    def set_up_exchange(self):
        add_marketplace_sites()
        site = Site.objects.get(domain='wildberries.ru')
        SiteProfile.objects.create(site=site)
        self.user = ShopUser.objects.create(phone='0003')
        self.integration = Integration.objects.create(
            name='Wildberries', utm_source='wb', source_site=site,
            target_site=Site.objects.get_current(), uses_api=True, enabled=True, user=self.user,
        )
        self.product = add_product(1, article='machine')
        self.exchange = OrderExchange('Wildberries', 'Wildberries', logger='wb')

    def lines(self):
        return {self.product: (1, 0)}, []

    def orders(self):
        return Order.objects.filter(integration=self.integration, integration_number='555')


class RegistrationTests(ExchangeSetup, TestCase):
    def setUp(self):
        self.set_up_exchange()

    def test_an_order_that_fails_to_be_placed_leaves_nothing_and_is_placed_next_time(self):
        with mock.patch.object(OrderItem, 'save', side_effect=DatabaseError('lost connection')), self.assertRaises(DatabaseError):
            self.exchange.register(self.integration, 555, self.lines)
        self.assertFalse(self.orders().exists())
        self.assertFalse(Basket.objects.exists())

        order = self.exchange.register(self.integration, 555, self.lines)
        self.assertEqual(order.items.get().product, self.product)
        self.assertIsNone(self.exchange.register(self.integration, '555', self.lines))
        self.assertEqual(self.orders().count(), 1)

    def test_the_database_refuses_a_number_the_integration_has(self):
        other = Integration.objects.create(name='Ozon', utm_source='ozon', source_site=self.integration.source_site,
                                           target_site=self.integration.target_site, uses_api=True)
        user = ShopUser.objects.get(phone='0003')

        def order(integration, number):
            return Order.objects.create(site=integration.target_site, user=user, integration=integration,
                                        integration_number=number)

        order(self.integration, '555')
        with transaction.atomic(), self.assertRaises(IntegrityError):
            order(self.integration, '555')
        # the same number in another integration, and orders without a number
        order(other, '555')
        for _ in range(2):
            order(self.integration, '')
        self.assertEqual(Order.objects.filter(integration_number='555').count(), 2)

    def test_the_order_is_the_integrations_users_and_none_is_placed_without_one(self):
        other_user = ShopUser.objects.create(phone='0004')
        other = Integration.objects.create(name='WB 2', utm_source='wb2', source_site=self.integration.source_site,
                                           target_site=self.integration.target_site, uses_api=True, enabled=True, user=other_user)
        self.assertEqual(self.exchange.register(self.integration, 555, self.lines).user, self.user)
        self.assertEqual(self.exchange.register(other, 556, self.lines).user, other_user)

        Integration.objects.filter(pk=other.pk).update(user=None)
        other.refresh_from_db()
        baskets = Basket.objects.count()
        with self.assertRaisesMessage(ValueError, 'Wildberries: у интеграции WB 2 не указан пользователь заказов'):
            self.exchange.register(other, 557, self.lines)
        self.assertFalse(Order.objects.filter(integration_number='557').exists())
        self.assertEqual(Basket.objects.count(), baskets)

    def test_an_account_shared_by_integrations_of_the_api_only(self):
        """ Not by one on the marketplace's site whose orders staff add, whose numbers are theirs """
        exchange = OrderExchange('Wildberries', 'Wildberries', logger='wb', shared_accounts=True)
        other = Integration.objects.create(name='WB 2', utm_source='wb2', source_site=self.integration.source_site,
                                           target_site=self.integration.target_site, uses_api=True)
        Integration.objects.create(name='WB FBO', utm_source='wb_fbo', source_site=self.integration.source_site,
                                   target_site=self.integration.target_site, manual_orders=True, uses_fbo=True)
        self.assertEqual(set(exchange.scope(self.integration)), {self.integration, other})


class ServiceUserMigrationTests(TestCase):
    """ Migration shop 0305 names the users that the exchanges placed their orders for, by phone until then """
    migration = import_module('shop.migrations.0305_integration_user')

    def test_integrations_of_the_api_get_the_user_of_their_marketplace(self):
        add_marketplace_sites()
        sites = {domain: Site.objects.get_or_create(domain=domain, defaults={'name': domain})[0]
                 for domain in ('market.yandex.ru', 'ozon.ru', 'wildberries.ru', 'mvideo.ru')}
        users = {phone: ShopUser.objects.create(phone=phone) for phone in ('0000', '0002', '0003')}
        storefront = Site.objects.get_current()
        own = ShopUser.objects.create(phone='0005')

        def integration(utm_source, domain, **fields):
            return Integration.objects.create(name=utm_source, utm_source=utm_source, source_site=sites[domain], target_site=storefront,
                                              **{'uses_api': True, **fields})

        expected = {
            integration('beru', 'market.yandex.ru'): users['0000'],
            integration('taxi', 'market.yandex.ru', enabled=False): users['0000'],
            integration('ozon', 'ozon.ru'): users['0002'],
            integration('wb', 'wildberries.ru'): users['0003'],
            integration('wb_own', 'wildberries.ru', user=own): own,  # named already
            integration('wb_fbo', 'wildberries.ru', uses_api=False, manual_orders=True): None,  # no exchange's
            integration('mvideo', 'mvideo.ru'): None,  # no exchange
        }
        self.migration.name_service_users(apps, None)
        for item, user in expected.items():
            item.refresh_from_db()
            self.assertEqual(item.user, user, item.utm_source)

    def test_nothing_without_the_users(self):
        add_marketplace_sites()
        ozon = Integration.objects.create(name='Ozon', utm_source='ozon', source_site=Site.objects.get(domain='ozon.ru'),
                                          target_site=Site.objects.get_current(), uses_api=True)
        self.migration.name_service_users(apps, None)
        ozon.refresh_from_db()
        self.assertIsNone(ozon.user)


class RegistrationRaceTests(ExchangeSetup, TransactionTestCase):
    serialized_rollback = True  # the current Site from migrations, which an earlier TransactionTestCase flushes

    def setUp(self):
        self.set_up_exchange()

    def waiting_for_a_lock(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_stat_clear_snapshot()')  # a transaction would see the activity of its start
            cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
            return cursor.fetchone()[0] > 0

    def test_an_overlapping_import_waits_and_finds_the_order(self):
        # An import placing the order (a retry, or the import of other warehouses' orders) has not committed yet,
        # when another one looks for it
        result = {}

        def other_import():
            try:
                result['order'] = self.exchange.register(self.integration, 555, self.lines)
            except Exception as error:  # reported by the test's thread
                result['error'] = error
            finally:
                connection.close()

        other = threading.Thread(target=other_import)
        with transaction.atomic():
            self.assertIsNotNone(self.exchange.register(self.integration, 555, self.lines))
            other.start()
            deadline = time.monotonic() + 5
            while other.is_alive() and not self.waiting_for_a_lock() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(other.is_alive(), f'The other import did not wait for the first one: {result}')
        other.join(10)
        self.assertFalse(other.is_alive())
        self.assertEqual(result, {'order': None})
        self.assertEqual(self.orders().count(), 1)
