"""
The catalog: categories, product kinds and products. See settings.py on how to run.
"""
import os
import tempfile
from unittest import mock

from django.contrib.sites.models import Site
from django.db.models import F
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve

from shop.models import Category, Favorites, Manufacturer, Order, OrderItem, Product, ProductImage, ProductKind, ProductPrice, ProductRelation, \
    ProductSet, SalesAction, ShopUser, Stock, Store, Supplier
from sewingworld.models import SiteProfile
from sewingworld.serializers.catalog import ProductSerializer

from .clients import StorefrontClient, add_storefront_key, count_queries, signed_in
from .fixtures import add_catalog, add_city, add_product

BAD_PARAMETER = ['Неверное значение']

# What a product's page tells everyone. A new column of products is published unless ProductSerializer excludes it:
# exclude it there when it is private (stock, dealers' prices, notes for staff), or add it here.
PUBLISHED_PRODUCT_FIELDS = (
    'absent', 'accessories', 'allow_reviews', 'article', 'big_image', 'categories', 'certificate', 'code',
    'comment_warranty', 'complect', 'constituents', 'consultant_delivery_price', 'cost', 'country', 'coupon',
    'credit_allowed', 'dealertxt', 'delivery', 'descr', 'deshevle', 'developer_country', 'discount', 'enabled',
    'extended_warranty', 'fabric_hard', 'fabric_leather', 'fabric_lite', 'fabric_medium', 'fabric_stretch',
    'fabric_veryhard', 'fabric_verylite', 'gift', 'gifts', 'gtin', 'gtins', 'height', 'hide_contents', 'id',
    'image', 'images', 'instock', 'isnew', 'kind', 'km_class', 'km_font', 'km_needles', 'km_prog', 'km_rapport',
    'length', 'manuals', 'manufacturer', 'manufacturer_warranty', 'measure', 'merchant', 'not_for_sale',
    'opinion', 'order', 'ov_freearm', 'ozon_link', 'pack_factor', 'partnumber', 'pct_discount', 'preorder',
    'present', 'price', 'prom_autothread', 'prom_bhlenght', 'prom_button_diainner', 'prom_button_diaouter',
    'prom_cutting', 'prom_fabric_type', 'prom_foot_lift', 'prom_needle_height', 'prom_needle_num',
    'prom_needle_type', 'prom_needle_width', 'prom_oil_type', 'prom_overstitch_lenght', 'prom_overstitch_width',
    'prom_platform_type', 'prom_power', 'prom_shuttle_type', 'prom_speed', 'prom_stitch_lenght',
    'prom_stitch_type', 'prom_stitch_width', 'prom_threads_num', 'prom_transporter_type', 'prom_weight',
    'recomended', 'runame', 'sales', 'sales_notes', 'seodescr', 'service_life', 'shortdescr', 'similar',
    'sm_advisor', 'sm_advisor_bool', 'sm_alphabet', 'sm_alphabet_bool', 'sm_autobuttonhole_bool',
    'sm_autocutter', 'sm_autostop', 'sm_buttonhole', 'sm_constant', 'sm_cover', 'sm_diffeed', 'sm_display',
    'sm_dualtransporter', 'sm_dualtransporter_bool', 'sm_easythreading', 'sm_feedwidth', 'sm_fix',
    'sm_footheight', 'sm_freearm', 'sm_kneelift', 'sm_light', 'sm_maxi', 'sm_maxi_bool', 'sm_memory',
    'sm_mirror', 'sm_needles', 'sm_needleupdown', 'sm_organizer', 'sm_patterncreation_bool', 'sm_platformlenght',
    'sm_power', 'sm_presscontrol', 'sm_ruler', 'sm_shuttletype', 'sm_software', 'sm_speedcontrol', 'sm_spool',
    'sm_startstop', 'sm_stitchlenght', 'sm_stitchquantity', 'sm_stitchwidth', 'sm_threader', 'sm_threader_bool',
    'sm_wastebin', 'spec', 'state', 'stitches', 'suspend', 'sw_datalink', 'sw_hoopsize', 'title', 'tnved',
    'type_prefix', 'val_discount', 'variations', 'video_url', 'warranty', 'wb_link', 'weight', 'whatis',
    'whatisit', 'width', 'ws_pack_only', 'yandexdescr',
)


class Base(TestCase):
    def setUp(self):
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.root = add_catalog()
        self.machines = Category.objects.create(name='Швейные машины', slug='machines', parent=self.root)
        self.janome = Category.objects.create(name='Janome', slug='janome', parent=self.machines)
        self.client = StorefrontClient()

    def get(self, path, **params):
        return self.client.get(f'/api/v0/{path}', params)


class CategoryTests(Base):
    def setUp(self):
        super().setUp()
        Category.objects.create(name='Спрятанная', slug='hidden', parent=self.root, hidden=True)
        self.off = Category.objects.create(name='Выключенная', slug='off', parent=self.root, active=False)
        Category.objects.create(name='Ткани', slug='fabrics', parent=self.root, feed=False)

    def test_tree_of_the_sites_catalog(self):
        response = self.get('categories/')
        self.assertEqual(response.status_code, 200)
        tree = {category['slug']: [child['slug'] for child in category.get('children', [])] for category in response.json()}
        self.assertEqual(tree, {'machines': ['janome'], 'fabrics': []})

    def test_feed_filter(self):
        self.assertEqual([category['slug'] for category in self.get('categories/', feed='true').json()], ['machines'])
        self.assertEqual([category['slug'] for category in self.get('categories/', feed='false').json()], ['fabrics'])

    def test_by_id(self):
        data = self.get(f'categories/{self.janome.id}/').json()
        self.assertEqual(data['name'], 'Janome')
        self.assertEqual(data['path'], {'uri': 'machines/janome', 'breadcrumbs': [
            {'id': self.machines.id, 'slug': 'machines', 'name': 'Швейные машины'},
            {'id': self.janome.id, 'slug': 'janome', 'name': 'Janome'},
        ]})

    def test_by_path(self):
        self.assertEqual(self.get('categories/machines/janome/').json()['id'], self.janome.id)
        self.assertEqual([child['slug'] for child in self.get('categories/machines/').json()['children']], ['janome'])

    def test_seo_title_and_description(self):
        """
        The storefronts put them in the page's metadata: the title, else the category's name, and the description,
        else one made of the breadcrumbs
        """
        data = self.get('categories/machines/janome/').json()
        self.assertNotIn('seotitle', data)  # empty values are left out
        self.assertNotIn('seodescr', data)
        Category.objects.filter(pk=self.janome.pk).update(seotitle='Швейные машины Janome', seodescr='Швейные машины Janome с доставкой')
        data = self.get('categories/machines/janome/').json()
        self.assertEqual(data['seotitle'], 'Швейные машины Janome')
        self.assertEqual(data['seodescr'], 'Швейные машины Janome с доставкой')

    def test_articles(self):
        """ The storefronts put one above the products and the other below them """
        data = self.get('categories/machines/janome/').json()
        for name in ('article', 'seoarticle', 'description'):  # empty values are left out
            self.assertNotIn(name, data)
        Category.objects.filter(pk=self.janome.pk).update(article='<p>Статья</p>', seoarticle='<p>Статья для поиска</p>')
        data = self.get('categories/machines/janome/').json()
        self.assertEqual(data['article'], '<p>Статья</p>')
        self.assertEqual(data['seoarticle'], '<p>Статья для поиска</p>')
        self.assertEqual(data['description'], data['article'])  # for the storefronts built before the article was renamed

    def test_inactive_is_not_found(self):
        self.assertEqual(self.get(f'categories/{self.off.id}/').status_code, 404)
        self.assertEqual(self.get('categories/off/').status_code, 404)

    def test_path_in_another_catalog_is_not_found(self):
        other_root = Category.objects.create(name='Другой каталог', slug='other')
        Category.objects.create(name='Столы', slug='tables', parent=other_root)
        self.assertEqual(self.get('categories/tables/').status_code, 404)

    def test_filters_of_the_category(self):
        """ Storefronts pick the control by the class, or by the widget for the sliders; a unit follows the comma """
        self.janome.filters = 'manufacturer, price,cost,sm_power,sm_shuttletype,sm_threader_bool,enabled,nonexistent'
        self.janome.save()
        filters = self.get(f'categories/{self.janome.id}/').json()['filters']
        self.assertEqual([(f['name'], f['id'], f['class'], f['widget'], f['label'], f.get('unit')) for f in filters], [
            ('manufacturer', 'id_manufacturer', 'MultipleChoiceField', 'SelectMultiple', 'Производитель', None),
            ('price', 'id_price', 'RangeField', 'ShopRangeWidget', 'Цена', 'руб'),
            ('cost', 'id_cost', 'RangeField', 'ShopRangeWidget', 'Цена', 'руб'),
            ('sm_power', 'id_sm_power', 'DecimalField', 'ShopSliderWidget', 'Потребляемая мощность больше', 'Вт'),
            ('sm_shuttletype', 'id_sm_shuttletype', 'ChoiceField', 'Select', 'Тип челнока', None),
            ('sm_threader_bool', 'id_sm_threader_bool', 'NullBooleanField', 'ShopBooleanWidget', 'Есть нитевдеватель', None),
        ])

    def test_category_with_no_filters_to_show(self):
        self.janome.filters = 'enabled'  # storefronts pick enabled products themselves
        self.janome.save()
        self.assertIsNone(self.get(f'categories/{self.janome.id}/').json().get('filters'))

    def add_subtree(self, parent):
        """ Subcategories at every level, with hidden and inactive ones, whose subcategories stay out too """
        memory_craft = Category.objects.create(name='Memory Craft', slug='memory-craft', parent=parent)
        Category.objects.create(name='MC 9450', slug='mc9450', parent=memory_craft)
        for flags in ({'hidden': True}, {'active': False}):
            left_out = Category.objects.create(name='Скрытая', slug='left-out', parent=memory_craft, **flags)
            Category.objects.create(name='Под скрытой', slug='under-left-out', parent=left_out)
        return memory_craft

    def test_subcategories_at_every_level(self):
        self.add_subtree(self.janome)

        def tree(categories):
            return {category['slug']: tree(category.get('children', [])) for category in categories}

        expected = {'janome': {'memory-craft': {'mc9450': {}}}}
        self.assertEqual(tree(self.get('categories/').json()), {'machines': expected, 'fabrics': {}})
        self.assertEqual(tree(self.get('categories/machines/').json()['children']), expected)

    def test_queries_do_not_grow_with_the_categories(self):
        def queries():
            return count_queries(lambda: self.get('categories/'), lambda: self.get('categories/machines/'))

        # a query for the subcategories of each top category that has them
        fabrics = Category.objects.get(slug='fabrics')
        Category.objects.create(name='Хлопок', slug='cotton', parent=fabrics)
        few = queries()
        for parent in (self.janome, self.add_subtree(self.janome), fabrics):
            self.add_subtree(parent)
        self.assertEqual(queries(), few)


class KindTests(Base):
    def test_list_and_kinds_of_products(self):
        ProductKind.objects.create(name='Швейная машина', comparison=[])
        overlock = ProductKind.objects.create(name='Оверлок', comparison=[])
        add_product(1).kind.add(overlock)
        self.assertEqual({kind['name'] for kind in self.get('kinds/').json()}, {'Швейная машина', 'Оверлок'})
        self.assertEqual([kind['id'] for kind in self.get('kinds/', product=1).json()], [overlock.id])
        self.assertEqual(self.get(f'kinds/{overlock.id}/').json()['name'], 'Оверлок')

    def test_malformed_product(self):
        response = self.get('kinds/', product='abc')
        self.assertEqual((response.status_code, response.json()), (400, {'product': BAD_PARAMETER}))


class ProductListTests(Base):
    def setUp(self):
        super().setUp()
        self.brand = Manufacturer.objects.create(code='janome', name='Janome')
        self.kind = ProductKind.objects.create(name='Швейная машина', comparison=[])
        machine = add_product(1, title='Janome 1225s', price=20000, enabled=True, manufacturer=self.brand,
                              sites=[self.site], categories=[self.janome])
        machine.kind.add(self.kind)
        add_product(2, title='Иглы', price=300, num=0, sites=[self.site], categories=[self.machines])
        add_product(3, title='С другого сайта', sites=[Site.objects.create(domain='other.test', name='other')])

    def ids(self, **params):
        response = self.get('products/', **params)
        self.assertEqual(response.status_code, 200, response.content)
        return sorted(product['id'] for product in response.json()['results'])

    def test_instock_counts_reset_stock(self):
        """ Reset stock (num < 0) is counted for the filter and not saved: count_stocks() saves it """
        supplier = Supplier.objects.create(code='s1', code1c='s1', name='Склад', order=1, count_in_stock=Supplier.COUNT_STOCK)
        Stock.objects.create(product=add_product(10, num=-1, sites=[self.site]), supplier=supplier, quantity=2)
        add_product(11, num=-1, sites=[self.site])
        # without instock among the fields, as the list counts and saves the stock that it shows
        self.assertEqual(self.ids(instock=1, fields='id'), [1, 10])
        self.assertEqual(self.ids(instock=0, fields='id'), [2, 11])
        self.assertEqual(dict(Product.objects.filter(pk__in=(10, 11)).values_list('pk', 'num')), {10: -1, 11: -1})

    def test_instock_counts_only_what_the_other_parameters_find(self):
        add_product(10, num=-1, sites=[self.site], categories=[self.janome])
        add_product(11, num=-1, sites=[self.site], categories=[self.machines])
        counted = []
        get_stocks = Product.get_stocks.__func__

        def counting(cls, ids, *args, **kwargs):
            counted.append(set(ids))
            return get_stocks(cls, ids, *args, **kwargs)

        with mock.patch.object(Product, 'get_stocks', classmethod(counting)):
            self.assertEqual(self.ids(categories=self.janome.pk, instock=0, fields='id'), [10])
        self.assertEqual(counted, [{10}])

    def test_products_of_the_site_in_pages(self):
        self.assertEqual(self.ids(), [1, 2])
        data = self.get('products/', page_size=1).json()
        self.assertEqual((data['count'], data['totalPages'], data['currentPage'], data['pageSize']), (2, 2, 1, 1))
        self.assertIsNotNone(data['next'])
        self.assertEqual(len(data['results']), 1)

    def test_prices_and_stock(self):
        [product] = self.get('products/', id=1).json()['results']
        self.assertEqual((product['price'], product['cost'], product['instock']), (20000, 20000, 5))

    def test_pack_and_whether_one_is_in_stock(self):
        """ A wholesale site sells a pack-only product in whole packs: how many, and whether a whole pack is in stock """
        add_product(4, num=12, ws_pack_only=True, pack_factor=25, sites=[self.site])
        add_product(5, num=30, ws_pack_only=True, pack_factor=25, sites=[self.site])
        add_product(6, num=3, ws_pack_only=True, pack_factor=0, sites=[self.site])

        def packs():
            entries = {product['id']: (product['instock'], product['pack'], product['pack_instock'])
                       for product in self.get('products/', id=[2, 4, 5, 6]).json()['results']}
            self.assertEqual(self.get('products/4/info/').json()['pack_instock'], entries[4][2])
            return entries

        # a retail site sells them singly
        self.assertEqual(packs(), {2: (0, 1, False), 4: (10, 1, True), 5: (10, 1, True), 6: (3, 1, True)})
        # whatever the pack, the stock stops at 10
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        self.assertEqual(packs(), {2: (0, 1, False), 4: (10, 25, False), 5: (10, 25, True), 6: (3, 1, True)})

    def test_chosen_fields(self):
        self.assertEqual(self.get('products/', id=1, fields='id,title').json()['results'], [{'id': 1, 'title': 'Janome 1225s'}])
        self.assertEqual(self.get('products/', id=1, fields='code,descr,unknown').json()['results'], [{'code': 'p1'}])

    def test_each_chosen_field_as_in_the_whole_entry(self):
        Product.objects.filter(pk=1).update(val_discount=500)
        ProductPrice.objects.bulk_create([ProductPrice(product_id=1, site=self.site, price=18000, cur_price=18000, pct_discount=10)])
        Product.objects.get(pk=1).sales_actions.add(SalesAction.objects.create(name='Скидки', slug='sale', order=0, notice='Скидка', active=True))
        [product] = self.get('products/', id=1).json()['results']
        for name, value in product.items():
            with self.subTest(name):
                self.assertEqual(self.get('products/', id=1, fields=name).json()['results'], [{name: value}])

    def test_chosen_fields_read_only_what_they_need(self):
        # codes for the sitemap need neither the prices of the sites nor the notices of sales
        everything = count_queries(lambda: self.get('products/'))
        self.assertEqual(count_queries(lambda: self.get('products/', fields='code')), everything - 2)

    def test_typeahead_gets_titles(self):
        self.assertEqual(self.get('products/', id=1, ta='1').json()['results'], ['Janome 1225s'])

    def test_feed_fields(self):
        [product] = self.get('products/', id=1, for_xml='true').json()['results']
        self.assertEqual(product['categories'], [self.janome.id])
        self.assertEqual(product['manufacturer']['code'], 'janome')
        self.assertNotIn('stock', product)  # only feeds of integrations have it
        # a feed has all its fields
        self.assertEqual(self.get('products/', id=1, for_xml='true', fields='code').json()['results'], [product])

    def test_filters(self):
        self.assertEqual(self.ids(id=[1, 2]), [1, 2])
        self.assertEqual(self.ids(id=2), [2])
        self.assertEqual(self.ids(title='JANOME'), [1])
        self.assertEqual(self.ids(enabled='true'), [1])
        self.assertEqual(self.ids(enabled='false'), [2])
        self.assertEqual(self.ids(instock=1), [1])
        self.assertEqual(self.ids(instock=0), [2])
        self.assertEqual(self.ids(price='10000-30000'), [1])
        self.assertEqual(self.ids(kind=self.kind.id), [1])
        self.assertEqual(self.ids(manufacturer=self.brand.id), [1])
        self.assertEqual(self.ids(manufacturer=[self.brand.id, 49]), [1, 2])

    def test_other_parameters_are_ignored(self):
        """ Only the parameters of the list filter it, not lookups of any field, which reach as far as customers """
        Favorites.objects.create(user=ShopUser.objects.create(phone='+79160000001'), site=self.site, product_id=1)
        for params in ({'favorites__user__phone': '+79160000001'}, {'order': 'abc'}, {'title__nope': 'x'}, {'code': 'p2'}, {'unknown': 'x'}):
            with self.subTest(params):
                self.assertEqual(self.ids(**params), [1, 2])

    def test_products_without_variations(self):
        """ Feeds and the sitemap ask for them with an empty value """
        Product.objects.filter(pk=2).update(variations='Цвет')
        self.assertEqual(self.ids(variations=''), [1])
        self.assertEqual(self.ids(variations='Цвет'), [2])

    def test_filters_of_sewing_machines(self):
        """ Each filter that a category shows finds products together with the category """
        self.janome.filters = 'sm_power,sm_stitchquantity,sm_shuttletype,sm_threader_bool'
        self.janome.save()
        Product.objects.filter(pk=1).update(sm_power=40, sm_stitchquantity=15, sm_shuttletype='Вертикальный качающийся челнок')
        add_product(5, sm_power=70, sm_stitchquantity=30, sm_shuttletype='Горизонтальный вращающийся челнок', sm_threader_bool=True,
                    sites=[self.site], categories=[self.janome])
        for params, found in (({'sm_power': 50}, [5]), ({'sm_stitchquantity': 20}, [5]), ({'sm_shuttletype': 'горизонтальный'}, [5]),
                              ({'sm_shuttletype': 'качающийся'}, [1]), ({'sm_threader_bool': 'true'}, [5]), ({'sm_threader_bool': 'false'}, [1])):
            with self.subTest(params):
                self.assertEqual(self.ids(categories=self.janome.id, **params), found)

    def test_ordering(self):
        self.assertEqual([product['id'] for product in self.get('products/', ordering='-price').json()['results']], [1, 2])
        self.assertEqual([product['id'] for product in self.get('products/', ordering='price').json()['results']], [2, 1])

    def test_ordering_by_cost(self):
        """ By the price that the site shows, while price keeps the order of the list prices """
        Product.objects.filter(pk=1).update(val_discount=19900)
        self.assertEqual([product['id'] for product in self.get('products/', ordering='cost').json()['results']], [1, 2])
        self.assertEqual([product['id'] for product in self.get('products/', ordering='-cost').json()['results']], [2, 1])
        self.assertEqual([product['id'] for product in self.get('products/', ordering='-price').json()['results']], [1, 2])

    def test_category_brings_its_filters(self):
        self.janome.filters = 'manufacturer'
        self.janome.save()
        data = self.get('products/', categories=self.janome.id).json()
        self.assertEqual([product['id'] for product in data['results']], [1])
        self.assertEqual(data['filters']['manufacturer']['choices'], [[self.brand.id, 'Janome']])

    def test_category_without_filters(self):
        data = self.get('products/', categories=self.machines.id).json()
        self.assertEqual([product['id'] for product in data['results']], [2])
        self.assertNotIn('filters', data)

    def test_in_category_takes_subcategories(self):
        self.assertEqual(self.ids(in_category=self.machines.id), [1, 2])
        self.assertEqual(self.ids(in_category=self.janome.id), [1])

    def test_unknown_category_finds_nothing(self):
        self.assertEqual(self.ids(categories=999), [])
        self.assertEqual(self.ids(in_category=999), [])

    def test_full_text_search(self):
        for product in self.site.products.all():
            product.update_fts_vector()
        data = self.get('products/', text='janome').json()
        self.assertEqual([product['id'] for product in data['results']], [1])
        self.assertGreater(data['results'][0]['rank'], 0)
        self.assertEqual(data['filters'], {
            'manufacturer': {'id': 'id_manufacturer', 'choices': [[self.brand.id, 'Janome']]},
            'cost': {'id': 'id_cost', 'attrs': {'step': 5000, 'min_value': 20000, 'max_value': 20000}},
        })

    def test_typeahead_by_full_text_search(self):
        """ Titles of the best matches first, without the facets of the search """
        add_product(7, title='Шпульки', shortdescr='Для Janome', enabled=True, sites=[self.site])
        for product in self.site.products.all():
            product.update_fts_vector()
        data = self.get('products/', text='janome', ta=1).json()
        self.assertEqual(data['results'], ['Janome 1225s', 'Шпульки'])
        self.assertNotIn('filters', data)

    def test_facets_of_what_the_other_parameters_find(self):
        """ Choices and ranges in the category's products that the other parameters find, in any order of them """
        self.machines.filters = 'manufacturer,price'
        self.machines.save()
        add_product(4, price=7300, enabled=True, sites=[self.site], categories=[self.machines])
        add_product(5, price=12000, enabled=True, manufacturer=self.brand, sites=[self.site], categories=[self.machines])
        add_product(6, price=60000, enabled=False, manufacturer=self.brand, sites=[self.site], categories=[self.machines])
        expected = {
            'manufacturer': {'id': 'id_manufacturer', 'choices': [[self.brand.id, 'Janome'], [49, 'Test']]},
            'price': {'id': 'id_price', 'attrs': {'step': 5000, 'min_value': 5000, 'max_value': 15000}},
        }
        for params in ({'categories': self.machines.id, 'enabled': 'true', 'manufacturer': 49, 'price': '7000-8000'},
                       {'price': '7000-8000', 'manufacturer': 49, 'enabled': 'true', 'categories': self.machines.id}):
            with self.subTest(params):
                data = self.get('products/', **params).json()
                self.assertEqual([product['id'] for product in data['results']], [4])
                self.assertEqual(data['filters'], expected)

    def test_category_filters_get_the_range_of_costs(self):
        """ Of the costs that the other parameters find """
        self.machines.filters = 'cost'
        self.machines.save()
        add_product(4, price=10400, pct_discount=10, sites=[self.site], categories=[self.machines])
        add_product(5, price=5200, val_discount=300, sites=[self.site], categories=[self.machines])
        data = self.get('products/', categories=self.machines.id, cost='0-5000').json()
        self.assertEqual(sorted(product['id'] for product in data['results']), [2, 5])
        self.assertEqual(data['filters'], {'cost': {'id': 'id_cost', 'attrs': {'step': 5000, 'min_value': 0, 'max_value': 10000}}})

    def test_category_filters_get_the_range_of_prices(self):
        self.machines.filters = 'manufacturer,price'
        self.machines.save()
        add_product(4, price=7300, sites=[self.site], categories=[self.machines])
        data = self.get('products/', categories=self.machines.id).json()
        self.assertEqual(data['filters']['price']['attrs'], {'step': 5000, 'min_value': 0, 'max_value': 10000})
        self.assertEqual(data['filters']['manufacturer']['choices'], [[49, 'Test']])

    def test_prices_of_the_site(self):
        ProductPrice.objects.bulk_create([ProductPrice(product_id=1, site=self.site, price=18000, cur_price=18000, pct_discount=10)])
        [product] = self.get('products/', id=1).json()['results']
        self.assertEqual((product['price'], product['cost']), (18000, 16200))
        self.assertEqual(self.get('products/1/info/', fields='price,cost').json(), {'price': 18000, 'cost': 16200})
        self.assertEqual((self.get('products/1/').json()['price'], self.get('products/1/').json()['cost']), (18000, 16200))

    def costs(self, **params):
        return {product['id']: product['cost'] for product in self.get('products/', **params).json()['results']}

    def test_cost_takes_the_discounts_off(self):
        """ cost finds the products by the price that the site shows, price by the list price """
        Product.objects.filter(pk=1).update(pct_discount=10)
        add_product(4, price=19000, val_discount=1500, sites=[self.site])
        add_product(5, price=19000, pct_discount=5, val_discount=500, sites=[self.site])
        self.assertEqual(self.costs(id=[1, 4, 5]), {1: 18000, 4: 17500, 5: 18050})
        self.assertEqual(self.ids(cost='17000-18000'), [1, 4])
        self.assertEqual(self.ids(cost='18001-19000'), [5])
        self.assertEqual(self.ids(price='17000-18000'), [])
        self.assertEqual(self.ids(price='18001-19000'), [4, 5])

    def test_cost_with_the_prices_of_the_site(self):
        """ Its own price and discounts, or the list price less its discounts when it has no price of its own """
        Product.objects.filter(pk=1).update(pct_discount=50)
        add_product(4, price=12000, pct_discount=50, sites=[self.site])
        ProductPrice.objects.bulk_create([
            ProductPrice(product_id=1, site=self.site, price=18000, cur_price=18000, pct_discount=10),
            ProductPrice(product_id=4, site=self.site, val_discount=700),
            ProductPrice(product_id=2, site=Site.objects.get(domain='other.test'), price=100000, cur_price=100000),
        ])
        self.assertEqual(self.costs(id=[1, 2, 4]), {1: 16200, 2: 300, 4: 11300})
        self.assertEqual(self.ids(cost='16000-16500'), [1])
        self.assertEqual(self.ids(cost='11000-11500'), [4])
        self.assertEqual(self.ids(cost='0-1000'), [2])

    def test_cost_on_a_wholesale_site(self):
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk=1).update(ws_price=15000, ws_pct_discount=10, pct_discount=50)
        Product.objects.filter(pk=2).update(ws_price=250)
        self.assertEqual(self.costs(), {1: 13500, 2: 250})
        self.assertEqual(self.ids(cost='13000-14000'), [1])
        self.assertEqual(self.ids(cost='0-260'), [2])

    def test_cost_in_sql_as_in_python(self):
        """ Product.with_site_cost() counts what Product.site_cost() does, with none of the products at an exact half """
        other = Site.objects.get(domain='other.test')
        cases = {  # the product's fields, and the price of the site when it has one
            20: ({'price': '12345.67', 'pct_discount': 7, 'ws_price': '3333.33', 'ws_pct_discount': 12}, None),
            21: ({'price': '8000', 'ws_price': '1234.56'}, None),
            22: ({'price': '5000', 'pct_discount': 10, 'val_discount': '700', 'ws_price': '999.99', 'ws_pct_discount': 7}, None),
            23: ({'price': '5000', 'pct_discount': 20, 'val_discount': '700'}, None),
            24: ({'price': '7777', 'pct_discount': 3}, None),
            25: ({'price': '9000', 'pct_discount': 40, 'ws_price': '5000'}, {'price': '6000', 'pct_discount': 15}),
            26: ({'price': '4321', 'pct_discount': 30, 'ws_price': '3000'}, {'price': '0', 'val_discount': '300'}),
            27: ({'price': '3000'}, {'price': '2500.40', 'pct_discount': 9, 'val_discount': '250'}),
        }
        for pk, (fields, _) in cases.items():
            add_product(pk, sites=[self.site], **fields)
        ProductPrice.objects.bulk_create(
            [ProductPrice(product_id=pk, site=self.site, cur_price=site_price['price'], **site_price)
             for pk, (_, site_price) in cases.items() if site_price is not None]
            # prices of another site change nothing
            + [ProductPrice(product_id=pk, site=other, price=1, cur_price=1, val_discount=1) for pk in cases]
        )
        for wholesale in (False, True):
            SiteProfile.objects.filter(site=self.site).update(wholesale=wholesale)
            site = Site.objects.select_related('profile').get(pk=self.site.pk)
            products = Product.with_site_cost(Product.objects.filter(pk__in=list(cases)), site).annotate(sql_cost=F('cost'))
            with self.subTest(wholesale=wholesale):
                self.assertEqual({p.pk: p.sql_cost for p in products}, {p.pk: p.site_cost(site) for p in products})

    def test_notices_of_sales(self):
        product = Product.objects.get(pk=1)
        other_site = Site.objects.get(domain='other.test')
        for order, notice, active, site in ((2, 'Вторая', True, self.site), (0, '', True, self.site), (1, 'Закончилась', False, self.site),
                                            (1, 'Первая', True, self.site), (0, 'Чужая', True, other_site)):
            sale = SalesAction.objects.create(name=notice, slug=f'sale{order}{site.pk}', order=order, notice=notice, active=active)
            sale.sites.add(site)
            product.sales_actions.add(sale)
        [listed] = self.get('products/', id=1).json()['results']
        self.assertEqual(listed['sales'], ['Первая', 'Вторая'])
        self.assertEqual(self.get('products/1/info/').json()['sales'], ['Первая', 'Вторая'])

    def test_products_come_once(self):
        product = Product.objects.get(pk=1)
        product.categories.add(self.machines)
        other_kind = ProductKind.objects.create(name='Вышивальная машина', comparison=[])
        product.kind.add(other_kind)
        for params in ({'in_category': self.machines.id}, {'in_category': [self.machines.id, self.janome.id]},
                       {'kind': [self.kind.id, other_kind.id]}):
            with self.subTest(params):
                data = self.get('products/', **params).json()
                self.assertEqual(data['count'], len(data['results']))
                self.assertEqual(len({product['id'] for product in data['results']}), data['count'])

    def test_pages_of_products_that_sort_the_same(self):
        for pk in (12, 11, 13):
            add_product(pk, title='Лапка', price=500, sites=[self.site])
        for ordering in ('title', '-price', '-cost', None):
            with self.subTest(ordering):
                params = {'title': 'Лапка', 'page_size': 1} | ({'ordering': ordering} if ordering else {})
                pages = [self.get('products/', page=page, **params).json()['results'][0]['id'] for page in (1, 2, 3)]
                self.assertEqual(pages, [11, 12, 13])

    def test_queries_do_not_grow_with_the_products(self):
        sale = SalesAction.objects.create(name='Скидки', slug='sale', order=0, notice='Скидка', active=True)
        sale.sites.add(self.site)
        Product.objects.get(pk=1).sales_actions.add(sale)  # the sites of the sales come in a query of their own
        self.janome.filters = 'manufacturer,price,cost,sm_power,sm_threader_bool'
        self.janome.save()

        def queries():
            for product in self.site.products.all():
                product.update_fts_vector()
            return count_queries(*(lambda params=params: self.get('products/', **params) for params in (
                {}, {'for_xml': 'true'}, {'in_category': self.machines.id}, {'categories': self.janome.id},
                {'text': 'janome'}, {'text': 'janome', 'ta': 1},
                {'categories': self.janome.id, 'cost': '0-100000', 'ordering': '-cost'},
                # the columns and rows that chosen fields read come with the products
                {'fields': 'code'}, {'fields': 'price'}, {'fields': 'cost,discount,instock,sales'},
            )))

        few = queries()
        for pk in range(10, 16):
            product = add_product(pk, title=f'Janome {pk}', manufacturer=Manufacturer.objects.create(code=f'm{pk}', name=f'M{pk}'),
                                  sites=[self.site], categories=[self.janome])
            product.sales_actions.add(sale)
        ProductPrice.objects.bulk_create(ProductPrice(product_id=pk, site=self.site, price=900, cur_price=900) for pk in range(10, 13))
        self.assertEqual(queries(), few)

    def test_malformed_values(self):
        for name, value in (('instock', 'abc'), ('categories', 'abc'), ('in_category', 'abc'), ('id', 'abc'), ('kind', 'abc'),
                            ('manufacturer', 'abc'), ('price', 'a-b'), ('price', '1000'), ('cost', '1000-'), ('sm_power', 'abc'), ('sm_shuttletype', 'x')):
            with self.subTest(name):
                response = self.get('products/', **{name: value})
                self.assertEqual((response.status_code, response.json()), (400, {name: BAD_PARAMETER}))


class ProductTests(Base):
    def setUp(self):
        super().setUp()
        self.product = add_product(1, title='Janome 1225s', price=20000, video_url='https://video.test/1',
                                   sites=[self.site], categories=[self.machines])
        add_product(2, sites=[self.site])  # in no category of the site's catalog

    def test_retrieve(self):
        data = self.get('products/1/').json()
        self.assertEqual((data['title'], data['price']), ('Janome 1225s', 20000))
        self.assertEqual(data['categories'], [{
            'id': self.machines.id, 'name': 'Швейные машины', 'slug': 'machines',
            'path': {'uri': 'machines', 'breadcrumbs': [{'id': self.machines.id, 'slug': 'machines', 'name': 'Швейные машины'}]},
        }])

    def test_outside_the_sites_catalog_is_not_found(self):
        self.assertEqual(self.get('products/2/').status_code, 404)
        self.assertEqual(self.get('products/999/').status_code, 404)

    def test_title_in_the_stitches_image_is_escaped(self):
        media = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))
        os.makedirs(os.path.join(media, 'images/test/stitches'))
        with open(os.path.join(media, 'images/test/stitches/p1_stitches.jpg'), 'wb') as file:
            file.write(b'stitches')
        Product.objects.filter(pk=1).update(title='Janome "Sew" <Mini>', stitches='<p>Строчки</p>')
        stitches = self.get('products/1/').json()['stitches']
        self.assertTrue(stitches.startswith('<p>Строчки</p><div><img class="img-fluid" src="http://testserver/media/'), stitches)
        self.assertIn('alt="Строчки швейной машины Janome &quot;Sew&quot; &lt;Mini&gt;"', stitches)

    def test_by_code(self):
        self.assertEqual(self.get('products/p1/bycode/').json()['id'], 1)
        self.assertEqual(self.get('products/p2/bycode/').status_code, 404)
        self.assertEqual(self.get('products/nope/bycode/').status_code, 404)

    def test_info_is_the_list_entry(self):
        self.assertEqual(self.get('products/1/info/', fields='id,price').json(), {'id': 1, 'price': 20000})

    def test_field_names(self):
        self.assertEqual(self.get('products/fields/').json()['title'], 'Название')

    def test_images(self):
        ProductImage.objects.create(product=self.product, image='products/test/p1/2.jpg', order=2)
        ProductImage.objects.create(product=self.product, image='products/test/p1/1.jpg', order=1)
        self.assertEqual(self.get('products/1/images/').json(), [
            {'src': 'http://testserver/media/products/test/p1/1.jpg'},
            {'src': 'http://testserver/media/products/test/p1/2.jpg'},
        ])

    def test_price_with_the_users_discount(self):
        self.assertEqual(self.get('products/1/price/').status_code, 403)
        user = ShopUser.objects.create(phone='+79161234567', discount=5)
        data = signed_in(user).get('/api/v0/products/1/price/').json()
        self.assertEqual(data, {'user': user.id, 'user_discount': 5, 'price': 20000, 'cost': 19000})

    def test_gifts(self):
        other = Site.objects.create(domain='other.test', name='other')
        add_product(10, title='Б', enabled=True, num=0, sites=[self.site])  # promised in stock or not
        add_product(11, title='А', enabled=True, sites=[self.site])
        add_product(12, enabled=False, sites=[self.site])
        add_product(13, enabled=True, sites=[other])
        for pk in (10, 11, 11, 12, 13):
            ProductRelation.objects.create(parent_product=self.product, child_product_id=pk, kind=ProductRelation.KIND_GIFT)
        self.assertEqual([gift['id'] for gift in self.get('products/1/').json()['gifts']], [11, 10])

    def test_queries_do_not_grow_with_the_related_products(self):
        def relate(*pks):
            for pk in pks:
                add_product(pk, enabled=True, sites=[self.site])
                ProductRelation.objects.create(parent_product=self.product, child_product_id=pk, kind=ProductRelation.KIND_ACCESSORY)
                ProductSet.objects.create(declaration=self.product, constituent_id=pk)

        relate(10)
        few = count_queries(lambda: self.get('products/1/'), lambda: self.get('products/p1/bycode/'))
        relate(11, 12, 13)
        data = self.get('products/1/').json()
        self.assertEqual(([p['id'] for p in data['accessories']], [p['id'] for p in data['constituents']]), ([10, 11, 12, 13],) * 2)
        self.assertEqual(count_queries(lambda: self.get('products/1/'), lambda: self.get('products/p1/bycode/')), few)

    def test_video(self):
        self.assertRedirects(self.get('products/p1/video/'), 'https://video.test/1', fetch_redirect_response=False)
        self.assertEqual(self.get('products/p2/video/').status_code, 404)

    def test_video_qr_code(self):
        response = self.get('products/1/video/qr/')
        self.assertEqual(response['Content-Type'], 'image/svg+xml')
        self.assertIn(b'<svg', response.content)


class PrivateDataTests(Base):
    """ Exact stock and the dealers' prices never leave the backend, whatever the endpoint """
    def setUp(self):
        super().setUp()
        self.supplier = Supplier.objects.create(code='s1', code1c='s1', name='Склад', order=1, count_in_stock=Supplier.COUNT_STOCK)
        add_product(1, title='Б', num=37, ws_price=700, ws_pct_discount=5, max_val_discount=100, swcode='sw1',
                    comment_packer='Хрупкое', sites=[self.site], categories=[self.machines])
        add_product(2, title='А', num=3, sites=[self.site], categories=[self.machines])

    def instock(self, pk, recount=False):
        """ The product's stock from its page, by its code, its list entry and the list, counted again each time """
        values = []
        for path, params in ((f'products/{pk}/', {}), (f'products/p{pk}/bycode/', {}), (f'products/{pk}/info/', {}),
                             ('products/', {'id': pk}), ('products/', {'id': pk, 'for_xml': 'true'})):
            if recount:
                Product.objects.filter(pk=pk).update(num=-1)
            data = self.get(path, **params).json()
            values.append((data['results'][0] if 'results' in data else data)['instock'])
        self.assertEqual({type(value) for value in values}, {int}, values)
        return values

    def test_stock_up_to_ten(self):
        self.assertEqual(self.instock(1), [10] * 5)
        self.assertEqual(self.instock(2), [3] * 5)

    def test_counted_stock_in_whole_units(self):
        Stock.objects.create(product_id=2, supplier=self.supplier, quantity=2.5)
        self.assertEqual(self.instock(2, recount=True), [2] * 5)
        self.assertEqual(Product.objects.get(pk=2).num, 2)
        Stock.objects.filter(product_id=2).update(quantity=0.5)
        self.assertEqual(self.instock(2, recount=True), [0] * 5)

    def test_set_holding_several_of_a_part_tells_none_the_last_one_or_plenty(self):
        """
        A count of such sets would tell the part's stock in steps of how many a set holds: 7 sets of 10 would tell
        70 to 79 of the part, which itself shows as 10 at most
        """
        add_product(3, num=-1, sites=[self.site], categories=[self.machines])
        add_product(4, num=-1, sites=[self.site])
        ProductSet.objects.create(declaration_id=3, constituent_id=4, quantity=10)
        for part, shown in ((75, 10), (25, 10), (19, 1), (9, 0)):
            with self.subTest(part=part):
                Stock.objects.update_or_create(product_id=4, supplier=self.supplier, defaults={'quantity': part})
                self.assertEqual(self.instock(3, recount=True), [shown] * 5)

    def test_set_of_single_parts_tells_its_stock(self):
        # its count tells no more than its parts' own stock does
        add_product(3, num=7, sites=[self.site], categories=[self.machines])
        ProductSet.objects.create(declaration_id=3, constituent_id=2)
        ProductSet.objects.create(declaration_id=3, constituent_id=1)
        self.assertEqual(self.instock(3), [7] * 5)

    def test_private_columns_stay_private(self):
        data = self.get('products/1/').json()
        self.assertFalse({'num', 'ws_price', 'ws_pct_discount', 'max_val_discount', 'swcode', 'comment_packer'} & set(data))

    def test_published_fields(self):
        self.assertEqual(tuple(sorted(ProductSerializer().fields)), PUBLISHED_PRODUCT_FIELDS)

    def test_private_columns_order_nothing(self):
        def ids(ordering):
            return [product['id'] for product in self.get('products/', ordering=ordering).json()['results']]

        self.assertEqual(ids('-title'), [1, 2])  # by the title by default, so 2 comes first
        for ordering in ('-num', 'num', '-ws_price', '-max_val_discount', '-swcode', '-ws_pct_discount', '-ws_price,title'):
            with self.subTest(ordering):
                self.assertEqual(ids(ordering), [2, 1])

    def test_price_import_flags_filter_nothing(self):
        """ Which prices the import leaves and which sets it doesn't reprice, which the product page doesn't tell either """
        def ids(**params):
            return sorted(product['id'] for product in self.get('products/', **params).json()['results'])

        Product.objects.filter(pk=1).update(forbid_price_import=True, forbid_ws_price_import=True, recalculate_price=False, firstpage=True)
        for name in ('forbid_price_import', 'forbid_ws_price_import', 'recalculate_price'):
            for value in ('true', 'false'):
                with self.subTest(name=name, value=value):
                    self.assertEqual(ids(**{name: value}), [1, 2])
        self.assertEqual(ids(firstpage='true'), [1])  # the storefronts' flags still filter
        self.machines.filters = 'forbid_price_import,forbid_ws_price_import,recalculate_price,firstpage'
        self.machines.save()
        self.assertEqual([f['name'] for f in self.get(f'categories/{self.machines.id}/').json()['filters']], ['firstpage'])

    def test_wholesale_site_tells_of_its_own_products_only(self):
        """ A wholesale site's prices are the dealers': it tells them of products on sale there only """
        add_product(3, ws_price=500, enabled=True, categories=[self.machines])  # in the site's catalog, on sale on no site
        # sales actions list enabled products; the set has a price of its own, not its parts' one
        Product.objects.filter(pk=1).update(enabled=True, recalculate_price=False)
        ProductSet.objects.create(declaration_id=1, constituent_id=3)
        ProductSet.objects.create(declaration_id=1, constituent_id=2)
        action = SalesAction.objects.create(name='Скидки', slug='sale', order=0, active=True)
        action.sites.add(self.site)
        action.products.add(1, 3)
        user = signed_in(ShopUser.objects.create(phone='+79161234567'))
        paths = ('products/3/', 'products/p3/bycode/', 'products/3/info/', 'products/3/images/', 'products/3/price/')

        def told():
            return ([user.get(f'/api/v0/{path}').status_code for path in paths],
                    sorted(part['id'] for part in self.get('products/1/').json()['constituents']),
                    sorted(part['id'] for part in self.get('products/p1/bycode/').json()['constituents']),
                    sorted(product['id'] for product in self.get('salesactions/sale/products/').json()['results']))

        self.assertEqual(told(), ([200] * 5, [2, 3], [2, 3], [1, 3]))  # a retail site's prices are public
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        self.assertEqual(told(), ([404] * 5, [2], [2], [1]))
        self.assertEqual(self.get('products/1/info/').json()['price'], 700)  # its own products have the dealer price


class StoreStockTests(Base):
    def setUp(self):
        super().setUp()
        city = add_city()
        self.suppliers = Supplier.objects.bulk_create(Supplier(code=f's{n}', code1c=f's{n}', name=f'Склад {n}', order=n) for n in (1, 2))
        # without Store.save(), which asks the storefront to revalidate its pages
        self.stores = Store.objects.bulk_create(
            Store(city=city, site=self.site, supplier=supplier, address=f'Адрес {n}', name=f'Магазин {n}')
            for n, supplier in enumerate(self.suppliers, 1)
        )
        self.machine, self.table, self.bundle = add_product(1), add_product(2), add_product(3)

    def stores_with(self, product):
        return [store['id'] for store in self.get(f'products/{product.id}/stock/').json()]

    def stock(self, product, store, quantity, correction=0):
        Stock.objects.create(product=product, supplier=self.suppliers[store], quantity=quantity, correction=correction)

    def test_stores_that_have_the_product(self):
        self.stock(self.machine, 0, 2)
        self.stock(self.machine, 1, 1, correction=-1)
        self.assertEqual(self.stores_with(self.machine), [self.stores[0].id])

    def test_set_is_in_stores_that_have_all_its_parts(self):
        ProductSet.objects.create(declaration=self.bundle, constituent=self.machine)
        ProductSet.objects.create(declaration=self.bundle, constituent=self.table, quantity=2)
        self.stock(self.machine, 0, 1)
        self.stock(self.table, 0, 2)
        self.stock(self.machine, 1, 5)
        self.stock(self.table, 1, 1)  # less than the set needs
        self.assertEqual(self.stores_with(self.bundle), [self.stores[0].id])

    def test_reservations_hold_the_stock_of_their_store(self):
        self.stock(self.machine, 0, 2)
        self.stock(self.machine, 1, 1)
        user = ShopUser.objects.create(phone='+79160000001')
        for supplier, status in ((self.suppliers[0], Order.STATUS_RESERVED), (self.suppliers[1], Order.STATUS_CANCELED)):
            # without save(), whose receivers queue notifications
            [order] = Order.objects.bulk_create([Order(user=user, site=self.site, status=status, reserve_supplier=supplier)])
            OrderItem.objects.bulk_create([OrderItem(order=order, product=self.machine, quantity=2, product_price=1)])
        self.assertEqual(self.stores_with(self.machine), [self.stores[1].id])

    def test_set_without_stock_of_a_part(self):
        ProductSet.objects.create(declaration=self.bundle, constituent=self.machine)
        ProductSet.objects.create(declaration=self.bundle, constituent=self.table)
        self.stock(self.machine, 0, 1)
        self.assertEqual(self.stores_with(self.bundle), [])

    def test_queries_do_not_grow_with_the_stores(self):
        ProductSet.objects.create(declaration=self.bundle, constituent=self.machine)
        ProductSet.objects.create(declaration=self.bundle, constituent=self.table)

        def queries():
            return count_queries(lambda: self.get(f'products/{self.bundle.id}/stock/'), lambda: self.get(f'products/{self.machine.id}/stock/'))

        for store in (0, 1):
            self.stock(self.machine, store, 1)
            self.stock(self.table, store, 1)
        few = queries()
        city = add_city('Тула')
        for n in (3, 4, 5):
            supplier = Supplier.objects.create(code=f's{n}', code1c=f's{n}', name=f'Склад {n}', order=n)
            Store.objects.bulk_create([Store(city=city, site=self.site, supplier=supplier, address=f'Адрес {n}', name=f'Магазин {n}')])
            Stock.objects.create(product=self.machine, supplier=supplier, quantity=1)
            Stock.objects.create(product=self.table, supplier=supplier, quantity=1)
        self.assertEqual(len(self.stores_with(self.bundle)), 5)
        self.assertEqual(queries(), few)


class ReviewRouteTests(SimpleTestCase):
    def test_an_objects_reviews_are_under_its_app_and_model(self):
        self.assertEqual(resolve('/api/v0/reviews/shop.product/p1/').url_name, 'model-review-list')
        with self.assertRaises(Resolver404):
            resolve('/api/v0/reviews/shopxproduct/p1/')
