"""
The product admin beyond what Django does: saving a product, the list of products, how categories are labelled and
copying a product. See settings.py on how to run.
"""
import json
import shutil
import tempfile
from unittest import mock

from django.contrib.admin.sites import site as admin_site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core.files.base import ContentFile
from django.db import connection
from django.forms.utils import ErrorDict
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path
from django.utils import timezone

from shop.admin.forms import ProductAdminForm
from shop.models import Category, Currency, ImportRun, Integration, Order, OrderItem, Product, ProductImage, ProductSet, ShopUser, \
    Stock, Supplier
from shop.tasks.workflow import post_update_product

from .clients import add_storefront_key, count_queries
from .fixtures import add_catalog, add_marketplace_sites, add_product

# The admin is served by a process of its own (ADMIN=True), its views and templates need its URLs
urlpatterns = [path('admin/', admin_site.urls)]


class ProductSaveTests(TestCase):
    def test_update_task_is_queued_after_commit(self):
        """
        The task reads the sites that save_related() sets after save_model(). Queued inside the admin's transaction,
        the worker could read the old ones, and its insert of the task's row waited for that transaction.
        """
        add_marketplace_sites()  # integrations look them up when a product is saved
        product = add_product(1)
        with mock.patch.object(post_update_product, 'delay') as delay:
            with self.captureOnCommitCallbacks(execute=True):
                admin_site._registry[Product].save_model(RequestFactory().post('/'), product, form=None, change=True)
                delay.assert_not_called()
            delay.assert_called_once_with(1, 'admin')

    def test_sites_are_those_whose_catalogs_have_its_categories(self):
        add_marketplace_sites()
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
        self.integrations = [Integration.objects.create(name='Канал %d' % i, utm_source='u%d' % i, source_site=site,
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


class ImportGuardTests(TestCase):
    """ No product is saved while the 1C import replaces prices and stock, see ImportRun """

    def setUp(self):
        self.product = add_product(1)

    def clean(self):
        form = ProductAdminForm(instance=self.product)
        form.cleaned_data, form._errors = {}, ErrorDict()  # as full_clean() leaves them for clean()
        form.clean()
        return form.non_field_errors()

    def test_saving_waits_for_a_live_run_only(self):
        self.assertEqual(self.clean(), [])
        run = ImportRun.objects.create(file='stock.csv', active=True)
        self.assertEqual(self.clean(), ['Сохранение невозможно во время импорта склада, попробуйте позже.'])
        ImportRun.objects.filter(pk=run.pk).update(started_at=timezone.now() - ImportRun.STALE)
        self.assertEqual(self.clean(), [])  # its worker died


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

    def test_code_taken(self):
        self.assertIn('Товар с таким кодом уже существует', self.clone(self.product.code).content.decode())
        self.assertEqual(Product.objects.count(), 1)
