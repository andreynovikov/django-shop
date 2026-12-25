"""
Baskets, favorites and comparisons. See settings.py on how to run.
"""
import copy
import threading

from datetime import timedelta

from django.conf import settings
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from sewingworld.api.shopping import PRODUCT_NOT_ORDERABLE
from sewingworld.models import SiteProfile
from sewingworld.serializers.shopping import PRODUCT_NOT_FOUND
from shop.models import Basket, BasketItem, Favorites, Product, ProductKind, ProductPrice, ProductRelation, ProductSet, ShopUser
from shop.tasks.workflow import remove_outdated_baskets

from .clients import StorefrontClient, add_storefront_key, count_queries, signed_in
from .fixtures import add_product


class Base(TestCase):
    def setUp(self):
        add_storefront_key()
        self.site = Site.objects.get_current()
        add_product(1, price=1000, sites=[self.site], enabled=True)
        add_product(2, price=300, sites=[self.site], enabled=True)
        self.client = StorefrontClient()


class BasketTests(Base):
    def setUp(self):
        super().setUp()
        response = self.client.post('/api/v0/baskets/')
        self.assertEqual(response.status_code, 201)
        self.basket = response.json()['id']

    def post(self, action, client=None, **body):
        return (client or self.client).post(f'/api/v0/baskets/{self.basket}/{action}/', body, format='json')

    def items(self):
        """ Quantities by product, None when the basket is gone """
        response = self.client.get(f'/api/v0/baskets/{self.basket}/')
        if response.status_code == 404:
            return None
        return {item['product']['id']: item['quantity'] for item in response.json()['items']}

    def test_one_basket_per_session(self):
        self.assertEqual(self.client.post('/api/v0/baskets/').json()['id'], self.basket)
        self.assertEqual([basket['id'] for basket in self.client.get('/api/v0/baskets/').json()], [self.basket])
        self.assertNotEqual(StorefrontClient().post('/api/v0/baskets/').json()['id'], self.basket)

    def test_phone_is_not_the_visitors(self):
        """ The phone gave the discount of its account """
        response = self.client.post('/api/v0/baskets/', {'phone': '+79161234567'}, format='json')
        self.assertEqual((response.status_code, response.json()['phone']), (201, ''))
        basket = Basket.objects.get()
        self.assertEqual((basket.id, basket.phone), (self.basket, ''))

    def test_no_discount_of_the_account_with_the_baskets_phone(self):
        ShopUser.objects.create(phone='+79161234567', discount=10)
        Basket.objects.filter(pk=self.basket).update(phone='+79161234567')
        self.post('add', product=1)
        [item] = self.client.get(f'/api/v0/baskets/{self.basket}/').json()['items']
        self.assertEqual((item['discount'], item['cost']), (0, 1000))

    def test_discount_of_the_signed_in_customer(self):
        client = signed_in(ShopUser.objects.create(phone='+79161234567', discount=10))
        basket = client.post('/api/v0/baskets/').json()['id']
        client.post(f'/api/v0/baskets/{basket}/add/', {'product': 1}, format='json')
        [item] = client.get(f'/api/v0/baskets/{basket}/').json()['items']
        self.assertEqual((item['discount'], item['cost']), (100, 900))

    def test_add(self):
        self.assertEqual(self.post('add', product=1, quantity=2).status_code, 204)
        self.post('add', product=1)
        self.post('add', product=2)
        self.assertEqual(self.items(), {1: 3, 2: 1})

    def test_totals(self):
        self.post('add', product=1, quantity=2)
        self.post('add', product=2)
        data = self.client.get(f'/api/v0/baskets/{self.basket}/').json()
        self.assertEqual((data['total'], data['quantity']), (2300, 3))
        self.assertEqual([(item['cost'], item['price']) for item in data['items']], [(1000, 2000), (300, 300)])

    def test_prices_of_the_site(self):
        ProductPrice.objects.bulk_create([ProductPrice(product_id=1, site=self.site, price=900, cur_price=900, pct_discount=10)])
        self.post('add', product=1, quantity=2)
        data = self.client.get(f'/api/v0/baskets/{self.basket}/').json()
        [item] = data['items']
        self.assertEqual((item['product']['price'], item['product']['cost'], item['cost'], item['price']), (900, 810, 810, 1620))
        self.assertEqual((item['discount'], item['discount_text'], data['total']), (90, '10%', 1620))

    def test_discount_text_of_the_site_discount(self):
        Product.objects.filter(pk=1).update(val_discount=500)
        ProductPrice.objects.bulk_create([ProductPrice(product_id=1, site=self.site, price=1000, cur_price=1000, val_discount=300)])
        self.post('add', product=1)
        [item] = self.client.get(f'/api/v0/baskets/{self.basket}/').json()['items']
        self.assertEqual((item['discount'], item['discount_text']), (300, '300 руб.'))

    def test_stock_of_the_items_up_to_ten(self):
        Product.objects.filter(pk=1).update(num=37)
        self.post('add', product=1)
        self.post('add', product=2)
        data = self.client.get(f'/api/v0/baskets/{self.basket}/').json()
        self.assertEqual([item['product']['instock'] for item in data['items']], [10, 5])

    def test_stock_of_a_set_holding_several_of_a_part(self):
        # none, the last one or plenty, see public_stock()
        add_product(3, price=5000, num=7, sites=[self.site], enabled=True)
        ProductSet.objects.create(declaration_id=3, constituent_id=2, quantity=10)
        self.post('add', product=3)
        for num, shown in ((7, 10), (1, 1), (0, 0)):
            Product.objects.filter(pk=3).update(num=num)
            [item] = self.client.get(f'/api/v0/baskets/{self.basket}/').json()['items']
            self.assertEqual(item['product']['instock'], shown, num)

    def test_queries_do_not_grow_with_the_items(self):
        def queries():
            return count_queries(lambda: self.client.get('/api/v0/baskets/'), lambda: self.client.get(f'/api/v0/baskets/{self.basket}/'))

        self.post('add', product=1)
        few = queries()
        for pk in range(10, 15):
            add_product(pk, sites=[self.site], enabled=True)
            self.post('add', product=pk)
        ProductPrice.objects.bulk_create(ProductPrice(product_id=pk, site=self.site, price=900, cur_price=900) for pk in (1, 10))
        self.assertEqual(queries(), few)

    def gifts(self):
        """ The gifts of the basket's items, (gift, quantity) by product """
        data = self.client.get(f'/api/v0/baskets/{self.basket}/').json()
        return {item['product']['id']: [(gift['product']['id'], gift['quantity']) for gift in item['gifts']] for item in data['items']}

    def give(self, product, *gifts, kind=ProductRelation.KIND_GIFT):
        ProductRelation.objects.bulk_create(ProductRelation(parent_product_id=product, child_product_id=gift, kind=kind) for gift in gifts)

    def test_gifts_follow_the_quantity_of_their_product(self):
        add_product(3, price=2880, sites=[self.site], enabled=True)
        self.give(1, 3)
        self.post('add', product=1, quantity=2)
        self.post('add', product=2)
        self.assertEqual(self.gifts(), {1: [(3, 2)], 2: []})
        self.post('update', product=1, quantity=5)
        self.assertEqual(self.gifts(), {1: [(3, 5)], 2: []})
        # they are apart from what the customer pays for
        data = self.client.get(f'/api/v0/baskets/{self.basket}/').json()
        self.assertEqual((data['total'], data['quantity'], len(data['items'])), (5300, 6, 2))
        self.assertEqual(data['items'][0]['gifts'][0]['product']['price'], 2880)
        self.post('remove', product=1)
        self.assertEqual(self.gifts(), {2: []})

    def test_only_what_the_site_gives(self):
        other = Site.objects.create(domain='other.test', name='other')
        add_product(3, title='Б', sites=[self.site], enabled=True, num=0)  # promised in stock or not
        add_product(4, title='А', sites=[self.site], enabled=True)
        add_product(5, sites=[self.site], enabled=False)
        add_product(6, sites=[other], enabled=True)
        add_product(7, sites=[self.site], enabled=True)
        self.give(1, 3, 4, 4, 5, 6)
        self.give(1, 7, kind=ProductRelation.KIND_ACCESSORY)
        self.give(7, 2)  # which nobody buys
        self.post('add', product=1)
        self.assertEqual(self.gifts(), {1: [(4, 1), (3, 1)]})

    def test_a_gift_bought_as_well(self):
        self.give(1, 2)
        self.post('add', product=1)
        self.post('add', product=2, quantity=3)
        self.assertEqual((self.items(), self.gifts()), ({1: 1, 2: 3}, {1: [(2, 1)], 2: []}))
        self.assertEqual(self.client.get(f'/api/v0/baskets/{self.basket}/').json()['total'], 1900)

    def test_queries_do_not_grow_with_the_gifts(self):
        def queries():
            return count_queries(lambda: self.client.get('/api/v0/baskets/'), lambda: self.client.get(f'/api/v0/baskets/{self.basket}/'))

        for pk in range(10, 20):
            add_product(pk, sites=[self.site], enabled=True)
        self.give(1, 10)
        self.post('add', product=1)
        self.post('add', product=2)
        few = queries()
        self.give(1, 11, 12, 13)
        self.give(2, 14, 15)
        self.assertEqual(queries(), few)

    def test_update(self):
        self.post('add', product=1)
        self.assertEqual(self.post('update', product=1, quantity=5).status_code, 204)
        self.post('update', product=2, quantity=2)
        self.assertEqual(self.items(), {1: 5, 2: 2})
        self.post('update', product=1, quantity=0)
        self.assertEqual(self.items(), {2: 2})
        self.post('update', product=2, quantity=0)
        self.assertIsNone(self.items())  # the last item takes the basket with it

    def test_remove(self):
        self.post('add', product=1)
        self.post('add', product=2)
        self.assertEqual(self.post('remove', product=1).status_code, 204)
        self.assertEqual(self.post('remove', product=1).status_code, 204)
        self.assertEqual(self.items(), {2: 1})
        self.post('remove', product=2)
        self.assertIsNone(self.items())

    def test_unknown_product(self):
        for action in ('add', 'update', 'remove'):
            with self.subTest(action):
                response = self.post(action, product=999)
                self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_FOUND]}))

    def test_products_that_cannot_be_ordered(self):
        add_product(3, sites=[self.site])  # disabled
        add_product(4, enabled=True)  # on sale elsewhere
        add_product(5, price=0, sites=[self.site], enabled=True)
        add_product(6, sites=[self.site], enabled=True, pct_discount=100, max_discount=100)
        add_product(7, sites=[self.site], enabled=True)
        ProductPrice.objects.bulk_create([ProductPrice(product_id=7, site=self.site, price=500, cur_price=500, val_discount=500)])
        for product in range(3, 8):
            for action, body in (('add', {}), ('add', {'quantity': 2}), ('update', {'quantity': 2}), ('update', {})):
                with self.subTest(product=product, action=action, body=body):
                    response = self.post(action, product=product, **body)
                    self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_ORDERABLE]}))
        self.assertEqual(self.items(), {})

    def test_wholesale_product_without_a_dealer_price(self):
        """ The site's price record without a price of its own: the site's cost falls back to the retail price """
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk=2).update(ws_price=100)
        ProductPrice.objects.bulk_create([ProductPrice(product_id=1, site=self.site, price=0, cur_price=0)])
        response = self.post('add', product=1)
        self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_ORDERABLE]}))
        self.assertEqual(self.post('add', product=2).status_code, 204)

    def test_wholesale_discount_where_sp_price_leaves_no_room(self):
        """ No discount, rather than a 500 or a surcharge, when the wholesale price is missing or no higher than sp_price """
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk=2).update(ws_price=100)
        self.post('add', product=2)
        site = Site.objects.select_related('profile').get(pk=self.site.pk)
        for ws_price, sp_price, discount in ((0, 50, 0), (40, 50, 0), (100, 95, 5)):
            with self.subTest(ws_price=ws_price, sp_price=sp_price):
                Product.objects.filter(pk=2).update(ws_price=ws_price, sp_price=sp_price, ws_pct_discount=10)
                self.assertEqual(Basket.product_pct_discount(site, Product.objects.get(pk=2), 0), discount)
                self.assertEqual(self.client.get(f'/api/v0/baskets/{self.basket}/').status_code, 200)

    def test_item_taken_off_sale_can_still_change_and_go(self):
        """ Checkout names it; the cart must not get stuck on it meanwhile """
        self.post('add', product=1, quantity=2)
        self.post('add', product=2)
        Product.objects.filter(pk__in=[1, 2]).update(enabled=False)
        self.assertEqual(self.post('add', product=1).status_code, 400)
        self.assertEqual(self.post('update', product=1, quantity=5).status_code, 204)
        self.assertEqual(self.post('update', product=1).status_code, 204)
        self.assertEqual(self.items(), {1: 5, 2: 1})
        self.assertEqual(self.post('update', product=1, quantity=0).status_code, 204)
        self.assertEqual(self.post('remove', product=2).status_code, 204)
        self.assertIsNone(self.items())

    def test_whole_packs_on_a_wholesale_site(self):
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk=1).update(ws_price=500, ws_pack_only=True, pack_factor=6)
        Product.objects.filter(pk=2).update(ws_price=100)
        add_product(3, sites=[self.site], enabled=True, ws_price=100, ws_pack_only=True, pack_factor=4)
        add_product(4, sites=[self.site], enabled=True, ws_price=100, ws_pack_only=True, pack_factor=0)
        add_product(5, sites=[self.site], enabled=True, ws_price=100, ws_pack_only=True, pack_factor=-2)
        self.post('add', product=1)
        self.post('add', product=2, quantity=3)
        self.post('update', product=3)
        self.post('add', product=4, quantity=3)
        self.post('add', product=5, quantity=3)
        self.assertEqual(self.items(), {1: 6, 2: 3, 3: 4, 4: 3, 5: 3})
        self.post('add', product=1)
        self.post('update', product=3, quantity=5)
        self.assertEqual(self.items(), {1: 12, 2: 3, 3: 8, 4: 3, 5: 3})
        self.post('update', product=1, quantity=13)
        self.assertEqual(self.items()[1], 18)
        self.post('add', product=1, quantity=32767)
        self.assertEqual(self.items()[1], 32766)  # the largest whole number of packs
        # the cart steps by the pack it is told
        packs = {item['product']['id']: item['product']['pack'] for item in self.client.get(f'/api/v0/baskets/{self.basket}/').json()['items']}
        self.assertEqual(packs, {1: 6, 2: 1, 3: 4, 4: 1, 5: 1})
        self.post('update', product=1, quantity=0)
        self.assertNotIn(1, self.items())

    def test_packs_only_on_a_wholesale_site(self):
        Product.objects.filter(pk=1).update(ws_price=500, ws_pack_only=True, pack_factor=6)
        self.post('add', product=1)
        self.post('update', product=1, quantity=7)
        self.assertEqual(self.items(), {1: 7})
        [item] = self.client.get(f'/api/v0/baskets/{self.basket}/').json()['items']
        self.assertEqual(item['product']['pack'], 1)

    def test_basket_of_another_session(self):
        other = StorefrontClient()
        self.assertEqual(other.get('/api/v0/baskets/').json(), [])
        self.assertEqual(other.get(f'/api/v0/baskets/{self.basket}/').status_code, 404)
        self.assertEqual(self.post('add', client=other, product=1).status_code, 404)
        self.assertEqual(self.items(), {})

    def test_add_stops_at_the_largest_quantity(self):
        self.post('add', product=1, quantity=32000)
        self.assertEqual(self.post('add', product=1, quantity=32000).status_code, 204)
        self.assertEqual(self.items(), {1: 32767})

    def test_update_without_quantity_keeps_it(self):
        self.post('add', product=1, quantity=3)
        self.post('update', product=1)
        self.post('update', product=2)
        self.assertEqual(self.items(), {1: 3, 2: 1})

    def test_cannot_be_deleted_or_replaced(self):
        path = f'/api/v0/baskets/{self.basket}/'
        self.assertEqual(self.client.delete(path).status_code, 405)
        self.assertEqual(self.client.put(path, {}, format='json').status_code, 405)
        self.assertEqual(self.client.patch(path, {}, format='json').status_code, 405)
        self.assertTrue(Basket.objects.filter(pk=self.basket).exists())


class OutdatedBasketTests(Base):
    def baskets(self, count, age):
        for _ in range(count):
            basket = Basket.objects.create(site=self.site)
            BasketItem.objects.create(basket=basket, product_id=1, quantity=1)
            Basket.objects.filter(pk=basket.pk).update(created=timezone.now() - age)

    def run_cleanup(self):
        with CaptureQueriesContext(connection) as context:
            remove_outdated_baskets()
        return len(context)

    def test_baskets_older_than_a_session_go_with_their_items_in_a_few_queries(self):
        expired = timedelta(seconds=settings.SESSION_COOKIE_AGE + 60)
        self.baskets(2, expired)
        few = self.run_cleanup()
        self.baskets(5, expired)
        self.baskets(1, timedelta(hours=1))
        self.assertEqual(self.run_cleanup(), few)
        self.assertEqual((Basket.objects.count(), BasketItem.objects.count()), (1, 1))


class BasketRaceTests(TransactionTestCase):
    """ A storefront can send requests of one session at once, a double tap or a request sent twice on the way """
    serialized_rollback = True  # the current Site from migrations, which an earlier TransactionTestCase flushes

    def setUp(self):
        add_storefront_key()
        add_product(1, sites=[Site.objects.get_current()], enabled=True)
        self.client = StorefrontClient()
        self.client.post('/api/v0/baskets/', format='json')  # starts the session

    def at_once(self, path, body=None, times=6):
        """ Posts the request from several threads at once, in the session of self.client """
        barrier = threading.Barrier(times)
        statuses = []

        def post():
            client = StorefrontClient()
            client.cookies = copy.deepcopy(self.client.cookies)
            barrier.wait()
            try:
                statuses.append(client.post(path, body, format='json').status_code)
            finally:
                connection.close()

        threads = [threading.Thread(target=post) for _ in range(times)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return statuses

    def test_basket_created_once(self):
        Basket.objects.all().delete()
        for _ in range(5):
            self.assertEqual(self.at_once('/api/v0/baskets/'), [201] * 6)
            self.assertEqual(Basket.objects.count(), 1)
            Basket.objects.all().delete()

    def test_additions_counted_in_one_item(self):
        basket = Basket.objects.get()
        for _ in range(5):
            self.assertEqual(self.at_once(f'/api/v0/baskets/{basket.id}/add/', {'product': 1}), [204] * 6)
            self.assertEqual(list(BasketItem.objects.values_list('product', 'quantity')), [(1, 6)])
            BasketItem.objects.all().delete()

    def test_updates_make_one_item(self):
        basket = Basket.objects.get()
        for _ in range(5):
            self.assertEqual(self.at_once(f'/api/v0/baskets/{basket.id}/update/', {'product': 1, 'quantity': 2}), [204] * 6)
            self.assertEqual(list(BasketItem.objects.values_list('product', 'quantity')), [(1, 2)])
            BasketItem.objects.all().delete()


class FavoritesTests(Base):
    def setUp(self):
        super().setUp()
        self.user = ShopUser.objects.create(phone='+79161234567')
        self.client = signed_in(self.user)

    def post(self, action, product, client=None):
        return (client or self.client).post(f'/api/v0/favorites/{action}/', {'product': product}, format='json')

    def favorites(self):
        return self.client.get('/api/v0/favorites/').json()

    def test_add_and_remove(self):
        self.assertEqual(self.post('add', 1).status_code, 204)
        self.post('add', 2)
        self.post('add', 1)
        self.assertEqual(self.favorites(), [1, 2])
        self.assertEqual(self.post('remove', 1).status_code, 204)
        self.assertEqual(self.post('remove', 1).status_code, 204)
        self.assertEqual(self.favorites(), [2])

    def test_per_user_and_site(self):
        other_site = Site.objects.create(domain='other.test', name='other')
        Favorites.objects.create(user=self.user, site=other_site, product_id=1)
        Favorites.objects.create(user=ShopUser.objects.create(phone='+79160000000'), site=self.site, product_id=2)
        self.assertEqual(self.favorites(), [])

    def test_unknown_product(self):
        response = self.post('add', 999)
        self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_FOUND]}))

    def test_in_queries_that_dont_grow_with_them(self):
        self.post('add', 1)
        few = count_queries(lambda: self.client.get('/api/v0/favorites/'))
        for pk in (3, 4):
            add_product(pk, sites=[self.site], enabled=True)
            self.post('add', pk)
        self.post('add', 2)
        self.assertEqual(count_queries(lambda: self.client.get('/api/v0/favorites/')), few)

    def test_only_add_and_remove_change_them(self):
        self.post('add', 1)
        favorite = Favorites.objects.get()
        self.assertEqual(self.client.post('/api/v0/favorites/', {'product': 2}, format='json').status_code, 405)
        self.assertEqual(self.client.put(f'/api/v0/favorites/{favorite.id}/', {'product': 2}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(f'/api/v0/favorites/{favorite.id}/').status_code, 405)
        self.assertEqual(self.favorites(), [1])


class AnonymousFavoritesBase(Base):
    def post(self, action, product, client=None):
        return (client or self.client).post(f'/api/v0/favorites/{action}/', {'product': product}, format='json')

    def favorites(self, client=None):
        return (client or self.client).get('/api/v0/favorites/').json()


class AnonymousFavoritesTests(AnonymousFavoritesBase):
    """ An anonymous visitor's favorites are kept in the session """

    def test_add_and_remove(self):
        self.assertEqual(self.favorites(), [])
        self.assertEqual(self.post('add', 2).status_code, 204)
        self.post('add', 1)
        self.post('add', 2)
        self.assertEqual(self.favorites(), [2, 1])
        self.assertEqual(self.post('remove', 2).status_code, 204)
        self.assertEqual(self.post('remove', 2).status_code, 204)
        self.assertEqual(self.favorites(), [1])
        self.assertFalse(Favorites.objects.exists())

    def test_kept_in_the_session(self):
        self.post('add', 1)
        self.assertEqual(self.favorites(client=StorefrontClient()), [])

    def test_deleted_products_left_out(self):
        self.post('add', 1)
        session = self.client.session
        session['favorites'] = [999, 1]  # deleting a product here would reach legacy tables that tests don't have
        session.save()
        self.assertEqual(self.favorites(), [1])

    def test_unknown_product(self):
        response = self.post('add', 999)
        self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_FOUND]}))


# The login throttles count attempts in cache and tests clear it, so that they never touch the shared memcached
@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class FavoritesSignInTests(AnonymousFavoritesBase):
    """ Signing in adds the session's favorites to the account's """

    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = ShopUser.objects.create(phone='+79161234567', permanent_password=True)
        self.user.set_password('long-enough')
        self.user.save()

    def sign_in(self):
        response = self.client.post('/api/v0/users/login/', {'phone': '+79161234567', 'password': 'long-enough'}, format='json')
        self.assertEqual(response.status_code, 200)

    def test_added_to_the_account(self):
        Favorites.objects.create(user=self.user, site=self.site, product_id=2)
        self.post('add', 1)
        self.post('add', 2)
        self.sign_in()
        self.assertEqual(self.favorites(), [2, 1])
        self.assertEqual(Favorites.objects.count(), 2)
        self.assertNotIn('favorites', self.client.session)

    def test_logout_leaves_them_in_the_account(self):
        self.post('add', 1)
        self.sign_in()
        self.assertEqual(self.client.post('/api/v0/users/logout/').status_code, 204)
        self.assertEqual(self.favorites(), [])
        self.assertEqual(list(Favorites.objects.values_list('user', 'product')), [(self.user.id, 1)])

    def test_nothing_to_add(self):
        self.sign_in()
        self.assertEqual(self.favorites(), [])


class ComparisonTests(Base):
    def post(self, action, product, client=None):
        return (client or self.client).post(f'/api/v0/comparisons/{action}/', {'product': product}, format='json')

    def compared(self, client=None, **params):
        return (client or self.client).get('/api/v0/comparisons/', params).json()

    def test_add_and_remove(self):
        self.assertEqual(self.compared(), [])
        self.assertEqual(self.post('add', 1).json(), [1])
        self.assertEqual(self.post('add', 2).json(), [1, 2])
        self.assertEqual(self.post('add', 1).json(), [1, 2])
        self.assertEqual(self.compared(), [1, 2])
        self.assertEqual(self.post('remove', 1).json(), [2])
        self.assertEqual(self.post('remove', 2).json(), [])
        self.assertEqual(self.compared(), [])
        self.assertEqual(self.post('remove', 2).json(), [])

    def test_kept_in_the_session(self):
        self.post('add', 1)
        self.assertEqual(self.compared(client=StorefrontClient()), [])

    def test_products_of_a_kind(self):
        overlock = ProductKind.objects.create(name='Оверлок', comparison=[])
        Product.objects.get(pk=2).kind.add(overlock)
        self.post('add', 1)
        self.post('add', 2)
        self.assertEqual(self.compared(kind=overlock.id), [2])
        response = self.client.get('/api/v0/comparisons/', {'kind': 'abc'})
        self.assertEqual((response.status_code, response.json()), (400, {'kind': ['Неверное значение']}))

    def test_unknown_product(self):
        response = self.post('add', 999)
        self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_FOUND]}))
