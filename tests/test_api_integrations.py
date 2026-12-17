"""
Endpoints for token holders, such as the storefronts' servers: integrations and their product feeds, stock,
and the API schema. See settings.py on how to run.
"""
import hashlib
import os
import tempfile

from django.contrib.auth.models import Permission
from django.contrib.sites.models import Site
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from drf_spectacular.drainage import GENERATOR_STATS
from rest_framework.authtoken.models import Token

from sewingworld.models import SiteProfile
from shop.models import Category, Country, Integration, Order, OrderItem, Product, ProductImage, ProductIntegration, ProductSet, ShopUser, Stock, \
    Supplier

from .clients import StorefrontClient, add_storefront_key, count_queries, signed_in, token_client
from .fixtures import add_catalog, add_product


class Base(TestCase):
    def setUp(self):
        add_storefront_key()
        self.site = Site.objects.get_current()
        storefront = ShopUser.objects.create(phone='+79160000001')
        storefront.user_permissions.add(*Permission.objects.filter(content_type__app_label='shop', codename__in=('view_integration', 'view_stock')))
        token = Token.objects.create(user=storefront)
        self.client = StorefrontClient(headers={'Authorization': f'Token {token.key}'})
        self.suppliers = Supplier.objects.bulk_create(Supplier(code=f's{n}', code1c=f's{n}', name=f'Склад {n}', order=n) for n in (1, 2))


class IntegrationTests(Base):
    def setUp(self):
        super().setUp()
        root = add_catalog()
        self.machines = machines = Category.objects.create(name='Швейные машины', slug='machines', parent=root)
        fabrics = Category.objects.create(name='Ткани', slug='fabrics', parent=root, feed=False)
        marketplace = Site.objects.create(domain='ozon.ru', name='Ozon')  # without a profile, the feed takes the catalog of the request's site
        self.ozon = Integration.objects.create(name='Ozon', code='ozon', source_site=marketplace, target_site=self.site,
                                               output_template='ozon', settings={'client_id': '123', 'api_key': 'secret-api-key'})
        self.ozon.suppliers.add(self.suppliers[0])
        for pk, fields in (
            (1, {'image': 'products/test/p1.jpg'}),
            (2, {}),
            (3, {'enabled': False}),
            (4, {'price': 0}),
            (5, {'variations': 'цвет'}),
            (6, {'categories': [fabrics]}),
        ):
            product = add_product(pk, **{'enabled': True, 'categories': [machines], **fields})
            ProductIntegration.objects.create(product=product, integration=self.ozon, price=900)
        add_product(7, enabled=True, categories=[machines])  # not given to Ozon

    def feed(self, **flags):
        Integration.objects.filter(pk=self.ozon.pk).update(**flags)
        response = self.client.get(f'/api/v0/integrations/{self.ozon.id}/products/')
        self.assertEqual(response.status_code, 200, response.content)
        return {product['id']: product for product in response.json()}

    def test_api_keys_stay_hidden(self):
        customer = signed_in(ShopUser.objects.create(phone='+79161234567'))
        for client in (self.client, customer):
            for path in ('integrations/', f'integrations/{self.ozon.id}/', 'integrations/ozon/bycode/'):
                with self.subTest(path):
                    self.assertNotIn(b'secret-api-key', client.get(f'/api/v0/{path}').content)

    def test_list_and_retrieve(self):
        [integration] = self.client.get('/api/v0/integrations/').json()
        self.assertEqual((integration['id'], integration['code']), (self.ozon.id, 'ozon'))
        self.assertEqual(integration['name'], 'Ozon')
        self.assertEqual(integration['source_site'], self.ozon.source_site_id)
        self.assertEqual(integration['target_site'], self.site.pk)
        self.assertNotIn('settings', integration)
        self.assertEqual(self.client.get('/api/v0/integrations/ozon/bycode/').json(), integration)
        self.assertEqual(self.client.get(f'/api/v0/integrations/{self.ozon.id}/').json(), integration)
        self.assertEqual(self.client.get('/api/v0/integrations/nope/bycode/').status_code, 404)

    def test_old_names_until_the_storefronts_read_code(self):
        integration = self.client.get('/api/v0/integrations/ozon/bycode/').json()
        self.assertEqual(integration['utm_source'], 'ozon')
        self.assertEqual(self.client.get('/api/v0/integrations/ozon/byutm/').json(), integration)
        self.assertEqual(self.client.get('/api/v0/integrations/nope/byutm/').status_code, 404)

    def test_integrations_are_scoped_to_the_storefront(self):
        other_site = Site.objects.create(domain='other.test', name='Other storefront')
        SiteProfile.objects.create(site=other_site, frontend_key='other-storefront-key')
        other_integration = Integration.objects.create(
            name='Other Ozon', code='ozon', source_site=self.ozon.source_site, target_site=other_site, enabled=True,
        )
        for integration, foreign_integration, headers in (
            (self.ozon, other_integration, {}),
            (other_integration, self.ozon, {'X-Frontend-Key': 'other-storefront-key'}),
        ):
            with self.subTest(site=integration.target_site_id):
                [listed] = self.client.get('/api/v0/integrations/', headers=headers).json()
                self.assertEqual(listed['id'], integration.pk)
                self.assertEqual(self.client.get('/api/v0/integrations/ozon/bycode/', headers=headers).json(), listed)
                self.assertEqual(listed.get('output_template'), integration.output_template or None)
                for suffix in ('', 'products/'):
                    response = self.client.get(f'/api/v0/integrations/{foreign_integration.pk}/{suffix}', headers=headers)
                    self.assertEqual(response.status_code, 404)

    def test_code_is_unique_within_a_storefront(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Integration.objects.create(name='Duplicate', code='ozon', source_site=self.ozon.source_site, target_site=self.site)

    def test_site_reverse_relations(self):
        self.assertQuerySetEqual(self.site.integrations.all(), [self.ozon])
        self.assertQuerySetEqual(self.ozon.source_site.source_integrations.all(), [self.ozon])
        self.assertEqual(Site.objects.get(integration=self.ozon), self.site)
        self.assertEqual(Site.objects.get(source_integration=self.ozon), self.ozon.source_site)

    def test_code_lookup_defaults_to_the_configured_site(self):
        other_site = Site.objects.create(domain='other.test', name='Other storefront')
        other_integration = Integration.objects.create(
            name='Other Ozon', code='ozon', source_site=self.ozon.source_site, target_site=other_site,
        )
        self.addCleanup(Site.objects.clear_cache)
        with self.settings(SITE_ID=other_site.pk):
            self.assertEqual(Integration.get_for_code('ozon'), other_integration)
            self.assertEqual(Integration.get_for_code('ozon', self.site.pk), self.ozon)

    def test_customer_and_token_without_permission(self):
        customer = signed_in(ShopUser.objects.create(phone='+79161234567'))
        no_permission = token_client(ShopUser.objects.create(phone='+79161234568'))
        for client in (customer, no_permission):
            for path in ('integrations/', f'integrations/{self.ozon.id}/', 'integrations/ozon/bycode/', f'integrations/{self.ozon.id}/products/'):
                with self.subTest(path):
                    self.assertEqual(client.get(f'/api/v0/{path}').status_code, 403)

    def test_anonymous(self):
        self.assertEqual(StorefrontClient().get('/api/v0/integrations/').status_code, 403)
        self.assertEqual(StorefrontClient().get(f'/api/v0/integrations/{self.ozon.id}/products/').status_code, 403)

    def test_feed_has_products_given_to_the_integration(self):
        products = self.feed()
        self.assertEqual(sorted(products), [1, 2])
        self.assertEqual((products[1]['price'], products[1]['instock']), (1000, 5))
        self.assertNotIn('stock', products[1])
        self.assertEqual(products[1]['integration_price'], 900)

    def test_feed_of_all_products_has_no_integration_price(self):
        products = self.feed(output_all=True)
        self.assertIsNone(products[1]['integration_price'])

    def test_feed_of_all_products(self):
        self.assertEqual(sorted(self.feed(output_all=True)), [1, 2, 7])

    def test_feed_of_products_with_images(self):
        self.assertEqual(sorted(self.feed(output_with_images=True)), [1])

    def test_feed_image_urls_change_with_the_image(self):
        # feed consumers fetch an image again only for a new URL, while a file can be replaced under the same name
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            path = os.path.join(media, 'products', 'test', 'p1.jpg')
            os.makedirs(os.path.dirname(path))

            def image(content):
                with open(path, 'wb') as file:
                    file.write(content)
                version = hashlib.sha256(content).hexdigest()[:16]
                self.assertEqual(self.feed()[1]['image']['src'], f'http://testserver/media/products/test/p1.jpg?v={version}')

            image(b'first')
            image(b'second')
            os.remove(path)
            self.assertEqual(self.feed()[1]['image']['src'], 'http://testserver/media/products/test/p1.jpg')
            self.assertIsNone(self.feed()[2]['image'])

    def test_feed_images_have_their_size(self):
        Product.objects.filter(pk=1).update(image_width=120, image_height=90)
        self.assertEqual(self.feed()[1]['image'], {'src': 'http://testserver/media/products/test/p1.jpg', 'width': 120, 'height': 90})

    def test_feed_has_what_the_templates_print(self):
        # the catalog template's pictures, warranty, service life and customs code, the avito template's country
        Country.objects.create(pk=2, name='Япония', ename='Japan')
        Product.objects.filter(pk=1).update(tnved='8452101100', warranty=18, comment_warranty='В сервисных центрах', service_life=84, country_id=2)
        ProductImage.objects.bulk_create([ProductImage(product_id=1, image='products/test/p1-2.jpg', width=800, height=600, order=2),
                                          ProductImage(product_id=1, image='products/test/p1-1.jpg', order=1)])
        products = self.feed()
        self.assertEqual(products[1]['images'], [{'src': 'http://testserver/media/products/test/p1-1.jpg'},
                                                 {'src': 'http://testserver/media/products/test/p1-2.jpg', 'width': 800, 'height': 600}])
        self.assertEqual(products[1]['country'], {'id': 2, 'name': 'Япония', 'enabled': True})
        self.assertEqual([products[1][name] for name in ('tnved', 'warranty', 'comment_warranty', 'service_life')],
                         ['8452101100', 18, 'В сервисных центрах', 84])
        self.assertEqual((products[2]['images'], products[2]['tnved'], products[2]['warranty']), ([], '', 0))

    def test_feed_without_categories(self):
        products = self.feed(output_skip_categories=True)
        self.assertEqual(sorted(products), [1, 2, 6])
        self.assertNotIn('categories', products[1])

    def test_feed_of_available_products(self):
        Stock.objects.create(product_id=1, supplier=self.suppliers[0], quantity=2)
        Stock.objects.create(product_id=2, supplier=self.suppliers[0], quantity=1, correction=-1)
        Stock.objects.create(product_id=2, supplier=self.suppliers[1], quantity=10)  # not the integration's
        self.assertEqual(sorted(self.feed(output_available=True)), [1])

    def test_feed_of_available_products_counts_sets_and_held_stock(self):
        Stock.objects.create(product_id=1, supplier=self.suppliers[0], quantity=2)
        Stock.objects.create(product_id=2, supplier=self.suppliers[0], quantity=1)
        bundle = add_product(8, enabled=True, categories=[self.machines])  # two of product 1, no stock rows of its own
        ProductSet.objects.create(declaration=bundle, constituent_id=1, quantity=2)
        ProductIntegration.objects.create(product=bundle, integration=self.ozon, price=900)
        user = ShopUser.objects.create(phone='+79161234567')
        [order] = Order.objects.bulk_create([Order(user=user, site=self.site, status=Order.STATUS_NEW)])
        OrderItem.objects.bulk_create([OrderItem(order=order, product_id=2, quantity=1)])  # holds all of product 2
        self.assertEqual(sorted(self.feed(output_available=True)), [1, 8])

    def test_feed_with_stock_of_the_integrations_suppliers(self):
        Stock.objects.create(product_id=1, supplier=self.suppliers[0], quantity=2)
        Stock.objects.create(product_id=1, supplier=self.suppliers[1], quantity=10)
        products = self.feed(output_stock=True)
        self.assertEqual((products[1]['stock'], products[2]['stock']), (2, 0))

    def test_feed_of_a_set_holding_several_of_a_part(self):
        # the marketplaces' stock keeps the count of sets, up to 20, as the stock pushes do, so that they sell no more
        # than there is; instock tells none, the last one or plenty, as the storefronts see it
        bundle = add_product(8, num=7, enabled=True, categories=[self.machines])
        ProductSet.objects.create(declaration=bundle, constituent_id=1, quantity=10)
        ProductIntegration.objects.create(product=bundle, integration=self.ozon, price=900)
        Stock.objects.create(product_id=1, supplier=self.suppliers[0], quantity=75)
        products = self.feed(output_stock=True)
        self.assertEqual((products[8]['stock'], products[8]['instock']), (7, 10))

    def test_feed_stock_in_whole_units_up_to_the_marketplace_limit(self):
        # stock up to 20 for marketplaces, as the stock pushes send; instock up to 10, as the storefronts see it
        Product.objects.filter(pk__in=(1, 2)).update(num=37)
        Stock.objects.create(product_id=1, supplier=self.suppliers[0], quantity=37)
        Stock.objects.create(product_id=2, supplier=self.suppliers[0], quantity=2.5)
        products = self.feed(output_stock=True)
        self.assertEqual([(products[pk]['stock'], products[pk]['instock']) for pk in (1, 2)], [(20, 10), (2, 10)])
        self.assertIs(type(products[2]['stock']), int)

    def test_feed_counts_the_stock_of_all_its_products_at_once(self):
        Integration.objects.filter(pk=self.ozon.pk).update(output_stock=True)
        Stock.objects.create(product_id=1, supplier=self.suppliers[0], quantity=2)

        def feed():
            return self.client.get(f'/api/v0/integrations/{self.ozon.id}/products/')

        few = count_queries(feed)
        for pk in range(10, 15):
            product = add_product(pk, enabled=True, categories=[self.machines])
            ProductIntegration.objects.create(product=product, integration=self.ozon, price=900)
            Stock.objects.create(product=product, supplier=self.suppliers[0], quantity=3)
            ProductImage.objects.bulk_create([ProductImage(product=product, image=f'products/test/p{pk}-1.jpg', order=1)])
        self.assertEqual(count_queries(feed), few)
        self.assertEqual(len(feed().json()), 7)


class StockTests(Base):
    """ Each supplier's exact stock, for staff """
    def setUp(self):
        super().setUp()
        ShopUser.objects.filter(phone='+79160000001').update(is_staff=True)
        add_product(1)
        add_product(2)
        for product, supplier, quantity in ((1, 0, 3), (1, 1, 1), (2, 0, 7)):
            Stock.objects.create(product_id=product, supplier=self.suppliers[supplier], quantity=quantity)

    def stock(self, **params):
        response = self.client.get('/api/v0/stocks/', params)
        self.assertEqual(response.status_code, 200, response.content)
        return [(row['product'], row['supplier'], row['quantity']) for row in response.json()['results']]

    def test_stock_by_supplier_and_product(self):
        self.assertEqual(self.stock(), [('p1', 's1', 3), ('p1', 's2', 1), ('p2', 's1', 7)])
        self.assertEqual(self.stock(supplier='s1'), [('p1', 's1', 3), ('p2', 's1', 7)])
        self.assertEqual(self.stock(supplier='s1', product='p2'), [('p2', 's1', 7)])
        self.assertEqual(self.stock(product=['p1', 'p2'], page_size=2), [('p1', 's1', 3), ('p1', 's2', 1)])

    def test_in_queries_that_dont_grow_with_the_rows(self):
        few = count_queries(lambda: self.client.get('/api/v0/stocks/'))
        for pk in (3, 4):
            add_product(pk)
            for supplier in self.suppliers:
                Stock.objects.create(product_id=pk, supplier=supplier, quantity=pk)
        self.assertEqual(len(self.stock()), 7)
        self.assertEqual(count_queries(lambda: self.client.get('/api/v0/stocks/')), few)

    def test_anonymous_and_customer(self):
        self.assertEqual(StorefrontClient().get('/api/v0/stocks/').status_code, 403)
        self.assertEqual(signed_in(ShopUser.objects.create(phone='+79161234567')).get('/api/v0/stocks/').status_code, 403)

    def test_not_staff_with_the_permission(self):
        user = ShopUser.objects.create(phone='+79161234568')
        user.user_permissions.add(Permission.objects.get(content_type__app_label='shop', codename='view_stock'))
        client = token_client(user)
        self.assertEqual(client.get('/api/v0/stocks/').status_code, 403)
        ShopUser.objects.filter(pk=user.pk).update(is_staff=True)
        self.assertEqual(client.get('/api/v0/stocks/').status_code, 200)


class SchemaTests(Base):
    def schema(self, client):
        with GENERATOR_STATS.silence():  # warnings about the reviews app
            return client.get('/api/v0/schema/', {'format': 'json'})

    def test_token_holders_get_the_schema(self):
        response = self.schema(self.client)
        self.assertEqual(response.status_code, 200)
        schema = response.json()
        self.assertIn('400', schema['paths']['/api/v0/orders/preorder/']['post']['responses'])
        self.assertNotIn('settings', schema['components']['schemas']['Integration']['properties'])
        # the feed's products, with stock and categories when the integration outputs them, and images that may be null
        feed = schema['paths']['/api/v0/integrations/{id}/products/']['get']['responses']['200']['content']['application/json']['schema']
        self.assertEqual(feed, {'type': 'array', 'items': {'$ref': '#/components/schemas/IntegrationProduct'}})
        product = schema['components']['schemas']['IntegrationProduct']
        self.assertEqual((product['properties']['stock']['type'], product['properties']['instock']['type']), ('integer', 'integer'))
        self.assertFalse({'stock', 'categories'} & set(product['required']))
        self.assertTrue(product['properties']['image']['nullable'])
        self.assertNotIn('ws_price', schema['components']['schemas']['Product']['properties'])
        # a new basket takes nothing from the visitor, and a customer changes only a new order
        self.assertNotIn('requestBody', schema['paths']['/api/v0/baskets/']['post'])
        self.assertEqual(schema['components']['schemas']['BasketItemProduct']['properties']['pack']['type'], 'integer')
        for method in ('put', 'patch'):
            self.assertIn('409', schema['paths']['/api/v0/orders/{id}/'][method]['responses'])

    def test_others_do_not(self):
        for client in (StorefrontClient(), signed_in(ShopUser.objects.create(phone='+79161234567'))):
            self.assertEqual(self.schema(client).status_code, 401)
