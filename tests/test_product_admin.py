"""
The product admin beyond what Django does: saving a product, the list of products, how categories are labelled,
the stock page, importing products and copying a product. See settings.py on how to run.
"""
import json
import re
import shutil
import tempfile
from unittest import mock

from django.contrib.admin.models import LogEntry
from django.contrib.admin.sites import site as admin_site
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path
from django.utils import timezone

from shop.admin.forms import ProductAdminForm
from shop.models import Category, Currency, ImportRun, Integration, Order, OrderItem, Product, ProductImage, ProductIntegration, \
    ProductRelation, ProductReview, ProductSearchData, ProductSet, ShopUser, Stock, Supplier
from shop.tasks.workflow import post_update_product

from .clients import add_storefront_key, count_queries
from .fixtures import add_catalog, add_marketplace_sites, add_product
from .test_order_admin import FormData

# The admin is served by a process of its own (ADMIN=True), its views and templates need its URLs
urlpatterns = [path('admin/', admin_site.urls)]


class ProductSaveTests(TestCase):
    def test_update_task_is_queued_after_commit(self):
        """
        The task reads the sites that save_related() sets after save_model(). Queued inside the admin's transaction,
        the worker could read the old ones, and its insert of the task's row waited for that transaction.
        """
        product = add_product(1)
        with mock.patch.object(post_update_product, 'delay') as delay:
            with self.captureOnCommitCallbacks(execute=True):
                form = mock.Mock(changed_model_fields=mock.Mock(return_value=[]))
                admin_site._registry[Product].save_model(RequestFactory().post('/'), product, form=form, change=True)
                delay.assert_not_called()
            delay.assert_called_once_with(1, 'admin')

    def test_sites_are_those_whose_catalogs_have_its_categories(self):
        add_storefront_key()  # the site's profile, whose root category add_catalog() sets
        site = Site.objects.get_current()
        catalog = add_catalog()
        machines = Category.objects.create(name='Машины', slug='machines', parent=catalog)
        orphan = Category.objects.create(name='Без сайта', slug='orphan')  # a tree that is no site's catalog
        product = add_product(1)
        for categories, sites in (([machines, orphan], [site]), ([orphan], [])):
            with self.subTest(categories=categories):
                product.categories.set(categories)
                admin_site._registry[Product].save_related(RequestFactory().post('/'), mock.Mock(instance=product), [], change=True)
                self.assertEqual(list(product.sites.all()), sites)


@override_settings(ROOT_URLCONF=__name__)
class ProductListTests(TestCase):
    """ The list of products, with a form in each row for its checkboxes """

    def setUp(self):
        site = Site.objects.get_current()
        self.suppliers = [Supplier.objects.create(code='С%d' % i, code1c='s%d' % i, name='Склад %d' % i, order=i,
                                                  show_in_order=i < 3) for i in range(1, 4)]
        self.integrations = [Integration.objects.create(name='Канал %d' % i, code='u%d' % i, source_site=site,
                                                        target_site=site, enabled=True) for i in range(2)]
        Currency.objects.get_or_create(code=840, defaults={'name': 'USD'})
        self.catalog = Category.objects.create(name='Каталог', slug='catalog')
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)

    def add_products(self, first, count):
        # the filter of categories shows their paths, which tell those of the same name apart
        machines = Category.objects.create(name='Машины', slug='machines-%d' % first, parent=self.catalog)
        Category.objects.create(name='Машины', slug='used-%d' % first, parent=machines)
        for pk in range(first, first + count):
            product = add_product(pk, cur_code_id=840 if pk % 2 else 643)
            for supplier in self.suppliers:
                Stock.objects.create(product=product, supplier=supplier, quantity=pk % 3, correction=pk % 2,
                                     reason='<b>сверка</b>')
            product.integrations.add(self.integrations[pk % 2], through_defaults={'price': 0})
            self.reserve(product, self.suppliers[1])
        # a set, whose stock its constituents make
        ProductSet.objects.create(declaration=add_product(first + count), constituent=product)

    def reserve(self, product, supplier):
        """ A store's reservation of the product, without the receivers of save() """
        [order] = Order.objects.bulk_create([Order(user=self.staff, site=Site.objects.get_current(), status=Order.STATUS_RESERVED,
                                                   reserve_supplier=supplier)])
        OrderItem.objects.bulk_create([OrderItem(order=order, product=product, quantity=1, product_price=1)])
        return order

    def changelist(self):
        request = RequestFactory().get('/')
        request.user = self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return admin_site._registry[Product].changelist_view(request).render()

    def test_queries_do_not_grow_with_the_products(self):
        self.add_products(1, 2)
        few = count_queries(self.changelist)
        self.add_products(10, 6)
        self.assertContains(self.changelist(), 'class="action-select"', count=10)
        self.assertEqual(count_queries(self.changelist), few)

    def test_stock_and_integrations_of_each_row(self):
        self.add_products(1, 1)
        html = self.changelist().content.decode()
        self.assertIn('С1:&nbsp;1<span class="sw-c" style="--c: #090" title="&lt;b&gt;сверка&lt;/b&gt;">+1</span><br/>', html)
        self.assertNotIn('С3:', html)  # not shown in orders
        reservation = Order.objects.get()
        self.assertIn('С2:&nbsp;1<span class="sw-c" style="--c: #090" title="&lt;b&gt;сверка&lt;/b&gt;">+1</span>'
                      f'<a href="/admin/shop/order/?id__in={reservation.pk}&amp;status=all" class="sw-c" style="--c: magenta" title="резерв">&minus;1</a><br/>', html)
        self.assertIn('Каталог/Машины/Машины</option>', html)
        self.assertIn('&nbsp;USD', html)  # the price in its currency
        # a discount of zero dimmed, in a colour of the theme
        self.assertIn('<span style="color: var(--sw-quiet-fg)">0.00&nbsp;руб</span><br/><span style="color: var(--sw-quiet-fg)">0%</span>', html)
        # each row's form has the product's integrations checked: the newest first, the set has none
        self.assertRegex(html, r'<input type="checkbox" name="form-1-integrations" value="%d"[^>]*checked' % self.integrations[1].pk)
        self.assertNotRegex(html, r'name="form-0-integrations"[^>]*checked')
        self.assertEqual(html.count(' checked>'), 3)  # and the two rows' show_on_sw


class CategoryLabelTests(TestCase):
    """ The admin shows categories by their full paths, which tell those of the same name apart """

    def setUp(self):
        catalog = Category.objects.create(name='Каталог', slug='catalog')
        self.machines = Category.objects.create(name='Машины', slug='machines', parent=catalog)
        self.used = Category.objects.create(name='Машины', slug='used', parent=self.machines)

    def test_paths(self):
        self.assertEqual(list(Category.paths().values()), ['Каталог', 'Каталог/Машины', 'Каталог/Машины/Машины'])
        self.assertEqual(str(self.used), 'Машины')  # elsewhere the name alone

    def test_product_form_reads_the_paths_once(self):
        request = RequestFactory().get('/')
        request.user = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        field = admin_site._registry[Product].get_form(request)().fields['categories']
        with self.assertNumQueries(2):  # the categories, and all their paths
            labels = [label for value, label in field.choices]
        self.assertEqual(labels, ['Каталог', 'Каталог/Машины', 'Каталог/Машины/Машины'])

    def test_autocomplete(self):
        request = RequestFactory().get('/', {'app_label': 'shop', 'model_name': 'product', 'field_name': 'categories', 'term': 'Маш'})
        request.user = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        response = admin_site.autocomplete_view(request)
        self.assertEqual([result['text'] for result in json.loads(response.content)['results']],
                         ['Каталог/Машины', 'Каталог/Машины/Машины'])
        # other models keep their names
        request = RequestFactory().get('/', {'app_label': 'shop', 'model_name': 'productset', 'field_name': 'constituent', 'term': 'Товар'})
        request.user = ShopUser.objects.get()
        add_product(1)
        response = admin_site.autocomplete_view(request)
        self.assertEqual([result['text'] for result in json.loads(response.content)['results']], [str(Product.objects.get())])


class AdminPageTests(TestCase):
    """ Pages of the product admin rendered, and their forms posted back, as a browser would """

    def setUp(self):
        add_marketplace_sites()
        self.admin = admin_site._registry[Product]
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        self.product = add_product(1, ws_cur_price=800, sp_cur_price=700)
        Product.objects.get().save()  # the prices in roubles as save() works them out

    def request(self, data=None, user=None, path='/'):
        """ POST of the data, or GET, by the superuser unless another user is given """
        request = RequestFactory().post(path, data) if data is not None else RequestFactory().get(path)
        request.user = user or self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request._dont_enforce_csrf_checks = True  # as the test client does
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def form_data(self, response, form_id):
        form = FormData(form_id)
        form.feed(response.render().content.decode())
        return form.data


@override_settings(ROOT_URLCONF=__name__)
class ImportedPriceTests(AdminPageTests):
    """
    The product's page saves only what the staff member changed, so that it can be saved while the 1C import runs:
    the prices the import wrote since the page opened stay, see ProductAdminForm
    """

    def open(self):
        return self.form_data(self.admin.change_view(self.request(), str(self.product.pk)), 'product_form')

    def post(self, data, **changes):
        data = {**data, '_continue': 'yes', **{name: [value] for name, value in changes.items()}}
        return self.admin.change_view(self.request(data), str(self.product.pk))

    def imports(self, **prices):
        """ The import's save of the product's prices, see _import1c() """
        product = Product.objects.only('forbid_ws_price_import', 'forbid_price_import', 'cur_code', 'cur_price', 'price', 'ws_price').get()
        for name, value in prices.items():
            setattr(product, name, value)
        product.save()

    def test_saving_while_the_import_runs_keeps_its_prices(self):
        ImportRun.objects.create(file='stock.csv', active=True)
        data = self.open()
        self.imports(cur_price=1500, ws_cur_price=900)
        response = self.post(data, title='Janome 1')
        self.assertEqual(response.status_code, 302)
        product = Product.objects.get()
        self.assertEqual((product.title, product.cur_price, product.price, product.ws_cur_price, product.ws_price, product.sp_cur_price),
                         ('Janome 1', 1500, 1500, 900, 900, 700))
        self.assertEqual(product.num, -1)  # counted again

    def test_a_price_changed_on_the_page_is_saved(self):
        response = self.post(self.open(), cur_price='1200')
        self.assertEqual(response.status_code, 302)
        product = Product.objects.get()
        self.assertEqual((product.cur_price, product.price), (1200, 1200))

    def test_a_price_the_import_changed_too_is_refused_once(self):
        data = self.open()
        self.imports(cur_price=1500)
        response = self.post(data, cur_price='1200')
        self.assertEqual(response.status_code, 200)
        self.assertIn('теперь: 1500.00', response.context_data['adminform'].form.errors['cur_price'][0])
        self.assertEqual(Product.objects.get().cur_price, 1500)
        # the page shown again saves the staff member's price
        response = self.post(self.form_data(response, 'product_form'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Product.objects.get().cur_price, 1200)

    def test_mass_editing_sets_the_price_of_every_product(self):
        """ massadmin posts the first product's page for each product, with the inputs it changes """
        other = add_product(2, cur_price=3000)
        form = ProductAdminForm({**{name: values[-1] for name, values in self.open().items()}, 'code': 'p2', 'cur_price': '1200',
                                 '_mass_change': 'cur_price'}, instance=other)
        self.assertNotIn('cur_price', form.errors)
        self.assertEqual(form.cleaned_data['cur_price'], 1200)


@override_settings(ROOT_URLCONF=__name__)
class SearchKeywordsTests(AdminPageTests):
    """ The words for the search, on the product's page but in a table of their own, see ProductSearchData """
    def page(self, data=None, user=None):
        return self.admin.change_view(self.request(data, user=user), str(self.product.pk))

    def test_saved_with_the_product(self):
        data = self.form_data(self.page(), 'product_form')
        self.assertEqual(self.page({**data, '_continue': 'yes'}).status_code, 302)
        self.assertFalse(ProductSearchData.objects.filter(keywords_locked=True).exists())  # not changed
        self.assertEqual(self.page({**data, '_continue': 'yes', 'search_keywords': ['для кожи']}).status_code, 302)
        self.assertEqual(ProductSearchData.objects.values_list('product', 'keywords', 'keywords_locked').get(), (1, 'для кожи', True))
        self.assertEqual(self.form_data(self.page(), 'product_form')['search_keywords'], ['для кожи'])

    def test_shown_to_those_who_only_view_products(self):
        ProductSearchData.objects.create(product=self.product, keywords='для кожи')
        manager = ShopUser.objects.create(phone='+79990000001', is_staff=True)
        manager.user_permissions.add(Permission.objects.get(content_type__app_label='shop', codename='view_product'))
        self.assertIn('для кожи', self.page(user=manager).render().content.decode())
        ProductSearchData.objects.all().delete()
        self.assertEqual(self.page(user=manager).render().status_code, 200)


@override_settings(ROOT_URLCONF=__name__)
class PackFactorTests(AdminPageTests):
    """ A pack holds one product at least: the storefronts' baskets take a product sold in packs by whole packs """

    def post(self, data, pack_factor):
        return self.admin.change_view(self.request({**data, '_continue': 'yes', 'pack_factor': [pack_factor]}), str(self.product.pk))

    def test_a_pack_of_less_than_one_is_refused(self):
        data = self.form_data(self.admin.change_view(self.request(), str(self.product.pk)), 'product_form')
        for pack_factor in ('0', '-2'):
            response = self.post(data, pack_factor)
            self.assertEqual(response.status_code, 200, pack_factor)
            self.assertIn('pack_factor', response.context_data['adminform'].form.errors)
        self.assertEqual(Product.objects.get().pack_factor, 1)
        self.assertEqual(self.post(data, '6').status_code, 302)
        self.assertEqual(Product.objects.get().pack_factor, 6)


@override_settings(ROOT_URLCONF=__name__)
class StockPageTests(AdminPageTests):
    """ The product's stock, where staff correct it, see ProductAdmin.stock_view() """

    def setUp(self):
        super().setUp()
        self.suppliers = [Supplier.objects.create(code=f'С{i}', code1c=f's{i}', name=f'Склад {i}', order=i) for i in range(1, 4)]
        Stock.objects.create(product=self.product, supplier=self.suppliers[0], quantity=5)
        Stock.objects.create(product=self.product, supplier=self.suppliers[1], correction=2, reason='витрина')
        self.manager = ShopUser.objects.create(phone='+79990000001', is_staff=True)

    def grant(self, *codenames):
        self.manager.user_permissions.add(*Permission.objects.filter(content_type__app_label='shop', codename__in=codenames))
        self.manager = ShopUser.objects.get(pk=self.manager.pk)  # without the cached permissions

    def open(self, user=None):
        return self.admin.stock_view(self.request(user=user), self.product.pk)

    def post(self, data, user=None, **changes):
        request = self.request({**data, **{name: [value] for name, value in changes.items()}}, user=user, path='/?_popup=1')
        return request, self.admin.stock_view(request, self.product.pk)

    def stock(self):
        return {stock.supplier.code: (stock.quantity, stock.correction, stock.reason)
                for stock in Stock.objects.select_related('supplier').order_by('supplier__order')}

    def test_corrections_are_saved_and_the_stock_counted_again(self):
        data = self.form_data(self.open(), 'stock_form')
        self.assertEqual(data['stock-1-correction'], ['2.0'])
        Stock.objects.filter(supplier=self.suppliers[0]).update(quantity=7)  # what an import did meanwhile
        request, response = self.post(data, **{'stock-0-correction': '-1', 'stock-0-reason': 'брак',
                                               'new-supplier': str(self.suppliers[2].pk), 'new-correction': '3'})
        self.assertEqual((response.status_code, response['Location']), (302, '/?_popup=1'))
        self.assertEqual(self.stock(), {'С1': (7, -1, 'брак'), 'С2': (0, 2, 'витрина'), 'С3': (0, 3, '')})
        product = Product.objects.get()
        self.assertEqual(product.num, -1)
        self.assertEqual(LogEntry.objects.get().get_change_message(), 'Изменено коррекция и причина у запас “С1“. Добавлен запас “С3“.')

    def test_nothing_is_saved_while_the_import_runs(self):
        data = self.form_data(self.open(), 'stock_form')
        ImportRun.objects.create(file='stock.csv', active=True)
        self.assertIn('Идёт импорт склада', self.open().render().content.decode())
        request, response = self.post(data, **{'stock-0-correction': '-1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([str(message) for message in request._messages],
                         ['Коррекция невозможна во время импорта склада, попробуйте позже.'])
        self.assertEqual(self.stock()['С1'], (5, 0, ''))

    def test_a_row_gone_since_the_page_opened_is_not_saved(self):
        data = self.form_data(self.open(), 'stock_form')
        Stock.objects.filter(supplier=self.suppliers[1]).delete()
        request, response = self.post(data, **{'stock-0-correction': '-1'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('Запаса у этого поставщика больше нет', response.render().content.decode())
        self.assertEqual(self.stock(), {'С1': (5, 0, '')})

    def test_the_product_page_links_it_for_those_who_correct_stock(self):
        def links():
            response = self.admin.change_view(self.request(user=self.manager), str(self.product.pk)).render()
            return f'/admin/shop/product/{self.product.pk}/stock/?_popup=1' in response.content.decode()  # a dialog
        self.grant('view_product', 'change_product')
        self.assertFalse(links())
        self.grant('change_stock')
        self.assertTrue(links())

    def test_popup_has_no_admin_header(self):
        def page(path):
            return self.admin.stock_view(self.request(path=path), self.product.pk).render().content.decode()
        self.assertIn('id="header"', page('/'))
        content = page('/?_popup=1')
        self.assertNotIn('id="header"', content)
        self.assertIn('class="popup', content)

    def test_permissions(self):
        self.grant('view_product', 'change_product')
        self.assertEqual(list(self.form_data(self.open(self.manager), 'stock_form')), ['csrfmiddlewaretoken'])  # shown, not edited
        with self.assertRaises(PermissionDenied):
            self.post({'stock-TOTAL_FORMS': '0', 'stock-INITIAL_FORMS': '0'}, user=self.manager)
        self.grant('change_stock')
        data = self.form_data(self.open(self.manager), 'stock_form')
        self.assertNotIn('new-supplier', data)  # adding takes add_stock
        request, response = self.post(data, user=self.manager, **{'stock-0-correction': '1'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.stock()['С1'], (5, 1, ''))

    def corrections(self, sort=None):
        """ The stock correction page sorted by the column, the titles of its rows in their order """
        response = self.admin.stock_correction_view(self.request(path=f'/?o={sort}' if sort else '/'))
        html = response.render().content.decode()
        return sorted((title for title in ('Товар 1', 'Товар 2', 'Товар 3') if title in html), key=html.index), html

    def test_corrections_sort_by_the_columns_of_the_page_only(self):
        for pk, correction in ((3, -1), (2, 4)):
            Stock.objects.create(product=add_product(pk), supplier=self.suppliers[2], correction=correction, reason='счёт')
        titles, html = self.corrections()
        self.assertEqual(titles, ['Товар 1', 'Товар 2', 'Товар 3'])  # by title
        self.assertEqual(self.corrections('correction')[0], ['Товар 3', 'Товар 1', 'Товар 2'])
        # anything else, a name the model doesn't have or a path through many rows, sorts by title too
        for sort in ('nonsense', 'product__sites__order__id', '-correction'):
            with self.subTest(sort=sort):
                self.assertEqual(self.corrections(sort)[0], ['Товар 1', 'Товар 2', 'Товар 3'])

    def test_corrections_take_the_same_queries_however_many_rows(self):
        def page():
            return self.admin.stock_correction_view(self.request()).render()
        few = count_queries(page)
        for pk in range(2, 6):
            Stock.objects.create(product=add_product(pk), supplier=self.suppliers[2], correction=1)
        self.assertEqual(count_queries(page), few)


@override_settings(ROOT_URLCONF=__name__)
class InStockFilterTests(AdminPageTests):
    """ The list's filter by stock, which counts the stock of products whose stock is reset first """

    def test_products_in_stock_and_out_of_it(self):
        supplier = Supplier.objects.create(code='С1', code1c='s1', name='Склад', order=1, count_in_stock=Supplier.COUNT_STOCK)
        add_product(2, num=0)
        Stock.objects.create(product=add_product(3, num=-1), supplier=supplier, quantity=2)
        add_product(4, num=-1)
        for value, ids in (('1', [1, 3]), ('0', [2, 4]), ('', [1, 2, 3, 4])):
            with self.subTest(instock=value):
                response = self.admin.changelist_view(self.request(path=f'/?instock={value}' if value else '/'))
                self.assertEqual(sorted(product.pk for product in response.context_data['cl'].result_list), ids)
        self.assertEqual(dict(Product.objects.filter(pk__in=(3, 4)).values_list('pk', 'num')), {3: 2, 4: 0})


@override_settings(ROOT_URLCONF=__name__)
class ListQueryTests(AdminPageTests):
    def products(self, query):
        response = self.admin.changelist_view(self.request(path=f'/?{query}'))
        return sorted(product.pk for product in response.context_data['cl'].result_list)

    def test_gtin_search_keeps_the_filters(self):
        add_product(2, num=0, gtins=['4600000000001'])
        add_product(3, num=5, gtins=['4600000000001'])
        self.assertEqual(self.products('q=4600000000001'), [2, 3])
        self.assertEqual(self.products('q=4600000000001&instock=1'), [3])

    def test_integration_that_is_not_a_number_is_a_wrong_query(self):
        site = Site.objects.get_current()
        Integration.objects.create(name='Фид', code='feed', source_site=site, target_site=site)  # the filter is shown
        response = self.admin.changelist_view(self.request(path='/?integration=feed'))
        self.assertEqual((response.status_code, response.url), (302, '/?e=1'))


@override_settings(ROOT_URLCONF=__name__)
class ReviewListTests(AdminPageTests):
    def setUp(self):
        super().setUp()
        self.admin = admin_site._registry[ProductReview]

    def reviews(self, *pks, user=None, deleted=False):
        """ Reviews of products with these ids, which exist unless deleted """
        content_type = ContentType.objects.get_for_model(Product)
        for pk in pks:
            if not deleted and not Product.objects.filter(pk=pk).exists():
                add_product(pk)
            ProductReview.objects.create(content_type=content_type, object_pk=str(pk), site=Site.objects.get_current(),
                                         user=user, rating=5, comment='Хорошо', submit_date=timezone.now(), is_public=True)

    def page(self):
        return self.admin.changelist_view(self.request()).render()

    def test_products_and_users_of_a_page_in_one_query(self):
        self.reviews(1, 2, user=self.staff)
        few = count_queries(self.page)
        self.reviews(3, 4, 5, user=ShopUser.objects.create(phone='+79990000001'))
        self.assertEqual(count_queries(self.page), few)
        self.assertContains(self.page(), '/products/p3/#r')

    def test_review_of_a_deleted_product_has_no_link(self):
        self.reviews(1)
        self.reviews(2, deleted=True)
        html = self.page().content.decode()
        self.assertIn('/products/p1/#r', html)
        self.assertNotIn('/products/p2/', html)


@override_settings(ROOT_URLCONF=__name__)
class AddIntegrationsActionTests(AdminPageTests):
    """ The list's actions that put the selected products in the integrations checked in their dialog, or take them out """

    def setUp(self):
        super().setUp()
        site = Site.objects.get_current()
        ozon = Site.objects.get(domain='ozon.ru')
        self.feed = Integration.objects.create(name='Фид', code='feed', source_site=site, target_site=site, enabled=True)
        self.ozon = Integration.objects.create(name='Озон', code='ozon', source_site=ozon, target_site=site, enabled=True)
        # not in the dialog, as not in the list's checkboxes
        Integration.objects.create(name='Выключена', code='off', source_site=site, target_site=site)
        Integration.objects.create(name='Все товары', code='all', source_site=site, target_site=site, enabled=True, output_all=True)
        add_product(2, num=0)
        add_product(3)
        self.product.integrations.add(self.feed, through_defaults={'price': 500})

    def dialog(self, path='/', action='add_integrations_action', **data):
        """ The dialog that the action chosen in the list opens, and what it posts back with the integrations checked """
        response = self.admin.changelist_view(self.request({'action': action, 'index': '0', **data}, path=path))
        self.assertEqual(response.status_code, 200)
        return response, self.form_data(response, 'product_form')

    def apply(self, data, integrations, path='/'):
        request = self.request({**data, 'integrations': [str(integration.pk) for integration in integrations], 'apply': 'Добавить'}, path=path)
        response = self.admin.changelist_view(request)
        return response, [str(message) for message in request._messages]

    def links(self):
        return {(link.product_id, link.integration.name): (link.price, link.notify_stock)
                for link in ProductIntegration.objects.select_related('integration')}

    def test_selected_products_are_added(self):
        response, data = self.dialog(_selected_action=['1', '2'], select_across='0')
        html = response.render().content.decode()
        self.assertIn('<li aria-current="page">Добавить в интеграции товаров: 2</li>', html)  # styled breadcrumbs
        self.assertEqual(sorted(data['_selected_action']), ['1', '2'])
        self.assertEqual(sorted(re.findall(r'name="integrations" value="\d+"[^>]*>\s*([^<]+)</label>', html)), ['Озон', 'Фид'])
        response, notices = self.apply(data, [self.feed, self.ozon])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(notices, ['Добавлено в интеграции (Озон, Фид) товаров: 2.'])  # by name
        # the price there kept, the stock of a product new on Ozon to send
        self.assertEqual(self.links(), {(1, 'Фид'): (500, False), (1, 'Озон'): (0, True), (2, 'Фид'): (0, False), (2, 'Озон'): (0, True)})
        self.assertEqual(dict(Product.objects.values_list('pk', 'num')), {1: -1, 2: -1, 3: 5})
        self.assertEqual(sorted((entry.object_id, entry.get_change_message()) for entry in LogEntry.objects.all()),
                         [('1', 'Добавлен внешняя интеграция “Озон“.'),
                          ('2', 'Добавлен внешняя интеграция “Озон“. Добавлен внешняя интеграция “Фид“.')])

    def test_no_integration_checked(self):
        response, data = self.dialog(_selected_action=['2'], select_across='0')
        response, notices = self.apply(data, [])
        self.assertEqual(response.status_code, 200)
        self.assertIn('Обязательное поле', response.render().content.decode())
        self.assertEqual(len(self.links()), 1)

    def test_all_products_the_filter_selects(self):
        """ They are found by the filter again, rather than posted one by one """
        response, data = self.dialog(path='/?instock=1', _selected_action=['1'], select_across='1')
        self.assertEqual((data['select_across'], data['_selected_action']), (['1'], ['0']))
        self.assertIn('товаров: 2', response.render().content.decode())
        response, notices = self.apply(data, [self.feed], path='/?instock=1')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(notices, ['Добавлено в интеграции (Фид) товаров: 1.'])  # the first one is there already
        self.assertEqual(set(self.links()), {(1, 'Фид'), (3, 'Фид')})

    def test_selected_products_are_removed(self):
        wb = Integration.objects.create(name='WB', code='wb', source_site=Site.objects.get(domain='wildberries.ru'),
                                        target_site=Site.objects.get_current(), uses_api=True, enabled=True, settings={'warehouse_id': 7})
        self.product.integrations.add(self.ozon, through_defaults={'price': 0})
        self.product.integrations.add(wb, through_defaults={'price': 0, 'meta': {'chrtID': 42}})  # its stock sent there
        Product.objects.get(pk=2).integrations.add(self.ozon, through_defaults={'price': 0})
        Product.objects.get(pk=3).integrations.add(self.feed, through_defaults={'price': 0})
        response, data = self.dialog(action='remove_integrations_action', _selected_action=['1', '2'], select_across='0')
        self.assertIn('Убрать из интеграций товаров: 2', response.render().content.decode())
        with mock.patch('integrations.wb.signals.zero_out_stocks') as zero_out, self.captureOnCommitCallbacks(execute=True):
            response, notices = self.apply(data, [self.feed, wb])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(notices, ['Убрано из интеграций (WB, Фид) товаров: 1.'])  # the second one is in neither
        self.assertEqual(set(self.links()), {(1, 'Озон'), (2, 'Озон'), (3, 'Фид')})
        # its stock zeroed at the warehouse of Wildberries
        zero_out.s.assert_called_once_with([42], 'wb', target_site_id=wb.target_site_id)
        self.assertEqual([entry.get_change_message() for entry in LogEntry.objects.filter(object_id='1')],
                         ['Удален внешняя интеграция “WB“. Удален внешняя интеграция “Фид“.'])
        self.assertEqual(Product.objects.get(pk=1).num, 5)  # its stock left as it is


@override_settings(ROOT_URLCONF=__name__, IMPORT_EXPORT_TMP_STORAGE_CLASS='import_export.tmp_storages.CacheStorage')
class ImportTests(AdminPageTests):
    """
    The import matches the file's rows to products by the field chosen in its form, and the confirmation carries the
    choice. The uploaded file waits in the cache rather than in the temporary directory.
    """

    def setUp(self):
        super().setUp()
        Product.objects.filter(pk=1).update(article='A-1', partnumber='PN-1', gtin='4600000000017')
        add_product(2)  # article, partnumber and gtin blank

    def import_page(self):
        return self.form_data(self.admin.import_action(self.request()), None)  # its form has no id, the logout form has

    def upload(self, csv, id_field):
        """ The preview of the file, with the confirmation form unless the file has errors """
        formats = [str(i) for i, file_format in enumerate(self.admin.get_import_formats()) if file_format().get_title() == 'csv']
        data = {**self.import_page(), 'format': formats, 'id_field': [id_field],
                'import_file': SimpleUploadedFile('products.csv', csv.encode(), 'text/csv')}
        return self.admin.import_action(self.request(data))

    def confirm(self, preview, **changes):
        data = {**self.form_data(preview, None), **{name: [value] for name, value in changes.items()}}
        return self.admin.process_import(self.request(data))

    def titles(self):
        return dict(Product.objects.values_list('pk', 'title'))

    def test_page_offers_the_fields(self):
        self.assertEqual(self.import_page()['id_field'], ['id'])

    def test_rows_matched_by_the_chosen_field(self):
        for id_field, value in (('id', '1'), ('code', 'p1'), ('article', 'A-1'), ('partnumber', 'PN-1'), ('gtin', '4600000000017')):
            with self.subTest(id_field=id_field):
                preview = self.upload(f'{id_field},title\n{value},Найден по {id_field}\n', id_field)
                self.assertEqual(self.form_data(preview, None)['id_field'], [id_field])
                self.assertEqual(self.confirm(preview).status_code, 302)
                self.assertEqual(self.titles(), {1: f'Найден по {id_field}', 2: 'Товар 2'})

    def test_row_without_a_value_refused(self):
        """ It would otherwise match a product whose field is blank """
        content = self.upload('article,title\n,Без кода\n', 'article').render().content.decode()
        self.assertIn('В строке нет значения поля article, по которому ищутся товары', content)
        self.assertNotIn('process_import', content)  # no confirmation form
        self.assertEqual(self.titles(), {1: 'Товар 1', 2: 'Товар 2'})

    def test_confirmation_refuses_a_field_not_offered(self):
        preview = self.upload('code,title\np1,Найден по названию\n', 'code')
        self.assertEqual(self.form_data(preview, None)['id_field'], ['code'])
        self.assertEqual(self.confirm(preview, id_field='title').status_code, 200)  # the form again, with its error
        self.assertEqual(self.titles(), {1: 'Товар 1', 2: 'Товар 2'})


@override_settings(ROOT_URLCONF=__name__)
class CloneTests(TestCase):
    """ A copy of a product under a new code, made in a popup """

    def setUp(self):
        add_marketplace_sites()
        with connection.cursor() as cursor:  # the fixtures give products their ids
            cursor.execute("SELECT setval(pg_get_serial_sequence('shop_product', 'id'), 100)")
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media)
        patcher = override_settings(MEDIA_ROOT=media)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.product = add_product(1, title='Janome')
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)

    def clone(self, code='copy'):
        request = RequestFactory().post('/', {'product_code': code})
        request.user = self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request._dont_enforce_csrf_checks = True
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        response = admin_site._registry[Product].clone_form(request, self.product.pk)
        return response.render() if hasattr(response, 'render') else response

    def test_product_without_images(self):
        self.assertIn(b'dismissPopupAndReload', self.clone().content)
        copy = Product.objects.get(code='copy')
        self.assertEqual((copy.title, copy.image.name, copy.big_image.name), ('Janome', '', ''))

    def test_images_are_copied_and_missing_files_skipped(self):
        self.product.image.save('janome.png', ContentFile(b'image'))
        self.product.big_image.save('janome-big.png', ContentFile(b'big'))
        ProductImage(product=self.product, order=1).image.save('side.png', ContentFile(b'side'))
        gone = ProductImage(product=self.product, order=2)
        gone.image.save('gone.png', ContentFile(b'gone'))
        gone.image.storage.delete(gone.image.name)
        self.assertIn(b'dismissPopupAndReload', self.clone().content)
        copy = Product.objects.get(code='copy')
        self.assertEqual((copy.image.read(), copy.big_image.read()), (b'image', b'big'))
        self.assertNotEqual(copy.image.name, self.product.image.name)
        self.assertEqual([image.image.read() for image in copy.images.order_by('order')], [b'side'])

    def test_failed_copy_leaves_nothing(self):
        ProductImage(product=self.product, order=1).image.save('side.png', ContentFile(b'side'))
        # fails once the copy is saved, at its gallery
        with mock.patch('shop.admin.product.ProductImage', side_effect=RuntimeError('broken')):
            response = self.clone()
        self.assertIn('broken', response.content.decode())
        self.assertFalse(Product.objects.filter(code='copy').exists())

    def test_set_is_priced_from_its_parts(self):
        for pk, price in ((2, 600), (3, 200)):
            ProductSet.objects.create(declaration=self.product, constituent=add_product(pk, price=price))
        self.assertIn(b'dismissPopupAndReload', self.clone().content)
        self.assertEqual(Product.objects.get(code='copy').price, 800)  # not its own 1000, saved before its parts
        self.assertEqual(sorted(Product.objects.get(code='copy').constituents.values_list('pk', flat=True)), [2, 3])

    def test_relations_and_parts_keep_their_details(self):
        gift, needles = add_product(2), add_product(3, price=300)
        ProductRelation.objects.create(parent_product=self.product, child_product=gift, kind=ProductRelation.KIND_GIFT)
        ProductRelation.objects.create(parent_product=self.product, child_product=needles, kind=ProductRelation.KIND_ACCESSORY)
        ProductSet.objects.create(declaration=self.product, constituent=needles, quantity=3, discount=10)
        self.assertIn(b'dismissPopupAndReload', self.clone().content)
        copy = Product.objects.get(code='copy')
        self.assertEqual(sorted(ProductRelation.objects.filter(parent_product=copy).values_list('child_product', 'kind')),
                         [(2, ProductRelation.KIND_GIFT), (3, ProductRelation.KIND_ACCESSORY)])
        self.assertEqual(list(ProductSet.objects.filter(declaration=copy).values_list('constituent', 'quantity', 'discount')),
                         [(3, 3, 10)])
        self.assertEqual(copy.price, 810)  # three needles at 270, priced as the original is
        self.assertEqual(copy.price, Product.objects.get(pk=self.product.pk).price)

    def test_code_longer_than_products_take(self):
        response = self.clone('x' * 21)
        self.assertIn('product_code', response.context_data['form'].errors)
        self.assertEqual(Product.objects.count(), 1)

    def test_code_taken(self):
        self.assertIn('Товар с таким кодом уже существует', self.clone(self.product.code).content.decode())
        self.assertEqual(Product.objects.count(), 1)
