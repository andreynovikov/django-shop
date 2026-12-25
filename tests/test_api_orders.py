"""
Orders, serial numbers of the products bought and warranty cards. See settings.py on how to run.
"""
import copy
import re
import threading
import uuid
from base64 import b64decode
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, Permission
from django.contrib.sites.models import Site
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from rest_framework.authtoken.models import Token
from yookassa import Configuration
from yookassa.domain.exceptions.bad_request_error import BadRequestError

from sewingworld.api.orders import BASKET_EMPTY, BASKET_GONE, NOT_ORDERABLE_MANY, NOT_ORDERABLE_ONE, NOT_WHOLE_PACKS_MANY, \
    NOT_WHOLE_PACKS_ONE, ORDER_FAILED, ORDER_IN_WORK, PAYMENT_FAILED, RESERVATION_CLOSED, RESERVATION_OUTCOME
from sewingworld.api.shopping import PRODUCT_NOT_ORDERABLE
from sewingworld.models import SiteProfile
from shop.models import Basket, Contractor, Courier, Integration, Manufacturer, Order, PosTerminal, Product, ProductPrice, ProductRelation, \
    ProductSet, Serial, ShopUser, Stock, Store, Supplier
from shop.tasks.workflow import RESERVATION_EXPIRED_ALERT, alert_expired_reservations

from .clients import StorefrontClient, add_storefront_key, api_reader, count_queries, signed_in, token_client
from .fixtures import add_city, add_marketplace_sites, add_product

PHONE = '+79161234567'
# What a checkout's line costs: its item, the buyer's watch of its price ended, its product's stock reset (its sets
# looked up, the marketplaces' receivers), and the stock counted again for the response. A full save of the product, or
# prices and parts read line by line, cost more.
LINE_QUERIES = 10
# the fiscal data of a ModulPOS cash document (no registration status), and its receipt at Taxcom
FISCAL_INFO = {'sum': 20500.0, 'fnNumber': '7380440903283577', 'fnDocNumber': 2018, 'fnDocMark': 3921617603}
TAXCOM_URL = 'https://receipt.taxcom.ru/v01/show?fp=3921617603&s=20500.0'


class Shop:
    def setUp(self):
        add_storefront_key()
        add_marketplace_sites()
        self.site = Site.objects.get_current()
        self.seller = Contractor.objects.create(code='seller', name='ООО Продавец', vat_rate=Contractor.VAT_RATE_20,
                                                tax_system=Contractor.TAX_SYSTEM_GTS)
        for target, new in (
            # Constance refuses the local-memory cache of the tests
            ('shop.models.order.config', SimpleNamespace(sw_default_seller=self.seller.pk)),
        ):
            patcher = mock.patch(target, new=new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = ShopUser.objects.create(phone=PHONE, name='Покупатель', phone_verified=True)
        self.client = signed_in(self.user)
        self.machine = add_product(1, title='Janome 1225s', price=20000, sites=[self.site], enabled=True)
        self.needles = add_product(2, title='Иглы', price=300, sites=[self.site], enabled=True)

    def order(self, **fields):
        fields.setdefault('user', self.user)
        fields.setdefault('site', self.site)
        fields.setdefault('seller', self.seller)
        return Order.objects.create(**fields)

    def ids(self, path='/api/v0/orders/', **params):
        response = self.client.get(path, params)
        self.assertEqual(response.status_code, 200, response.content)
        return [order['id'] for order in response.json()['results']]


class Base(Shop, TestCase):
    pass


class ListTests(Base):
    def test_own_orders_newest_first(self):
        first, second = self.order(), self.order()
        self.order(user=ShopUser.objects.create(phone='+79160000000'))
        self.assertEqual(self.ids(), [second.id, first.id])

    def test_by_status(self):
        new = self.order()
        done = self.order(status=Order.STATUS_DONE)
        finished = self.order(status=Order.STATUS_FINISHED)
        canceled = self.order(status=Order.STATUS_CANCELED)
        self.assertEqual(self.ids(filter='active'), [new.id])
        self.assertEqual(self.ids(filter='done'), [finished.id, done.id])
        self.assertEqual(self.ids(filter='canceled'), [canceled.id])

    def test_by_site(self):
        self.order()
        there = self.order(site=Site.objects.create(domain='other.test', name='other'))
        self.assertEqual(self.ids(site=there.site_id), [there.id])
        response = self.client.get('/api/v0/orders/', {'site': 'abc'})
        self.assertEqual((response.status_code, response.json()), (400, {'site': ['Неверное значение']}))

    def test_anonymous(self):
        self.assertEqual(StorefrontClient().get('/api/v0/orders/').status_code, 403)

    def test_queries_do_not_grow_with_the_orders(self):
        # paid with receipts of a courier's terminal and of the seller's, which the receipt links look up
        courier = Courier.objects.create(name='Курьер', pos_terminal=PosTerminal.objects.create(
            id='courier', seller=Contractor.objects.create(code='courier', name='ИП Курьер'),
            fiscal_operator=PosTerminal.OPERATOR_TAXCOM))
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)

        def add_order():
            order = self.order(courier=courier)
            order.items.create(product=self.machine, product_price=20000)
            order.items.create(product=self.needles, product_price=300, quantity=2)
            fiscal = {**FISCAL_INFO, 'registration': 'succeeded'} if order.id % 2 else FISCAL_INFO
            Order.objects.filter(pk=order.pk).update(paid=True, meta={'fiscalInfo': fiscal})
            return order

        def queries():
            Product.objects.update(num=5)  # adding to an order resets the stock, the order page would count it
            return count_queries(lambda: self.client.get('/api/v0/orders/'), lambda: self.client.get(f'/api/v0/orders/{order.id}/'))

        order = add_order()
        few = queries()
        for _ in range(3):
            add_order()
        order.items.create(product=add_product(3), product_price=100)
        self.assertEqual(queries(), few)
        results = self.client.get('/api/v0/orders/').json()['results']
        self.assertEqual(results[-1]['total'], 20700)
        self.assertEqual({result['receipt_url'].split('?')[0] for result in results},
                         {'https://consumer.1-ofd.ru/ticket', 'https://receipt.taxcom.ru/v01/show'})

    def test_receipt_link(self):
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_TAXCOM)
        paid, unpaid = self.order(), self.order()
        Order.objects.filter(pk__in=[paid.pk, unpaid.pk]).update(meta={'fiscalInfo': FISCAL_INFO})
        Order.objects.filter(pk=paid.pk).update(paid=True)
        results = self.client.get('/api/v0/orders/').json()['results']
        self.assertEqual([(result['id'], result['receipt_url']) for result in results],
                         [(unpaid.id, None), (paid.id, TAXCOM_URL)])


class RetrieveTests(Base):
    def test_own_order(self):
        order = self.order(delivery=Order.DELIVERY_POST, delivery_price=500, payment=Order.PAYMENT_CARD)
        order.items.create(product=self.machine, product_price=20000, quantity=2)
        data = self.client.get(f'/api/v0/orders/{order.id}/').json()
        self.assertEqual((data['total'], data['status_text'], data['payment_text']), (40500, 'новый заказ', 'банковская карта'))
        self.assertEqual((data['delivery'], data['delivery_text']), (Order.DELIVERY_POST, 'почта России'))
        self.assertEqual([(item['product']['id'], item['quantity'], item['price']) for item in data['items']], [(1, 2, 40000)])

    def test_stock_of_a_set_holding_several_of_a_part(self):
        # none, the last one or plenty, as in the basket, see public_stock()
        supplier = Supplier.objects.create(code='s1', code1c='s1', name='Склад', order=1, count_in_stock=Supplier.COUNT_STOCK)
        Stock.objects.create(product=self.machine, supplier=supplier, quantity=75)  # a few sets of 10, the order's taken off
        bundle = add_product(30, num=-1)
        ProductSet.objects.create(declaration=bundle, constituent=self.machine, quantity=10)
        order = self.order()
        order.items.create(product=bundle, product_price=5000, quantity=1)
        order.items.create(product=self.machine, product_price=20000, quantity=1)
        instock = {item['product']['id']: item['product']['instock'] for item in self.client.get(f'/api/v0/orders/{order.id}/').json()['items']}
        self.assertTrue(1 < Product.objects.get(pk=bundle.pk).num < 10)
        self.assertEqual(instock, {bundle.id: 10, self.machine.id: 10})

    def test_products_priced_for_the_orders_site(self):
        """
        Read through another storefront, an order's products show the prices of the site it was made on, not of that
        storefront's: a dealers' storefront would tell the dealers' price of anything in a retail order
        """
        dealers = Site.objects.create(domain='dealers.test', name='dealers')
        SiteProfile.objects.create(site=dealers, wholesale=True, frontend_key='dealers-key')
        Product.objects.filter(pk=self.machine.pk).update(ws_price=12000, ws_pack_only=True, pack_factor=2)
        dealer_client = StorefrontClient(headers={'X-Frontend-Key': 'dealers-key'})
        dealer_client.force_login(self.user)
        retail = self.order()
        retail.items.create(product=self.machine, product_price=20000)
        wholesale = self.order(site=dealers)
        wholesale.items.create(product=self.machine, product_price=12000, quantity=2)
        for order, prices in ((retail, (20000, 20000, 1)), (wholesale, (12000, 12000, 2))):
            for client in (self.client, dealer_client):
                with self.subTest(order=order.site.name, through='dealers' if client is dealer_client else 'retail'):
                    product = client.get(f'/api/v0/orders/{order.id}/').json()['items'][0]['product']
                    self.assertEqual((product['price'], product['cost'], product['pack']), prices)

    def test_receipt_link(self):
        order = self.order()
        self.assertIsNone(self.client.get(f'/api/v0/orders/{order.id}/').json()['receipt_url'])
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_TAXCOM)
        Order.objects.filter(pk=order.pk).update(paid=True, meta={'fiscalInfo': FISCAL_INFO})
        self.assertEqual(self.client.get(f'/api/v0/orders/{order.id}/').json()['receipt_url'], TAXCOM_URL)

    def test_order_of_another_user(self):
        order = self.order(user=ShopUser.objects.create(phone='+79160000000'))
        self.assertEqual(self.client.get(f'/api/v0/orders/{order.id}/').status_code, 404)

    def test_cannot_be_deleted(self):
        order = self.order()
        self.assertEqual(self.client.delete(f'/api/v0/orders/{order.id}/').status_code, 405)
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())


class ReadAllTests(Base):
    """ The holder of the api_read_orders permission, such as analytics, reads every order whole and changes none """
    def setUp(self):
        super().setUp()
        self.reader, self.reader_client = api_reader('api_read_orders')
        self.other = ShopUser.objects.create(phone='+79160000000')

    def full_order(self, **fields):
        order = self.order(delivery_price=500, payment=Order.PAYMENT_CARD, name='Покупатель', phone=PHONE, **fields)
        order.items.create(product=self.machine, product_price=20000, quantity=2, pct_discount=10)
        return order

    def test_lists_every_order_whole(self):
        mine, theirs = self.full_order(), self.full_order(user=self.other)
        response = self.reader_client.get('/api/v0/orders/')
        self.assertEqual(response.status_code, 200, response.content)
        results = response.json()['results']
        self.assertEqual([order['id'] for order in results], [theirs.id, mine.id])
        data = results[1]
        self.assertEqual((data['user'], data['site'], data['seller'], data['phone'], data['total'], data['products_price']),
                         (self.user.id, self.site.id, self.seller.id, PHONE, 36500, 36000))
        self.assertEqual((data['status_text'], data['payment_text']), ('новый заказ', 'банковская карта'))
        item = data['items'][0]
        self.assertEqual((item['product'], item['quantity'], item['pct_discount'], item['discount'], item['price']),
                         (self.machine.id, 2, 10, 2000, 36000))
        for private in ('basket_checkout_key', 'owner', 'lock_token', 'locked_until', 'recipient_name', 'recipient_phone'):
            self.assertNotIn(private, data)

    def test_filters(self):
        new = self.order(user=self.other)
        canceled = self.order(status=Order.STATUS_CANCELED)
        there = self.order(user=self.other, site=Site.objects.create(domain='other.test', name='other'))
        ids = [order['id'] for order in self.reader_client.get('/api/v0/orders/', {'filter': 'active'}).json()['results']]
        self.assertEqual(ids, [there.id, new.id])
        ids = [order['id'] for order in self.reader_client.get('/api/v0/orders/', {'filter': 'canceled'}).json()['results']]
        self.assertEqual(ids, [canceled.id])
        ids = [order['id'] for order in self.reader_client.get('/api/v0/orders/', {'site': there.site_id}).json()['results']]
        self.assertEqual(ids, [there.id])

    def test_reads_any_order(self):
        order = self.full_order(user=self.other)
        data = self.reader_client.get(f'/api/v0/orders/{order.id}/').json()
        self.assertEqual((data['id'], data['user'], data['total']), (order.id, self.other.id, 36500))

    def test_changes_none(self):
        order = self.order(user=self.other)
        self.assertEqual(self.reader_client.patch(f'/api/v0/orders/{order.id}/', {'comment': 'Чужое'}, format='json').status_code, 404)
        self.assertEqual(self.reader_client.post(f'/api/v0/orders/{order.id}/pay/').status_code, 404)
        self.assertEqual(self.reader_client.post('/api/v0/orders/last/').json(), {'id': None})
        order.refresh_from_db()
        self.assertEqual(order.comment, '')

    def test_reader_of_users_sees_only_own_orders(self):
        users_reader, client = api_reader('api_read_users', phone='+79160000008')
        own, theirs = self.order(user=users_reader), self.order()
        self.assertEqual([order['id'] for order in client.get('/api/v0/orders/').json()['results']], [own.id])
        self.assertEqual(client.get(f'/api/v0/orders/{theirs.id}/').status_code, 404)

    def test_through_a_group(self):
        _, client = api_reader('api_read_orders', phone='+79160000008', through_group=True)
        order = self.order(user=self.other)
        self.assertEqual([order['id'] for order in client.get('/api/v0/orders/').json()['results']], [order.id])

    def test_superuser_sees_only_own_orders(self):
        superuser = ShopUser.objects.create(phone='+79160000001', is_superuser=True, is_staff=True)
        own = self.order(user=superuser)
        theirs = self.order()
        for client in (signed_in(superuser), token_client(superuser)):
            results = client.get('/api/v0/orders/').json()['results']
            self.assertEqual([order['id'] for order in results], [own.id])
            self.assertNotIn('user', results[0])
            self.assertEqual(client.get(f'/api/v0/orders/{theirs.id}/').status_code, 404)

    def test_queries_do_not_grow_with_the_orders(self):
        def queries():
            return count_queries(lambda: self.reader_client.get('/api/v0/orders/'),
                                 lambda: self.reader_client.get(f'/api/v0/orders/{order.id}/'))

        order = self.full_order()
        few = queries()
        for user in (self.user, self.other, self.other):
            self.full_order(user=user).items.create(product=self.needles, product_price=300)
        self.assertEqual(queries(), few)


class CreateTests(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.multiple('sewingworld.api.orders', notify_user_order_new_mail=mock.DEFAULT, notify_user_order_new_sms=mock.DEFAULT)
        self.notices = patcher.start()
        self.addCleanup(patcher.stop)

    def fill_basket(self):
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 1, 'quantity': 2}, format='json')
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 2}, format='json')
        return basket

    def checkout_queries(self, *products):
        """ The queries of a checkout of a basket with one of each product """
        basket = self.client.post('/api/v0/baskets/').json()['id']
        for product in products:
            self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': product.pk}, format='json')
        with CaptureQueriesContext(connection) as context, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/api/v0/orders/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()['items']), len(products))
        return len(context.captured_queries)

    def test_each_line_costs_a_few_queries(self):
        products = [add_product(pk, sites=[self.site], enabled=True) for pk in range(10, 16)]
        few = self.checkout_queries(*products[:2])
        more = self.checkout_queries(*products[2:])
        self.assertLessEqual(more - few, 2 * LINE_QUERIES)

    def test_basket_becomes_an_order(self):
        self.fill_basket()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/api/v0/orders/')
        self.assertEqual(response.status_code, 200)
        order = Order.objects.get()
        self.assertEqual((response.json()['id'], response.json()['total']), (order.id, 40300))
        self.assertEqual((order.user, order.site, order.seller, order.name, order.phone), (self.user, self.site, self.seller, 'Покупатель', PHONE))
        self.assertEqual([(item.product_id, item.quantity) for item in order.items.all()], [(1, 2), (2, 1)])
        self.assertFalse(Basket.objects.exists())
        for notice in self.notices.values():
            # they wait for the checkout steps, see shop/checkout.py
            notice.apply_async.assert_called_once_with((order.id,), {'checkout_delay': 1800.0}, countdown=1800.0)

    def test_no_integration_for_a_storefront_order(self):
        """
        A marketplace's order would go to its site, prices and 1C contractors, and stop the buyer's notices; one that
        staff add for an integration would hand its products to whoever registers their warranty cards; a feed's
        would be cash on delivery with its 1C contractors and warehouse
        """
        Integration.objects.create(name='Ozon', code='ozon', source_site=Site.objects.get(domain='ozon.ru'),
                                   target_site=self.site, enabled=True, uses_api=True, seller=self.seller)
        Integration.objects.create(name='Ozon FBO', code='ozon_fbo', source_site=self.site, target_site=self.site, enabled=True,
                                   manual_orders=True, uses_fbo=True)
        Integration.objects.create(name='Feed', code='feed', source_site=self.site, target_site=self.site, enabled=True)
        self.fill_basket()
        response = self.client.post('/api/v0/orders/')
        self.assertEqual(response.status_code, 200, response.content)
        order = Order.objects.get(pk=response.json()['id'])
        self.assertEqual((order.integration, order.site, order.payment, order.total), (None, self.site, Order.PAYMENT_UNKNOWN, 40300))

    def test_products_that_cannot_be_ordered_are_named(self):
        basket = self.fill_basket()
        Product.objects.filter(pk=1).update(enabled=False)
        response = self.client.post('/api/v0/orders/', headers={'Idempotency-Key': str(basket)})
        self.assertEqual((response.status_code, response.json()), (400, {'detail': NOT_ORDERABLE_ONE.format('«Janome 1225s»')}))
        self.needles.sites.clear()
        response = self.client.post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': NOT_ORDERABLE_MANY.format('«Janome 1225s», «Иглы»')}))
        self.assertFalse(Order.objects.exists())
        self.assertTrue(Basket.objects.filter(pk=basket).exists())
        for notice in self.notices.values():
            notice.apply_async.assert_not_called()

        # what the basket has left can be ordered
        self.client.post(f'/api/v0/baskets/{basket}/remove/', {'product': 1}, format='json')
        self.needles.sites.set([self.site])
        self.assertEqual(self.client.post('/api/v0/orders/').status_code, 200)
        self.assertEqual([item.product_id for item in Order.objects.get().items.all()], [2])

    def test_parts_of_packs_on_a_wholesale_site(self):
        """ The basket holds them from before the products were sold in packs """
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk__in=[1, 2]).update(ws_price=100)
        basket = self.fill_basket()
        Product.objects.filter(pk=1).update(ws_pack_only=True, pack_factor=5)
        response = self.client.post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': NOT_WHOLE_PACKS_ONE.format('«Janome 1225s», в упаковке 5 шт.')}))
        Product.objects.filter(pk=2).update(ws_pack_only=True, pack_factor=10)
        response = self.client.post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {
            'detail': NOT_WHOLE_PACKS_MANY.format('«Janome 1225s», в упаковке 5 шт.; «Иглы», в упаковке 10 шт.')}))
        self.assertFalse(Order.objects.exists())

        # the cart rounds them up to whole packs
        self.client.post(f'/api/v0/baskets/{basket}/update/', {'product': 1, 'quantity': 2}, format='json')
        self.client.post(f'/api/v0/baskets/{basket}/update/', {'product': 2, 'quantity': 1}, format='json')
        self.assertEqual(self.client.post('/api/v0/orders/').status_code, 200)
        self.assertEqual([(item.product_id, item.quantity) for item in Order.objects.get().items.all()], [(1, 5), (2, 10)])

    def test_free_products_cannot_be_ordered(self):
        self.fill_basket()
        Product.objects.filter(pk=2).update(price=0)
        response = self.client.post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': NOT_ORDERABLE_ONE.format('«Иглы»')}))

    def test_retry_returns_original_order_and_leaves_new_basket_alone(self):
        key = str(self.fill_basket())
        with self.captureOnCommitCallbacks(execute=True):
            first = self.client.post('/api/v0/orders/', headers={'Idempotency-Key': key})
            replay = self.client.post('/api/v0/orders/', headers={'Idempotency-Key': key})
            new_basket = self.fill_basket()
            stale_replay = self.client.post('/api/v0/orders/', headers={'Idempotency-Key': key})
        self.assertEqual(first.status_code, 200)
        for response in (replay, stale_replay):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), first.json())
        self.assertEqual(Order.objects.count(), 1)
        self.assertTrue(Basket.objects.filter(pk=new_basket).exists())
        for notice in self.notices.values():
            notice.apply_async.assert_called_once_with((first.json()['id'],), {'checkout_delay': 1800.0}, countdown=1800.0)

        response = self.client.post('/api/v0/orders/', headers={'Idempotency-Key': str(new_basket)})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.json()['id'], first.json()['id'])

    def test_another_user_cannot_submit_or_replay_a_basket(self):
        key = str(self.fill_basket())
        other = signed_in(ShopUser.objects.create(phone='+79160000000'))
        before = other.post('/api/v0/orders/', headers={'Idempotency-Key': key})
        self.assertEqual(self.client.post('/api/v0/orders/', headers={'Idempotency-Key': key}).status_code, 200)
        after = other.post('/api/v0/orders/', headers={'Idempotency-Key': key})
        for response in (before, after):
            self.assertEqual((response.status_code, response.json()), (400, {'detail': BASKET_GONE}))

    def test_failed_checkout_rolls_back_order_and_can_retry(self):
        basket = self.fill_basket()
        headers = {'Idempotency-Key': str(basket)}
        with mock.patch.object(Basket, 'delete', side_effect=RuntimeError('Delete failed')):
            response = self.client.post('/api/v0/orders/', headers=headers)
        self.assertEqual((response.status_code, response.json()), (500, {'detail': ORDER_FAILED}))
        self.assertFalse(Order.objects.exists())
        self.assertTrue(Basket.objects.filter(pk=basket).exists())
        for notice in self.notices.values():
            notice.apply_async.assert_not_called()

        response = self.client.post('/api/v0/orders/', headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Order.objects.count(), 1)

    def test_invalid_checkout_key_cannot_consume_basket(self):
        basket = self.fill_basket()
        response = self.client.post('/api/v0/orders/', headers={'Idempotency-Key': 'not-a-basket-id'})
        self.assertEqual((response.status_code, response.json()), (400, {'detail': 'Invalid idempotency key'}))
        self.assertTrue(Basket.objects.filter(pk=basket).exists())
        self.assertFalse(Order.objects.exists())

    def test_promo_discount_is_used_up(self):
        session = self.client.session
        session['discount'] = 5
        session.save()
        self.fill_basket()
        order = Order.objects.get(pk=self.client.post('/api/v0/orders/').json()['id'])
        self.assertEqual([item.pct_discount for item in order.items.all()], [5, 5])
        self.assertNotIn('discount', self.client.session)

    def test_without_a_basket(self):
        response = self.client.post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': BASKET_GONE}))

    def test_empty_basket(self):
        self.client.post('/api/v0/baskets/')
        response = self.client.post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': BASKET_EMPTY}))
        self.assertFalse(Order.objects.exists())

    def test_caller_without_a_session_gets_no_basket_of_ended_sessions(self):
        for _ in range(2):
            Basket.objects.create(site=self.site).items.create(product=self.machine)
        token = Token.objects.create(user=self.user)
        response = StorefrontClient(headers={'Authorization': f'Token {token.key}'}).post('/api/v0/orders/')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': BASKET_GONE}))
        self.assertFalse(Order.objects.exists())

    def test_anonymous(self):
        self.assertEqual(StorefrontClient().post('/api/v0/orders/').status_code, 403)


class GiftOrderTests(Base):
    """ The gifts that come with the products of a storefront's order, see BasketItem.gifts """
    def setUp(self):
        super().setUp()
        patcher = mock.patch.multiple('sewingworld.api.orders', notify_user_order_new_mail=mock.DEFAULT, notify_user_order_new_sms=mock.DEFAULT)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gift = add_product(20, title='Зажимы', price=2880, sites=[self.site], enabled=True)
        ProductRelation.objects.create(parent_product=self.machine, child_product=self.gift, kind=ProductRelation.KIND_GIFT)

    def checkout(self, *lines):
        """ Orders the (product, quantity) lines, returns the order and (product, quantity, product price, percent, cost) of its items """
        basket = self.client.post('/api/v0/baskets/').json()['id']
        for product, quantity in lines:
            self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': product.pk, 'quantity': quantity}, format='json')
        response = self.client.post('/api/v0/orders/')
        self.assertEqual(response.status_code, 200, response.content)
        return self.lines(Order.objects.get(pk=response.json()['id']))

    def lines(self, order):
        return order, [(item.product_id, item.quantity, item.product_price, item.pct_discount, item.cost) for item in order.items.all()]

    def test_gift_follows_its_product_free(self):
        order, lines = self.checkout((self.machine, 2), (self.needles, 1))
        self.assertEqual(lines, [(1, 2, 20000, 0, 20000), (20, 2, 2880, 100, 0), (2, 1, 300, 0, 300)])
        self.assertEqual(order.total, 40300)
        items = self.client.get(f'/api/v0/orders/{order.pk}/').json()['items']
        self.assertEqual([(item['product']['id'], item['price'], item['discount_text']) for item in items],
                         [(1, 40000, ''), (20, 0, '100%'), (2, 300, '')])

    def test_gift_bought_as_well_is_paid_for(self):
        order, lines = self.checkout((self.machine, 1), (self.gift, 3))
        self.assertEqual(lines, [(1, 1, 20000, 0, 20000), (20, 1, 2880, 100, 0), (20, 3, 2880, 0, 2880)])
        self.assertEqual(order.total, 20000 + 3 * 2880)

    def test_gift_is_free_whatever_its_price_on_the_site(self):
        ProductPrice.objects.bulk_create([ProductPrice(product=self.gift, site=self.site, price=Decimal('999.50'), cur_price=0, val_discount=100)])
        _, lines = self.checkout((self.machine, 1))
        self.assertEqual(lines[1], (20, 1, 1000, 100, 0))
        Basket.objects.all().delete()
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.update(ws_price=100)
        order, lines = self.checkout((self.machine, 1))
        self.assertEqual((lines[1], order.total), ((20, 1, Decimal('999.50'), 100, 0), 100))

    def test_gift_of_a_set_follows_its_parts(self):
        bundle = add_product(10, title='Набор', price=600, recalculate_price=True, sites=[self.site], enabled=True)
        ProductSet.objects.create(declaration=bundle, constituent=add_product(11, price=600))
        ProductSet.objects.create(declaration=bundle, constituent=self.machine, discount=100)  # its own gift isn't the set's
        ProductRelation.objects.create(parent_product=bundle, child_product=self.needles, kind=ProductRelation.KIND_GIFT)
        order, lines = self.checkout((bundle, 2))
        self.assertCountEqual([line[:2] for line in lines[:2]], [(11, 2), (1, 2)])  # the parts of a set have no order
        self.assertEqual((lines[2:], order.total), ([(2, 2, 300, 100, 0)], 1200))

    def test_set_given_becomes_its_parts(self):
        ProductSet.objects.create(declaration=self.gift, constituent=add_product(11, price=600))
        ProductSet.objects.create(declaration=self.gift, constituent=add_product(12, price=200), quantity=3)
        order, lines = self.checkout((self.machine, 2))
        self.assertEqual(lines, [(1, 2, 20000, 0, 20000), (11, 2, 600, 100, 0), (12, 6, 200, 100, 0)])
        self.assertEqual(order.total, 40000)

    def test_gift_off_sale_is_left_out(self):
        Product.objects.filter(pk=self.gift.pk).update(enabled=False)
        self.assertEqual(self.checkout((self.machine, 1))[1], [(1, 1, 20000, 0, 20000)])

    def test_preorder_has_the_gift(self):
        self.assertEqual(self.client.post('/api/v0/orders/preorder/', {'product': 1}, format='json').status_code, 200)
        self.assertEqual(self.lines(Order.objects.get())[1], [(1, 1, 20000, 0, 20000), (20, 1, 2880, 100, 0)])

    def test_a_marketplaces_order_has_no_gifts(self):
        integration = Integration.objects.create(name='Ozon', code='ozon', source_site=self.site, target_site=self.site,
                                                 enabled=True, uses_api=True, seller=self.seller)
        self.client.post('/api/v0/baskets/')
        basket = Basket.objects.get()
        basket.items.create(product=self.machine, quantity=1)
        order = Order.register(basket, integration=integration, integration_number='1')
        self.assertEqual([item.product_id for item in order.items.all()], [1])


class SetOrderTests(Base):
    """ A set becomes an order line for each of its parts, which together cost what the set does """
    def setUp(self):
        super().setUp()
        patcher = mock.patch.multiple('sewingworld.api.orders', notify_user_order_new_mail=mock.DEFAULT, notify_user_order_new_sms=mock.DEFAULT)
        patcher.start()
        self.addCleanup(patcher.stop)

    def order_set(self, parts, quantity=1, **fields):
        """ Orders the set of (product, quantity in a set) parts, returns (product, price, quantity, total, val_discount) of each line """
        bundle = add_product(10, title='Набор', sites=[self.site], enabled=True, **fields)
        for product, count in parts:
            ProductSet.objects.create(declaration=bundle, constituent=product, quantity=count)
        Product.objects.filter(pk=bundle.pk).update(**{name: fields[name] for name in ('price', 'ws_price') if name in fields})
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': bundle.pk, 'quantity': quantity}, format='json')
        response = self.client.post('/api/v0/orders/')
        self.assertEqual(response.status_code, 200, response.content)
        order = Order.objects.get()
        return order, [(item.product_id, item.product_price, item.quantity, item.total, item.val_discount) for item in order.items.all()]

    def test_repriced_set_charges_each_part_its_price_and_shares_the_discount(self):
        parts = [(add_product(11, price=600), 1), (add_product(12, price=200), 2)]
        order, lines = self.order_set(parts, quantity=2, price=1000, val_discount=100, recalculate_price=True)
        # the part that comes two to a set has a total, and its discount is for the whole line
        self.assertEqual(lines, [(11, 600, 2, 0, 60), (12, 200, 4, 800, 80)])
        self.assertEqual(order.total, 2 * (1000 - 100))
        # the unit prices that bills, mails and receipts show add up to the total
        self.assertEqual([(item.cost, item.price) for item in order.items.all()], [(540, 1080), (180, 720)])

    def test_each_part_costs_a_few_queries(self):
        """
        The parts of a set are read with the basket: a part costs its line, and its set reset once more, for the
        marketplaces' receivers to mark it again
        """
        def checkout_queries(pk, parts):
            bundle = add_product(pk, title='Набор', sites=[self.site], enabled=True, recalculate_price=True)
            for part in range(parts):
                ProductSet.objects.create(declaration=bundle, constituent=add_product(pk + 1 + part))
            basket = self.client.post('/api/v0/baskets/').json()['id']
            self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': bundle.pk}, format='json')
            with CaptureQueriesContext(connection) as context:
                self.assertEqual(self.client.post('/api/v0/orders/').status_code, 200)
            return len(context.captured_queries)

        self.assertLessEqual(checkout_queries(20, 4) - checkout_queries(30, 2), 2 * 2 * LINE_QUERIES)

    def test_part_given_away_with_the_set_keeps_its_zero_price(self):
        bundle = add_product(10, title='Набор', price=600, recalculate_price=True, sites=[self.site], enabled=True)
        ProductSet.objects.create(declaration=bundle, constituent=add_product(11, price=600), quantity=1)
        ProductSet.objects.create(declaration=bundle, constituent=add_product(12, price=200), quantity=1, discount=100)
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': bundle.pk, 'quantity': 1}, format='json')
        self.assertEqual(self.client.post('/api/v0/orders/').status_code, 200)
        order = Order.objects.get()
        self.assertEqual([(item.product_id, item.product_price) for item in order.items.all()], [(11, 600), (12, 0)])
        self.assertEqual(order.total, 600)

    def test_set_discount_takes_no_part_below_zero(self):
        """
        The rest of the rounding that the last part takes would make the part given away cost less than nothing, and a
        receipt can't have such a line: the parts with room take it
        """
        bundle = add_product(10, title='Набор', price=2000, val_discount=501, recalculate_price=True, sites=[self.site], enabled=True)
        ProductSet.objects.create(declaration=bundle, constituent=add_product(11, price=1000), quantity=1)
        ProductSet.objects.create(declaration=bundle, constituent=add_product(12, price=1000), quantity=1)
        ProductSet.objects.create(declaration=bundle, constituent=add_product(13, price=200), quantity=1, discount=100)
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': bundle.pk, 'quantity': 1}, format='json')
        self.assertEqual(self.client.post('/api/v0/orders/').status_code, 200)
        order = Order.objects.get()
        self.assertEqual([(item.product_id, item.product_price, item.val_discount) for item in order.items.all()],
                         [(11, 1000, 251), (12, 1000, 250), (13, 0, 0)])
        self.assertEqual(order.total, 1499)
        positions = [position for item in order.items.all() for position in item.receipt_positions()]
        self.assertTrue(all(price >= 0 for _, price in positions), positions)
        self.assertEqual(sum(quantity * price for quantity, price in positions), 1499)

    def assertReceiptAddsUp(self, order):
        """ The order's receipt has no line below zero, and its lines add up to the order """
        positions = [position for item in order.items.all() for position in item.receipt_positions()]
        self.assertTrue(all(price >= 0 for _, price in positions), positions)
        self.assertEqual(sum(quantity * price for quantity, price in positions), order.total)

    def test_set_with_its_own_price_charges_no_part_below_zero(self):
        """
        The shares of three parts of 1000 in a set of 3002, rounded up, would leave the part given away -1: the part
        with the largest share takes the rest, and the set still costs its price less the discount
        """
        parts = [(add_product(11, price=1000), 1), (add_product(12, price=1000), 1), (add_product(13, price=1000), 1),
                 (add_product(14, price=0), 1)]
        order, lines = self.order_set(parts, price=3002, val_discount=100, recalculate_price=False)
        self.assertEqual([(line[1], line[4]) for line in lines], [(1002, 34), (1000, 33), (1000, 33), (0, 0)])
        self.assertEqual(order.total, 2902)
        self.assertReceiptAddsUp(order)

    def test_set_with_its_own_price_below_its_parts_charges_no_part_below_zero(self):
        # each of seven parts of 1 is 11/7 of the set: rounded, six would cost 12
        order, lines = self.order_set([(add_product(pk, price=1), 1) for pk in range(11, 18)], price=11, recalculate_price=False)
        self.assertEqual([line[1] for line in lines], [5, 1, 1, 1, 1, 1, 1])
        self.assertEqual(order.total, 11)
        self.assertReceiptAddsUp(order)

    def test_set_with_its_own_price_is_split_by_the_parts_prices(self):
        parts = [(add_product(11, price=100), 1), (add_product(12, price=900), 1), (add_product(13, price=900), 1)]
        order, lines = self.order_set(parts, price=1000, recalculate_price=False)
        # the first of the largest takes the rest
        self.assertEqual([line[1] for line in lines], [52, 475, 473])
        self.assertEqual(order.total, 1000)

    def test_set_with_its_own_price_has_its_rest_on_a_line_of_several(self):
        parts = [(add_product(11, price=100), 1), (add_product(12, price=300), 3)]
        order, lines = self.order_set(parts, price=1001, recalculate_price=False)
        # 1001 × 100/1000 rounded down for the first, the rest 901 for the three of the other: their line has the
        # total, which the receipt splits into positions
        self.assertEqual([(line[1], line[2], line[3]) for line in lines], [(100, 1, 0), (Decimal('300.33'), 3, 901)])
        self.assertEqual(order.total, 1001)
        self.assertReceiptAddsUp(order)

    def test_wholesale_set_is_split_by_the_wholesale_prices(self):
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        parts = [(add_product(11, price=600, ws_price=300), 1), (add_product(12, price=100, ws_price=100), 1)]
        order, lines = self.order_set(parts, price=700, ws_price=360, recalculate_price=False)
        self.assertEqual([line[1] for line in lines], [270, 90])
        self.assertEqual(order.total, 360)


class CreateRaceTests(Shop, TransactionTestCase):
    """ The storefront has sent the request to order a basket several times at once """
    serialized_rollback = True  # the current Site from migrations, which an earlier TransactionTestCase flushes

    def setUp(self):
        super().setUp()
        patcher = mock.patch.multiple('sewingworld.api.orders', notify_user_order_new_mail=mock.DEFAULT, notify_user_order_new_sms=mock.DEFAULT)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_basket_ordered_once(self):
        for keyed in (False, True):
            basket = self.client.post('/api/v0/baskets/').json()['id']
            self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 1}, format='json')
            barrier = threading.Barrier(4)
            results = []
            headers = {'Idempotency-Key': str(basket)} if keyed else {}

            def post():
                client = StorefrontClient()
                client.cookies = copy.deepcopy(self.client.cookies)
                barrier.wait()
                try:
                    response = client.post('/api/v0/orders/', headers=headers)
                    results.append((response.status_code, response.json()))
                finally:
                    connection.close()

            threads = [threading.Thread(target=post) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            order = Order.objects.get()
            # Without the key the others find the basket ordered already; with it they get the order it made
            self.assertEqual(sorted(code for code, _ in results), [200] * 4 if keyed else [200, 400, 400, 400])
            self.assertEqual({data['id'] for code, data in results if code == 200}, {order.id})
            self.assertFalse(Basket.objects.exists())
            Order.objects.all().delete()


class PreorderTests(Base):
    def preorder(self, body):
        return self.client.post('/api/v0/orders/preorder/', body, format='json')

    def test_order_for_the_product(self):
        response = self.preorder({'product': 1})
        self.assertEqual(response.status_code, 200)
        order = Order.objects.get()
        self.assertEqual((response.json()['id'], order.comment), (order.id, 'Запрос о поступлении'))
        self.assertEqual([(item.product_id, item.quantity) for item in order.items.all()], [(1, 1)])
        self.assertFalse(Basket.objects.exists())

    def test_basket_of_the_session_stays(self):
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 2}, format='json')
        self.preorder({'product': 1})
        self.assertEqual([item['product']['id'] for item in self.client.get(f'/api/v0/baskets/{basket}/').json()['items']], [2])

    def test_unknown_product(self):
        for body in ({'product': 999}, {'product': 'abc'}, {}):
            with self.subTest(body):
                response = self.preorder(body)
                self.assertEqual(response.status_code, 400)
                self.assertIn('product', response.json())
        self.assertFalse(Order.objects.exists())
        self.assertFalse(Basket.objects.exists())

    def test_product_that_cannot_be_ordered(self):
        add_product(3, sites=[self.site])  # disabled
        add_product(4, enabled=True)  # on sale elsewhere
        add_product(5, price=0, sites=[self.site], enabled=True)
        for product in (3, 4, 5):
            with self.subTest(product):
                response = self.preorder({'product': product})
                self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_ORDERABLE]}))
        self.assertFalse(Order.objects.exists())
        self.assertFalse(Basket.objects.exists())

    def test_wholesale_site_tells_no_dealer_price_of_another_sites_product(self):
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk__in=[1, 2]).update(ws_price=700)
        self.needles.sites.clear()
        self.assertEqual(self.preorder({'product': 2}).status_code, 400)
        response = self.preorder({'product': 1})
        self.assertEqual((response.status_code, response.json()['total']), (200, 700))

    def test_failure_leaves_no_order_or_basket(self):
        with mock.patch.object(Basket, 'delete', side_effect=RuntimeError('Delete failed')):
            self.client.raise_request_exception = False
            response = self.preorder({'product': 1})
        self.assertEqual(response.status_code, 500)
        self.assertFalse(Order.objects.exists())
        self.assertFalse(Basket.objects.exists())
        # nor does it leave the session two baskets, one of which checkout couldn't tell from the other
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 2}, format='json')
        self.assertEqual(self.client.post('/api/v0/orders/').status_code, 200)


class UpdateTests(Base):
    """ The buyer adds their details to an order just placed, see the storefronts' order confirmation page """
    DETAILS = {'name': 'Иван', 'email': 'ivan@example.com', 'address': 'Москва, Тверская, 1', 'comment': 'Позвоните заранее'}

    def setUp(self):
        super().setUp()
        self.publish = mock.patch('sewingworld.notifications.publish').start()
        self.link = mock.patch('sewingworld.api.users.send_email_confirmation').start()
        self.addCleanup(mock.patch.stopall)

    def update(self, order, method='put', **body):
        return getattr(self.client, method)(f'/api/v0/orders/{order.pk}/', body or self.DETAILS, format='json')

    def test_new_order_takes_the_details(self):
        order = self.order()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.update(order)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual({name: response.json()[name] for name in self.DETAILS}, self.DETAILS)
        order.refresh_from_db()
        self.assertEqual({name: getattr(order, name) for name in self.DETAILS}, self.DETAILS)
        # the change is in the order's history, by the buyer
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertEqual(entry.user, self.user)
        self.assertIn('Позвоните заранее', entry.change_message)
        # the typed address is the buyer's to confirm, as before
        self.user.refresh_from_db()
        self.assertEqual((self.user.email, self.user.email_verified), ('ivan@example.com', False))
        self.link.delay.assert_called_once()

    def test_only_the_fields_given(self):
        order = self.order(name='Пётр', comment='Было')
        Order.objects.filter(pk=order.pk).update(manager_comment='Менеджер')
        self.assertEqual(self.update(order, 'patch', comment='Стало').status_code, 200)
        order.refresh_from_db()
        self.assertEqual((order.name, order.comment, order.manager_comment), ('Пётр', 'Стало', 'Менеджер'))

    def test_order_in_work_is_kept(self):
        for status in (Order.STATUS_ACCEPTED, Order.STATUS_COLLECTING, Order.STATUS_DONE, Order.STATUS_CANCELED):
            with self.subTest(status):
                order = self.order(status=status, comment='Было')
                response = self.update(order)
                self.assertEqual((response.status_code, response.json()), (409, {'detail': ORDER_IN_WORK}))
                order.refresh_from_db()
                self.assertEqual((order.name, order.comment), ('', 'Было'))
        self.assertFalse(LogEntry.objects.exists())
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, '')
        self.link.delay.assert_not_called()

    def test_invalid_details(self):
        order = self.order()
        response = self.update(order, email='not an address')
        self.assertEqual((response.status_code, list(response.json())), (400, ['email']))
        order.refresh_from_db()
        self.assertEqual(order.email, '')

    def test_city_and_postcode(self):
        order = self.order()
        response = self.update(order, 'patch', city='Калуга', postcode=' 248000 ')
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertEqual((order.city, order.postcode), ('Калуга', '248000'))
        for postcode in ('24800', '2480001', 'KA1 1AA', '２４８０００'):
            with self.subTest(postcode):
                response = self.update(order, 'patch', postcode=postcode)
                self.assertEqual((response.status_code, response.json()), (400, {'postcode': ['Индекс состоит из 6 цифр']}))

    def test_order_of_another_user(self):
        order = self.order(user=ShopUser.objects.create(phone='+79160000000'))
        for target in (order, SimpleNamespace(pk=999), SimpleNamespace(pk='x'), SimpleNamespace(pk='²')):
            with self.subTest(target.pk):
                self.assertEqual(self.update(target).status_code, 404)
        order.refresh_from_db()
        self.assertEqual(order.comment, '')

    def test_takes_the_lock_of_a_staff_page(self):
        order = self.order()
        manager = ShopUser.objects.create(phone='+79990000001', name='Анна', is_staff=True)
        token = uuid.uuid4()
        Order.objects.filter(pk=order.pk).update(owner=manager, lock_token=token, locked_until=timezone.now() + timezone.timedelta(minutes=3))
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.update(order).status_code, 200)
        order.refresh_from_db()
        self.assertEqual((order.comment, order.owner, order.lock_token), ('Позвоните заранее', None, None))
        notices = [call.args for call in self.publish.call_args_list]
        self.assertTrue(any(data.get('token') == str(token) and 'покупателем' in data.get('message', '')
                            for _, data in notices), notices)


class Assistant(Base):
    """ A store assistant of a store tied to a supplier that has the machine """

    def setUp(self):
        super().setUp()
        self.supplier = Supplier.objects.create(code='м1', code1c='m1', name='Склад магазина', order=1)
        self.store = self.add_store('Ленина, 1', self.supplier)
        self.assistant = ShopUser.objects.create(phone='+79160000010', name='Продавец Мария')
        self.assistant.user_permissions.add(Permission.objects.get(codename='store_assistant'))
        self.store.assistants.add(self.assistant)
        self.assistant_client = token_client(self.assistant)
        Stock.objects.create(product=self.machine, supplier=self.supplier, quantity=3, correction=-1)
        self.date = timezone.localdate() + timezone.timedelta(days=2)

    def add_store(self, address, supplier=None):
        # without Store.save(), which asks the storefront to revalidate its pages
        [store] = Store.objects.bulk_create([Store(city=add_city('Тула'), site=self.site, supplier=supplier, address=address, name='Магазин')])
        return store

    def reserve(self, client=None, **body):
        body = {'product': self.machine.pk, 'quantity': 1, 'name': 'Иван', 'phone': '+7 916 765-43-21', 'date': self.date.isoformat(), **body}
        return (client or self.assistant_client).post('/api/v0/orders/reserve/', body, format='json')


class ReserveTests(Assistant):
    """ A store assistant reserves a product of the store's supplier for a customer """

    def test_reservation_of_a_new_customer(self):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.reserve(quantity=2)
        self.assertEqual(response.status_code, 200, response.content)
        order = Order.objects.get()
        self.assertEqual(response.json()['id'], order.id)
        self.assertEqual(response.json()['status_text'], 'в резерве')
        customer = ShopUser.objects.get(phone='+79167654321')
        self.assertEqual((customer.name, customer.phone_verified, customer.has_usable_password()), ('Иван', False, False))
        self.assertEqual(
            (order.user, order.status, order.site, order.store, order.reserve_supplier, order.delivery, order.name, order.phone,
             order.delivery_handing_date, order.seller),
            (customer, Order.STATUS_RESERVED, self.site, self.store, self.supplier, Order.DELIVERY_SELF, 'Иван', '+79167654321',
             self.date, self.seller))
        self.assertEqual(order.manager_comment, 'Резерв в магазине Тула, Ленина, 1. Продавец: Продавец Мария')
        self.assertEqual([(item.product, item.quantity, item.product_price) for item in order.items.all()], [(self.machine, 2, 20000)])
        # the managers' mail, the staff channel's post, and the customer's SMS that it is ready to pick up
        self.assertEqual(len(callbacks), 3)

    def test_customer_with_an_account(self):
        response = self.reserve(phone=PHONE, name='Другое имя')
        self.assertEqual(response.status_code, 200, response.content)
        order = Order.objects.get()
        self.assertEqual((order.user, order.name), (self.user, 'Другое имя'))
        self.user.refresh_from_db()
        self.assertEqual(self.user.name, 'Покупатель')
        self.assertEqual(response.json()['email'], '')  # nothing of the account
        self.assertNotIn('assistants', response.json()['store'])

    def test_no_more_than_the_supplier_has(self):
        self.assertEqual(self.reserve(quantity=3).json(), {'quantity': ['Недостаточно товара на складе магазина']})
        self.assertEqual(self.reserve().status_code, 200)
        self.assertEqual(self.reserve(quantity=2).status_code, 400)  # taken by the reservation
        self.assertEqual(self.reserve().status_code, 200)
        Order.objects.filter(pk=Order.objects.first().pk).update(status=Order.STATUS_CANCELED)  # cleared by managers
        self.assertEqual(self.reserve().status_code, 200)
        self.assertEqual(self.reserve(product=self.needles.pk).status_code, 400)  # none at the supplier
        self.assertEqual(Order.objects.filter(status=Order.STATUS_RESERVED).count(), 2)

    def test_role_is_needed(self):
        superuser = ShopUser.objects.create(phone='+79160000011', is_staff=True, is_superuser=True)
        self.store.assistants.add(superuser)
        for client in (self.client, token_client(superuser), StorefrontClient()):
            with self.subTest(client=client):
                self.assertEqual(self.reserve(client).status_code, 403)
        self.assertFalse(Order.objects.exists())

    def test_role_through_a_group(self):
        self.assistant.user_permissions.clear()
        group = Group.objects.create(name='Продавцы магазинов')
        group.permissions.add(Permission.objects.get(codename='store_assistant'))
        self.assistant.groups.add(group)
        self.assertEqual(self.reserve().status_code, 200)

    def test_store_with_a_supplier_is_needed(self):
        self.store.assistants.clear()
        self.add_store('Мира, 2').assistants.add(self.assistant)
        self.assertEqual(self.reserve().json(), {'store': ['Ваш магазин не связан со складом']})

    def test_store_of_several(self):
        other = Supplier.objects.create(code='м2', code1c='m2', name='Другой склад', order=2)
        Stock.objects.create(product=self.machine, supplier=other, quantity=1)
        store = self.add_store('Мира, 2', other)
        store.assistants.add(self.assistant)
        self.assertEqual(self.reserve().json(), {'store': ['Укажите магазин']})
        self.assertEqual(self.reserve(store=store.pk).status_code, 200)
        self.assertEqual(Order.objects.get().reserve_supplier, other)
        stranger = self.add_store('Мира, 3', other)
        self.assertEqual(self.reserve(store=stranger.pk).json(), {'store': ['Вы не продавец этого магазина, или он не связан со складом']})

    def test_invalid_requests(self):
        bundle = add_product(3)
        ProductSet.objects.create(declaration=bundle, constituent=self.machine)
        for body, field in (
            ({'product': bundle.pk}, 'product'),
            ({'product': 999}, 'product'),
            ({'quantity': 0}, 'quantity'),
            ({'phone': '+380441234567'}, 'phone'),
            ({'phone': '+77011234567'}, 'phone'),
            ({'name': ''}, 'name'),
            ({'date': (timezone.localdate() - timezone.timedelta(days=1)).isoformat()}, 'date'),
        ):
            with self.subTest(body):
                response = self.reserve(**body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), [field])
        self.assertFalse(Order.objects.exists())

    def availability(self, client=None, product=None):
        return (client or self.assistant_client).get('/api/v0/orders/reserve/', {'product': product or self.machine.pk})

    def test_availability(self):
        response = self.availability()
        self.assertEqual(response.status_code, 200, response.content)
        [row] = response.json()
        self.assertEqual((row['store']['id'], row['store']['address'], row['available']), (self.store.id, 'Ленина, 1', 2))
        self.assertNotIn('assistants', row['store'])
        self.assertNotIn('supplier', row['store'])
        self.reserve()  # taken by the reservation
        self.assertEqual(self.availability().json()[0]['available'], 1)
        self.assertEqual(self.availability(product=self.needles.pk).json()[0]['available'], 0)  # none at the supplier
        Stock.objects.filter(supplier=self.supplier).update(quantity=0)  # less than nothing is nothing
        self.assertEqual(self.availability().json()[0]['available'], 0)

    def test_availability_of_several_stores(self):
        other = Supplier.objects.create(code='м2', code1c='m2', name='Другой склад', order=2)
        Stock.objects.create(product=self.machine, supplier=other, quantity=5)
        self.add_store('Мира, 2', other).assistants.add(self.assistant)
        self.add_store('Мира, 3').assistants.add(self.assistant)  # no supplier
        self.add_store('Мира, 4', other)  # not theirs
        rows = self.availability().json()
        self.assertEqual([(row['store']['address'], row['available']) for row in rows], [('Ленина, 1', 2), ('Мира, 2', 5)])

    def test_availability_needs_the_role(self):
        superuser = ShopUser.objects.create(phone='+79160000011', is_staff=True, is_superuser=True)
        self.store.assistants.add(superuser)
        for client in (self.client, token_client(superuser), StorefrontClient()):
            with self.subTest(client=client):
                self.assertEqual(self.availability(client).status_code, 403)

    def test_availability_of_invalid_products(self):
        bundle = add_product(3)
        ProductSet.objects.create(declaration=bundle, constituent=self.machine)
        for product in (bundle.pk, 999, 'x'):
            with self.subTest(product):
                response = self.availability(product=product)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ['product'])
        self.assertEqual(self.assistant_client.get('/api/v0/orders/reserve/').status_code, 400)

    def test_role_of_the_current_user(self):
        def flag(client):
            return client.get('/api/v0/users/current/').json().get('store_assistant')

        self.assertIs(flag(signed_in(self.assistant)), True)
        self.assertIs(flag(self.client), False)  # a customer
        superuser = ShopUser.objects.create(phone='+79160000011', is_staff=True, is_superuser=True)
        self.store.assistants.add(superuser)
        self.assertIs(flag(signed_in(superuser)), False)  # the permission has to be given
        self.assertIsNone(flag(StorefrontClient()))  # anonymous
        Store.objects.filter(pk=self.store.pk).update(supplier=None)  # nothing to reserve from
        self.assertIs(flag(signed_in(self.assistant)), False)


class ReservationsTests(Assistant):
    """ A store assistant lists the orders reserved at their stores and closes them """

    def setUp(self):
        super().setUp()
        self.publish = mock.patch('sewingworld.notifications.publish').start()
        self.addCleanup(mock.patch.stopall)
        ShopUser.objects.create(phone='000')  # the system user of automatic changes

    def reserved(self, store=None, date=None, **fields):
        """ An order reserved at the store, collected on the date, of a machine at a discount """
        store = store or self.store
        fields.setdefault('status', Order.STATUS_RESERVED)
        order = self.order(store=store, reserve_supplier=store.supplier, delivery=Order.DELIVERY_SELF, name='Иван',
                           phone='+79167654321', delivery_handing_date=date or self.date, **fields)
        order.items.create(product=self.machine, product_price=20000, val_discount=1000, quantity=2)
        return order

    def reservations(self, client=None):
        return (client or self.assistant_client).get('/api/v0/orders/reservations/')

    def close(self, order, status='done', client=None):
        return (client or self.assistant_client).post(f'/api/v0/orders/{order if isinstance(order, (int, str)) else order.pk}/reservation/',
                                                      {'status': status}, format='json')

    def test_reservations_of_own_stores_by_date(self):
        other = Supplier.objects.create(code='м2', code1c='m2', name='Другой склад', order=2)
        second = self.add_store('Мира, 2', other)
        second.assistants.add(self.assistant)
        self.add_store('Мира, 3').assistants.add(self.assistant)  # no supplier
        stranger = self.add_store('Мира, 4', other)
        later = self.reserved(date=self.date + timezone.timedelta(days=1))
        sooner = self.reserved()
        self.reserved(store=stranger)  # not theirs
        self.reserved(status=Order.STATUS_CANCELED)  # closed
        self.order(store=self.store, status=Order.STATUS_NEW)  # a pickup order, not a reservation
        response = self.reservations()
        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()
        self.assertEqual([(row['store']['address'], [order['id'] for order in row['orders']]) for row in rows],
                         [('Ленина, 1', [sooner.pk, later.pk]), ('Мира, 2', [])])
        self.assertNotIn('assistants', rows[0]['store'])
        order = rows[0]['orders'][0]
        self.assertEqual(
            {key: order[key] for key in ('name', 'phone', 'total', 'delivery_handing_date')},
            {'name': 'Иван', 'phone': '+79167654321', 'total': 38000, 'delivery_handing_date': self.date.isoformat()})
        self.assertIn('created', order)
        self.assertEqual(order['items'], [{
            'product': {'id': self.machine.pk, 'code': self.machine.code, 'title': 'Janome 1225s'},
            'product_price': 20000, 'quantity': 2, 'discount': 1000, 'discount_text': '1000 руб.', 'price': 38000,
        }])

    def test_queries_do_not_grow_with_the_reservations(self):
        self.reserved()
        few = count_queries(self.reservations)
        for _ in range(3):
            self.reserved()
        self.assertEqual(count_queries(self.reservations), few)

    def test_role_is_needed(self):
        order = self.reserved()
        superuser = ShopUser.objects.create(phone='+79160000011', is_staff=True, is_superuser=True)
        self.store.assistants.add(superuser)
        for client in (self.client, token_client(superuser), StorefrontClient()):
            with self.subTest(client=client):
                self.assertIn(self.reservations(client).status_code, (401, 403))
                self.assertIn(self.close(order, client=client).status_code, (401, 403))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_RESERVED)

    def test_done(self):
        order = self.reserved(alert=f'{RESERVATION_EXPIRED_ALERT}\nПозвонить', manager_comment='Резерв в магазине')
        with self.captureOnCommitCallbacks(execute=False):
            response = self.close(order)
        self.assertEqual(response.status_code, 204, response.content)
        order.refresh_from_db()
        self.assertEqual((order.status, order.alert), (Order.STATUS_DONE, 'Позвонить'))
        self.assertEqual(order.manager_comment, 'Резерв в магазине\nРезерв выдан покупателю в магазине. Продавец: Продавец Мария')
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertEqual(entry.user, self.assistant)
        self.assertIn('завершён', entry.change_message)
        self.assertEqual(self.reservations().json()[0]['orders'], [])

    def test_canceled_frees_the_stock(self):
        order = self.reserved()
        self.assertEqual(self.availability().json()[0]['available'], 0)  # the stock, 3 - 1, less the 2 reserved
        self.assertEqual(self.close(order, 'canceled').status_code, 204)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_CANCELED)
        self.assertEqual(order.manager_comment, 'Резерв отменён в магазине. Продавец: Продавец Мария')
        self.assertEqual(self.availability().json()[0]['available'], 2)

    def availability(self):
        return self.assistant_client.get('/api/v0/orders/reserve/', {'product': self.machine.pk})

    def test_closed_once(self):
        order = self.reserved()
        self.assertEqual(self.close(order).status_code, 204)
        response = self.close(order, 'canceled')
        self.assertEqual((response.status_code, response.json()), (400, {'detail': RESERVATION_CLOSED}))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_DONE)

    def test_outcome_is_needed(self):
        order = self.reserved()
        for status in ('', 'finished', None):
            with self.subTest(status):
                response = self.close(order, status)
                self.assertEqual((response.status_code, response.json()), (400, {'detail': RESERVATION_OUTCOME}))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_RESERVED)

    def test_only_reservations_of_own_stores(self):
        stranger = self.add_store('Мира, 4', self.supplier)
        for order in (self.reserved(store=stranger), self.order(status=Order.STATUS_RESERVED), 999, 'x', '²'):
            with self.subTest(order):
                self.assertEqual(self.close(order).status_code, 404)
        self.assertFalse(Order.objects.exclude(status=Order.STATUS_RESERVED).exists())

    def test_takes_the_lock_of_a_staff_page(self):
        order = self.reserved()
        manager = ShopUser.objects.create(phone='+79990000001', name='Анна', is_staff=True)
        token = uuid.uuid4()
        Order.objects.filter(pk=order.pk).update(owner=manager, lock_token=token, locked_until=timezone.now() + timezone.timedelta(minutes=3))
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.close(order).status_code, 204)
        order.refresh_from_db()
        self.assertEqual((order.status, order.owner, order.lock_token), (Order.STATUS_DONE, None, None))
        notices = [call.args for call in self.publish.call_args_list]
        self.assertTrue(any(data.get('token') == str(token) and 'продавцом Продавец Мария' in data.get('message', '')
                            for _, data in notices), notices)


class ExpiredReservationTests(Base):
    """ The nightly alert on reservations whose collection date has passed """

    def setUp(self):
        super().setUp()
        self.delay = mock.patch('shop.tasks.workflow.update_order.delay').start()
        self.addCleanup(mock.patch.stopall)

    def reserved(self, days, **fields):
        fields.setdefault('status', Order.STATUS_RESERVED)
        return self.order(delivery_handing_date=timezone.localdate() + timezone.timedelta(days=days), **fields)

    def test_alerts_missed_dates_once(self):
        missed = self.reserved(-1)
        other_alert = self.reserved(-3, alert='Позвонить')
        self.reserved(-1, alert=f'Позвонить\n{RESERVATION_EXPIRED_ALERT}')  # alerted already
        self.reserved(0)  # collected today
        self.reserved(-1, status=Order.STATUS_DONE)
        self.order(status=Order.STATUS_RESERVED)  # no date
        self.assertEqual(alert_expired_reservations(), 2)
        self.assertCountEqual([call.args for call in self.delay.call_args_list], [
            (missed.pk, {'alert': RESERVATION_EXPIRED_ALERT}),
            (other_alert.pk, {'alert': f'{RESERVATION_EXPIRED_ALERT}\nПозвонить'}),
        ])

    def test_alert_fits_the_field(self):
        order = self.reserved(-1, alert='x' * 255)
        alert_expired_reservations()
        [call] = self.delay.call_args_list
        self.assertEqual(call.args, (order.pk, {'alert': f'{RESERVATION_EXPIRED_ALERT}\n{"x" * 255}'[:255]}))


class PayTests(Base):
    def setUp(self):
        super().setUp()
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='shop-account', yookassa_key='shop-key')
        patcher = mock.patch('integrations.yookassa.payments.Payment')
        self.payment = patcher.start()
        self.addCleanup(patcher.stop)
        self.payment.create.return_value.confirmation.confirmation_url = 'https://yookassa.test/pay'
        patcher = mock.patch.multiple(Configuration, account_id=None, secret_key=None)  # set by the view
        patcher.start()
        self.addCleanup(patcher.stop)
        self.unpaid = self.order(payment=Order.PAYMENT_CARD, status=Order.STATUS_COLLECTED, delivery_price=500)
        self.unpaid.items.create(product=self.machine, product_price=20000)

    def pay(self, order, **body):
        return self.client.post(f'/api/v0/orders/{order.id}/pay/', body, format='json')

    def test_payment_link(self):
        response = self.pay(self.unpaid, return_url=f'https://{self.site.domain}/thanks/')
        self.assertEqual(response.json(), {'location': 'https://yookassa.test/pay'})
        details = self.payment.create.call_args.args[0]
        self.assertEqual(details['amount'], {'value': '20500.00', 'currency': 'RUB'})
        self.assertEqual([item['amount']['value'] for item in details['receipt']['items']], ['20000.00', '500.00'])
        self.assertEqual(details['confirmation']['return_url'], f'https://{self.site.domain}/thanks/')
        self.assertEqual(details['metadata'], {'order_id': self.unpaid.id, 'user_id': self.user.id})
        self.assertEqual((Configuration.account_id, Configuration.secret_key), ('shop-account', 'shop-key'))

    def test_returns_to_the_order_by_default(self):
        self.pay(self.unpaid)
        details = self.payment.create.call_args.args[0]
        self.assertEqual(details['confirmation']['return_url'], f'https://example.com/user/orders/{self.unpaid.id}/')

    def test_order_of_another_user(self):
        order = self.order(user=ShopUser.objects.create(phone='+79160000000'))
        self.assertEqual(self.pay(order).status_code, 404)
        self.payment.create.assert_not_called()

    def test_refused_payment(self):
        # YooKassa's description is for developers, the buyer is told the payment failed
        self.payment.create.side_effect = BadRequestError({
            'type': 'error', 'code': 'invalid_request', 'description': 'Receipt is missing or illegal'})
        with self.assertLogs('yookassa', 'WARNING') as logs:
            response = self.pay(self.unpaid)
        self.assertEqual((response.status_code, response.json()), (502, {'detail': PAYMENT_FAILED}))
        self.assertIn('Receipt is missing or illegal', logs.output[0])


class PayableTests(Base):
    """ The storefronts show the pay button by `payable` and orders/unpaid/, pay/ answers by the same rule """

    def setUp(self):
        super().setUp()
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='shop-account', yookassa_key='shop-key')
        self.payment = self.enterContext(mock.patch('integrations.yookassa.payments.Payment'))
        self.payment.create.return_value.confirmation.confirmation_url = 'https://yookassa.test/pay'
        self.enterContext(mock.patch.multiple(Configuration, account_id=None, secret_key=None))

    def collected(self, **fields):
        order = self.order(**{'payment': Order.PAYMENT_CARD, 'status': Order.STATUS_COLLECTED, **fields})
        order.items.create(product=self.machine, product_price=20000)
        return order

    def faulty(self, **line):
        """ A collected order with another line whose receipt YooKassa wouldn't take """
        order = self.collected()
        order.items.create(product=self.needles, **line)
        return order

    def unpaid(self):
        return self.client.post('/api/v0/orders/unpaid/').json()['id']

    def test_one_rule(self):
        cases = {
            'card': (self.collected(), True),
            'credit': (self.collected(payment=Order.PAYMENT_CREDIT), True),
            'bank transfer': (self.collected(payment=Order.PAYMENT_TRANSFER), True),  # the bill, or by card
            'paid': (self.collected(paid=True), False),
            'cash on delivery': (self.collected(payment=Order.PAYMENT_COD), False),
            'not collected': (self.collected(status=Order.STATUS_NEW), False),
            'without a seller': (self.collected(seller=None), False),
            'nothing to pay': (self.order(payment=Order.PAYMENT_CARD, status=Order.STATUS_COLLECTED), False),
            # staff correct these first: YooKassa takes no position below zero, nor positions that don't add up
            'line below zero': (self.faulty(product_price=-1), False),
            'line without a quantity': (self.faulty(product_price=300, quantity=0, total=300), False),
            'delivery below zero': (self.collected(delivery_price=-100), False),
        }
        logged = {'without a seller', 'line below zero', 'line without a quantity', 'delivery below zero'}
        listed = {order['id']: order['payable'] for order in self.client.get('/api/v0/orders/').json()['results']}
        for name, (order, payable) in cases.items():
            with self.subTest(name):
                self.assertIs(listed[order.id], payable)
                self.assertIs(self.client.get(f'/api/v0/orders/{order.id}/').json()['payable'], payable)
                if name in logged:
                    with self.assertLogs('yookassa', 'ERROR'):
                        status = self.client.post(f'/api/v0/orders/{order.id}/pay/', {}, format='json').status_code
                else:
                    status = self.client.post(f'/api/v0/orders/{order.id}/pay/', {}, format='json').status_code
                self.assertEqual(status, 200 if payable else 409)

    def test_unpaid_is_the_latest_payable_order(self):
        self.assertIsNone(self.unpaid())
        transfer = self.collected(payment=Order.PAYMENT_TRANSFER)
        self.assertEqual(self.unpaid(), transfer.id)
        card = self.collected()
        self.collected(paid=True)
        self.collected(status=Order.STATUS_NEW)
        self.collected(payment=Order.PAYMENT_COD)
        self.collected(seller=None)
        self.order(payment=Order.PAYMENT_CARD, status=Order.STATUS_COLLECTED)  # nothing to pay
        self.faulty(product_price=-1)
        self.collected(delivery_price=-100)
        self.collected(user=ShopUser.objects.create(phone='+79160000000'))
        self.assertEqual(self.unpaid(), card.id)


class BillTests(Base):
    def bill(self, order, client=None):
        return (client or self.client).get(f'/api/v0/orders/{order.id}/bill/')

    def test_bill_of_own_transfer_order(self):
        order = self.order(payment=Order.PAYMENT_TRANSFER, name='Покупатель')
        order.items.create(product=self.needles, product_price=300, quantity=2)
        response = self.bill(order)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/html; charset=utf-8')
        html = response.content.decode()
        self.assertIn(f'Счет №{order.id}', html)
        self.assertIn('ООО Продавец', html)
        self.assertIn('Иглы', html)
        # the API host serves no static files: the images are inside
        self.assertEqual(html.count('src="data:image/'), 3)
        self.assertNotIn('/static/', html)

    def test_no_bill_of_other_orders(self):
        other = ShopUser.objects.create(phone='+79160000000')
        self.assertEqual(self.bill(self.order(payment=Order.PAYMENT_CARD)).status_code, 404)
        self.assertEqual(self.bill(self.order(payment=Order.PAYMENT_TRANSFER, user=other)).status_code, 404)
        self.assertEqual(self.bill(self.order(payment=Order.PAYMENT_TRANSFER), StorefrontClient()).status_code, 403)


class LastAndUnpaidTests(Base):
    def post(self, action):
        return self.client.post(f'/api/v0/orders/{action}/').json()

    def test_last_order_in_work(self):
        self.assertEqual(self.post('last'), {'id': None})
        in_work = self.order()
        for status in (Order.STATUS_DONE, Order.STATUS_FINISHED, Order.STATUS_CANCELED):
            self.order(status=status)
        self.order(user=ShopUser.objects.create(phone='+79160000000'))
        self.assertEqual(self.post('last'), {'id': in_work.id})

    def test_unpaid_collected_order(self):
        """ The latest order that can be paid online, see PayableTests """
        SiteProfile.objects.filter(site=self.site).update(yookassa_id='shop-account', yookassa_key='shop-key')
        self.assertEqual(self.post('unpaid'), {'id': None})
        unpaid = self.order(status=Order.STATUS_COLLECTED, payment=Order.PAYMENT_CARD)
        unpaid.items.create(product=self.machine, product_price=20000)
        self.order(status=Order.STATUS_COLLECTED, payment=Order.PAYMENT_CARD, paid=True)
        self.order(status=Order.STATUS_COLLECTED, payment=Order.PAYMENT_CASH)
        self.order(status=Order.STATUS_ACCEPTED, payment=Order.PAYMENT_TRANSFER)
        self.assertEqual(self.post('unpaid'), {'id': unpaid.id})


class WarrantyCardTests(Base):
    def test_card_of_a_product_sold(self):
        self.order().items.create(product=self.machine, product_price=20000, serial_number='SN123')
        response = StorefrontClient().get('/api/v0/warrantycard/%20SN123%20/')
        self.assertEqual(response.status_code, 200)
        html = response.json()['html']
        for text in ('SN123', 'Janome 1225s', 'ООО Продавец'):
            self.assertIn(text, html)

    def test_card_names_the_default_seller_when_the_order_has_none(self):
        other = Contractor.objects.create(code='other', name='ООО Другой', inn='7700000001')
        Contractor.objects.filter(pk=self.seller.pk).update(inn='7700000002')
        self.order(seller=other).items.create(product=self.machine, product_price=20000, serial_number='OWN')
        self.order(seller=None).items.create(product=self.machine, product_price=20000, serial_number='NONE')
        family = add_product(3, title='Family 1', price=10000,
                             manufacturer=Manufacturer.objects.create(code='Family', name='Family'))
        self.order(seller=None).items.create(product=family, product_price=10000, serial_number='FAMILY')
        own = StorefrontClient().get('/api/v0/warrantycard/OWN/').json()['html']
        self.assertIn('ООО Другой, ИНН&nbsp;7700000001', own)
        self.assertNotIn('ООО Продавец', own)
        self.assertIn('ООО Продавец, ИНН&nbsp;7700000002', StorefrontClient().get('/api/v0/warrantycard/NONE/').json()['html'])
        html = StorefrontClient().get('/api/v0/warrantycard/FAMILY/').json()['html']
        self.assertIn('ООО Продавец<br>\nИНН 7700000002<br>', html)

    def test_video_qr_code_is_part_of_the_card(self):
        # the customer's browser prints the card, and could not load it from the API without a storefront key
        self.order().items.create(product=self.machine, product_price=20000, serial_number='SN123')
        # after the item, which saves its product
        Product.objects.filter(pk=self.machine.pk).update(video_url='https://video.test/1')
        html = StorefrontClient().get('/api/v0/warrantycard/SN123/').json()['html']
        match = re.search(r'<img src="data:image/svg\+xml;base64,([^"]+)"', html)
        self.assertIsNotNone(match)
        svg = b64decode(match[1]).decode()
        self.assertTrue(svg.startswith('<svg'))
        self.assertEqual(svg, self.machine.video_qr_svg())
        self.assertNotIn('/api/v0/', html)

    def test_serial_number_in_any_case(self):
        self.order().items.create(product=self.machine, product_price=20000, serial_number='SN123ab')
        self.assertEqual(StorefrontClient().get('/api/v0/warrantycard/sn123AB/').status_code, 200)

    def test_unknown_serial_number(self):
        response = StorefrontClient().get('/api/v0/warrantycard/SN404/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('code', response.json())


class SerialTests(Base):
    def register(self, number, client=None):
        return (client or self.client).post('/api/v0/serials/', {'number': number}, format='json')

    def test_serial_of_own_order_is_approved(self):
        order = self.order()
        order.items.create(product=self.machine, product_price=20000, serial_number='SN1')
        response = self.register('sn1')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {
            'number': 'sn1', 'purchase_date': str(timezone.localdate(order.created)), 'product': 1, 'order': order.id, 'approved': True,
        })

    def test_unknown_serial_waits_for_a_check(self):
        self.assertEqual(self.register('SN2').json(), {'number': 'SN2', 'purchase_date': None, 'product': None, 'order': None, 'approved': False})

    def test_own_serials(self):
        Serial.objects.create(number='SN3', user=ShopUser.objects.create(phone='+79160000000'))
        self.register('SN4')
        self.assertEqual([serial['number'] for serial in self.client.get('/api/v0/serials/').json()], ['SN4'])

    def test_blank(self):
        self.assertEqual(self.register('  ').status_code, 400)
        self.assertFalse(Serial.objects.exists())

    def test_cannot_be_changed_or_deleted(self):
        self.register('SN5')
        serial = Serial.objects.get()
        self.assertEqual(self.client.put(f'/api/v0/serials/{serial.id}/', {'number': 'SN6'}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(f'/api/v0/serials/{serial.id}/').status_code, 405)
        self.assertEqual(Serial.objects.get().number, 'SN5')

    def test_anonymous(self):
        self.assertEqual(self.register('SN7', client=StorefrontClient()).status_code, 403)

    def test_registered_once(self):
        self.register('SN8')
        other = signed_in(ShopUser.objects.create(phone='+79160000000'))
        for number in ('SN8', ' sn8 '):
            with self.subTest(number=number):
                self.assertEqual(self.register(number, client=other).status_code, 400)
        self.assertEqual(Serial.objects.get().user, self.user)

    def fbo_sale(self, number, **integration):
        """ A machine with the serial number sent to a marketplace's warehouse, as staff record it, which sold it there """
        fbo_site = Site.objects.get_or_create(domain='ozon-fbo', defaults={'name': 'Ozon FBO'})[0]
        integration = Integration.objects.create(name='Ozon FBO', code=f'fbo_{number.lower()}', source_site=fbo_site,
                                                 target_site=self.site, enabled=True, **{'manual_orders': True, 'uses_fbo': True, **integration})
        seller = ShopUser.objects.get_or_create(phone='+74950000000')[0]
        order = Order.objects.create(user=seller, name='Озон FBO', site=fbo_site, integration=integration, status=Order.STATUS_WAITING)
        order.items.create(product=self.machine, product_price=20000, serial_number=number)
        return order

    def test_an_fbo_sale_is_copied_to_the_customer_once(self):
        sale = self.fbo_sale('FBO1')
        with mock.patch('shop.models.serial.current_app.send_task') as send_task:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.register(' FBO1 ')
            self.assertEqual(response.status_code, 201)
            self.assertEqual(self.register('fbo1').status_code, 400)
        copy = Order.objects.get(user=self.user)
        self.assertEqual((copy.status, copy.items.get().serial_number), (Order.STATUS_DONE, 'FBO1'))
        self.assertEqual((copy.site, copy.integration, copy.created), (sale.site, None, sale.created))  # the customer's own order
        self.assertEqual((Serial.objects.get().number, Serial.objects.get().order, Serial.objects.get().approved), ('FBO1', copy, True))  # stripped
        send_task.assert_called_once_with('shop.tasks.update_order', (sale.pk, {}),
                                          {'append': {'manager_comment': f'Товар с серийным номером FBO1 перенесён в заказ №{copy.pk}'}})

    def test_only_an_integration_that_uses_fbo_hands_its_sales_over(self):
        """ Not an order named so, nor one of another integration whose orders staff add """
        named = self.fbo_sale('FBO3', uses_fbo=False)
        Order.objects.filter(pk=named.pk).update(integration=None)
        self.fbo_sale('FBO4', uses_fbo=False)
        for number, sale in (('FBO3', named), ('FBO4', Order.objects.get(item__serial_number='FBO4'))):
            with self.subTest(number):
                with mock.patch('shop.models.serial.current_app.send_task') as send_task, self.captureOnCommitCallbacks(execute=True):
                    self.assertEqual(self.register(number).status_code, 201)
                send_task.assert_not_called()
                serial = Serial.objects.get(number=number)
                self.assertEqual((serial.order, serial.approved), (sale, False))  # staff check it
        self.assertFalse(Order.objects.filter(user=self.user).exists())

    def test_a_submit_that_loses_the_race_leaves_no_copy_of_the_order(self):
        self.fbo_sale('FBO2')
        card = Serial._card.__func__

        def racing(cls, sn, user, item):
            made = card(cls, sn, user, item)
            Serial.objects.create(number=sn, user=user)  # the other submit, saved first
            return made

        with mock.patch.object(Serial, '_card', classmethod(racing)), \
                mock.patch('shop.models.serial.current_app.send_task') as send_task, \
                self.captureOnCommitCallbacks(execute=True):
            self.assertIsNone(Serial.register('FBO2', self.user))
        self.assertFalse(Order.objects.filter(user=self.user).exists())
        send_task.assert_not_called()

    def test_a_submit_racing_in_another_case_makes_no_second_card(self):
        card = Serial._card.__func__

        def racing(cls, sn, user, item):
            Serial.objects.create(number=sn.lower(), user=user)  # the other submit, saved first
            return card(cls, sn, user, item)

        with mock.patch.object(Serial, '_card', classmethod(racing)):
            self.assertIsNone(Serial.register('SN9', self.user))  # refused by the index, as register()'s check would
        Serial.objects.create(number='sn9', user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Serial.objects.create(number='SN9', user=self.user)


class SerialCaseMigrationTests(Shop, TestCase):
    """ The cards registered twice in different cases, which shop's migration 0301 removes before its index """
    migration = import_module('shop.migrations.0301_serial_number_upper_unique')

    def setUp(self):
        super().setUp()
        with connection.cursor() as cursor:  # as before the migration; the test's transaction puts it back
            cursor.execute(f'DROP INDEX {self.migration.INDEX}')
        self.other = ShopUser.objects.create(phone='+79160000000')

    def migrate(self):
        self.migration.remove_case_repeats(apps, SimpleNamespace(connection=connection))

    def test_one_card_of_a_customers_number_is_kept_with_the_others_comments(self):
        order = self.order()
        Serial.objects.create(number='zhv1', user=self.user, comment='Проверен по чеку')
        kept = Serial.objects.create(number='ZHV1', user=self.user, order=order, product=self.machine, approved=True)
        Serial.objects.create(number='Zhv1', user=self.user, comment='Звонили')
        Serial.objects.create(number='SN1', user=self.other)
        Serial.objects.create(number='sn2', user=self.user)
        self.migrate()
        self.assertEqual(sorted(Serial.objects.values_list('number', flat=True)), ['SN1', 'ZHV1', 'sn2'])
        self.assertEqual(Serial.objects.get(number='ZHV1').pk, kept.pk)
        self.assertEqual(Serial.objects.get(number='ZHV1').comment, 'Проверен по чеку\nЗвонили')

    def test_the_oldest_card_is_kept_of_cards_alike(self):
        oldest = Serial.objects.create(number='Zнv2', user=self.user)
        Serial.objects.create(number='ZНV2', user=self.user)
        self.migrate()
        self.assertEqual(list(Serial.objects.values_list('pk', flat=True)), [oldest.pk])

    def test_a_number_of_different_customers_changes_nothing(self):
        Serial.objects.create(number='abc3', user=self.user)
        Serial.objects.create(number='ABC3', user=self.other)
        Serial.objects.create(number='def4', user=self.user)
        Serial.objects.create(number='DEF4', user=self.user)
        with self.assertRaisesMessage(RuntimeError, '1 warranty card numbers are registered by different customers'):
            self.migrate()
        self.assertEqual(Serial.objects.count(), 4)
