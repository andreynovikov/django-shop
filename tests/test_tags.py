"""
Tags of customers and products (shop.Tag): those an accepted order and staff give customers, the admin's lists,
filters and product copies, the API's tag strings and the migration from the strings of the old tag fields.
See settings.py on how to run.
"""
import io
import shutil
import tempfile

from django.contrib.admin import helpers
from django.contrib.admin.sites import site as admin_site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import path

from import_export.formats.base_formats import XLSX

from shop.admin.forms import ProductExportForm
from shop.admin.product import ProductResource
from shop.models import Category, Integration, Order, Product, ShopUser, Tag

from .clients import StorefrontClient, add_storefront_key, api_reader, count_queries
from .fixtures import add_catalog, add_marketplace_sites, add_product

urlpatterns = [path('admin/', admin_site.urls)]

BEFORE = ('shop', '0285_tag')
AFTER = ('shop', '0287_remove_tags_text')


def names(tagged):
    return sorted(tag.name for tag in tagged.tags.all())


def counts():
    return dict(Tag.objects.values_list('name', 'count'))


class Base(TestCase):
    def setUp(self):
        add_marketplace_sites()  # saving a product put in an order looks them up
        self.site = Site.objects.get_current()
        self.user = ShopUser.objects.create(phone='+79161234567', name='Покупатель')
        self.machine = add_product(1, title='Janome')
        self.machine.tags.add(*Tag.named(['Janome', 'швейная машина']))
        self.needles = add_product(2, title='Иглы')
        self.needles.tags.add(*Tag.named(['иглы']))

    def order(self, *products, user=None, **fields):
        order = Order.objects.create(user=user or self.user, site=self.site, **fields)
        for product in products:
            order.items.create(product=product, product_price=1000, quantity=1)
        return order

    def accept(self, order, *added):
        """ The order accepted, and products added to it after it, as the admin saves the items """
        with self.captureOnCommitCallbacks(execute=True):
            order.status = Order.STATUS_ACCEPTED
            order.save()
            for product in added:
                order.items.create(product=product, product_price=1000, quantity=1)


class OrderTests(Base):
    def test_accepted_order_gives_the_buyer_the_tags_of_its_products(self):
        self.user.tags.add(*Tag.named(['janome']))  # the product's tag, in another case
        order = self.order(self.machine)
        self.accept(order, self.needles)
        self.assertEqual(names(self.user), ['Janome', 'иглы', 'швейная машина'])
        self.assertEqual(counts(), {'Janome': 2, 'швейная машина': 2, 'иглы': 2})

    def test_only_on_acceptance(self):
        order = self.order(self.machine)
        with self.captureOnCommitCallbacks(execute=True):
            order.status = Order.STATUS_COLLECTED
            order.save()
        self.assertEqual(names(self.user), [])
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_ACCEPTED)
        order.refresh_from_db()
        with self.captureOnCommitCallbacks(execute=True):
            order.manager_comment = 'Позвонить'
            order.save()  # an accepted order saved again
        self.assertEqual(names(self.user), [])

    def test_marketplace_buyer_gets_no_tags(self):
        market = Site.objects.create(domain='market.yandex.ru', name='Яндекс Маркет')
        integration = Integration.objects.create(name='Маркет', utm_source='beru', source_site=market, target_site=self.site,
                                                 output_template='beru', uses_api=True, enabled=True, settings={'ym_campaign': 1})
        self.accept(self.order(self.machine, integration=integration))
        self.assertEqual(names(self.user), [])


class CommandTests(Base):
    """ apply_order_tags, which gives the buyers of past orders the tags acceptance would have """

    def run_command(self, *args):
        out = io.StringIO()
        call_command('apply_order_tags', *args, stdout=out)
        return out.getvalue()

    def test_buyers_of_past_orders_get_the_tags(self):
        other = ShopUser.objects.create(phone='+79161234568')
        skipped = ShopUser.objects.create(phone='+79161234569')
        market = Site.objects.create(domain='market.yandex.ru', name='Яндекс Маркет')
        integration = Integration.objects.create(name='Маркет', utm_source='beru', source_site=market, target_site=self.site,
                                                 output_template='beru', uses_api=True, enabled=True, settings={'ym_campaign': 1})
        for user, product, status, fields in (
            (self.user, self.machine, Order.STATUS_FINISHED, {}),
            (self.user, self.needles, Order.STATUS_SENT, {}),
            (other, self.needles, Order.STATUS_COLLECTED, {}),
            (skipped, self.machine, Order.STATUS_NEW, {}),
            (skipped, self.machine, Order.STATUS_CANCELED, {}),
            (skipped, self.needles, Order.STATUS_DONE, {'integration': integration}),
        ):
            Order.objects.filter(pk=self.order(product, user=user, **fields).pk).update(status=status)
        other.tags.add(*Tag.named(['иглы']))  # has it already

        self.assertEqual(self.run_command().splitlines(), [
            'Janome: 1', 'иглы: 1', 'швейная машина: 1', '3 tags for 1 buyers; run with --apply to add them'])
        self.assertEqual(names(self.user), [])
        self.assertEqual(self.run_command('--apply').splitlines()[-1], 'Added 3 tags for 1 buyers')
        self.assertEqual(names(self.user), ['Janome', 'иглы', 'швейная машина'])
        self.assertEqual([names(other), names(skipped)], [['иглы'], []])
        self.assertEqual(counts(), {'Janome': 2, 'швейная машина': 2, 'иглы': 3})
        self.assertEqual(self.run_command('--apply').splitlines(), ['Added 0 tags for 0 buyers'])


@override_settings(ROOT_URLCONF=__name__)
class AdminTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)

    def request(self, data=None, query=None):
        request = RequestFactory().post('/', data) if data is not None else RequestFactory().get('/', query)
        request.user = self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request._dont_enforce_csrf_checks = True
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def test_action_tags_the_buyers_of_the_orders(self):
        other = ShopUser.objects.create(phone='+79161234568')
        untouched = ShopUser.objects.create(phone='+79161234569')
        orders = [self.order(), self.order(), self.order(user=other)]
        self.order(user=untouched)
        admin = admin_site._registry[Order]
        queryset = Order.objects.filter(pk__in=[order.pk for order in orders])
        form = admin.order_set_user_tag_action(self.request({helpers.ACTION_CHECKBOX_NAME: [orders[0].pk]}), queryset)
        self.assertEqual(form.status_code, 200)
        self.assertIn('data-tagulous', form.render().content.decode())
        request = self.request({helpers.ACTION_CHECKBOX_NAME: [order.pk for order in orders], 'set_user_tag': '1',
                                'tags': 'JANOME, Новый год 2027'})
        self.assertEqual(admin.order_set_user_tag_action(request, queryset).status_code, 302)
        self.assertEqual([str(message) for message in request._messages],
                         ['Теги Janome, Новый год 2027 добавлены покупателям: 2'])
        for user in (self.user, other):
            self.assertEqual(names(user), ['Janome', 'Новый год 2027'])
        self.assertEqual(names(untouched), [])
        self.assertEqual(counts()['Janome'], 3)

    def test_merged_tags_are_deleted(self):
        other = ShopUser.objects.create(phone='+79161234568')
        target, spelled, reversed_ = Tag.named(['вязальные акс', 'вяз акс', 'акс вяз'])
        self.user.tags.add(target, spelled)
        other.tags.add(spelled, reversed_)
        self.machine.tags.add(spelled)
        selected = [target.pk, spelled.pk, reversed_.pk]
        request = self.request({helpers.ACTION_CHECKBOX_NAME: selected, 'merge': '1', 'merge_to': target.pk})
        response = admin_site._registry[Tag].merge_tags(request, Tag.objects.filter(pk__in=selected))
        self.assertEqual(response.status_code, 302)
        self.assertEqual([names(self.user), names(other)], [['вязальные акс'], ['вязальные акс']])
        self.assertEqual(names(self.machine), ['Janome', 'вязальные акс', 'швейная машина'])
        self.assertEqual(counts(), {'Janome': 1, 'швейная машина': 1, 'иглы': 1, 'вязальные акс': 3})

    def test_customer_list_shows_filters_and_finds_tags(self):
        admin = admin_site._registry[ShopUser]
        self.user.tags.add(*Tag.named(['Janome', 'Новый год']))
        ShopUser.objects.create(phone='+79161234568')

        def changelist(**query):
            response = admin.changelist_view(self.request(query=query)).render()
            return response, [user.phone for user in response.context_data['cl'].result_list]

        response, phones = changelist(tag='janome')
        self.assertEqual(phones, [self.user.phone])
        self.assertIn('&quot;Новый год&quot;, Janome', response.content.decode())
        self.assertEqual(changelist(q='новый')[1], [self.user.phone])
        queries = count_queries(lambda: admin.changelist_view(self.request(query={})).render())
        for index in range(5):
            ShopUser.objects.create(phone=f'+7916000000{index}').tags.add(*Tag.named([f'тег {index}']))
        self.assertEqual(count_queries(lambda: admin.changelist_view(self.request(query={})).render()), queries)

    def test_copied_product_keeps_its_tags(self):
        with connection.cursor() as cursor:  # the fixtures give products their ids
            cursor.execute("SELECT setval(pg_get_serial_sequence('shop_product', 'id'), 100)")
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media)
        with override_settings(MEDIA_ROOT=media):
            self.machine.image.save('janome.png', ContentFile(b'image'))
            self.machine.big_image.save('janome-big.png', ContentFile(b'image'))
            admin = admin_site._registry[Product]
            response = admin.clone_form(self.request({'product_code': 'copy'}), self.machine.pk)
        self.assertIn(b'dismissPopupAndReload', response.content)
        self.assertEqual(names(Product.objects.get(code='copy')), ['Janome', 'швейная машина'])
        self.assertEqual(names(Product.objects.get(pk=self.machine.pk)), ['Janome', 'швейная машина'])
        self.assertEqual(counts()['Janome'], 2)

    def test_products_export_and_import_tag_strings(self):
        self.assertIn(('tags', 'Теги'), ProductExportForm(formats=[XLSX], resources=[ProductResource]).fields['product_fields'].choices)
        dataset = ProductResource(product_fields=['id', 'tags']).export(Product.objects.filter(pk=self.machine.pk))
        self.assertEqual(dataset.dict, [{'id': str(self.machine.pk), 'tags': '"швейная машина", Janome'}])
        dataset.dict = [{'id': self.machine.pk, 'tags': 'Janome, "оверлок 4 нити"'}]
        result = ProductResource().import_data(dataset, raise_errors=True)
        self.assertFalse(result.has_errors())
        self.assertEqual(names(Product.objects.get(pk=self.machine.pk)), ['Janome', 'оверлок 4 нити'])


class APITests(Base):
    def test_product_tags_are_a_string(self):
        add_storefront_key()
        self.machine.sites.set([self.site])
        self.machine.categories.set([Category.objects.create(name='Машины', slug='machines', parent=add_catalog())])
        response = StorefrontClient().get(f'/api/v0/products/{self.machine.pk}/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['tags'], '"швейная машина", Janome')

    def test_customer_tags_are_a_string(self):
        self.user.tags.add(*Tag.named(['Janome']))
        _, client = api_reader('api_read_users')
        tags = {user['phone']: user['tags'] for user in client.get('/api/v0/users/').json()['results']}
        self.assertEqual(tags[self.user.phone], 'Janome')
        queries = count_queries(lambda: client.get('/api/v0/users/'))
        for index in range(5):
            ShopUser.objects.create(phone=f'+7916000000{index}').tags.add(*Tag.named([f'тег {index}']))
        self.assertEqual(count_queries(lambda: client.get('/api/v0/users/')), queries)


class MigrationTests(TransactionTestCase):
    """ 0286 turns the strings of the old fields into tags, and back """

    def migrate(self, target):
        executor = MigrationExecutor(connection)
        executor.migrate([target])
        return executor.loader.project_state(target).apps

    def tearDown(self):
        self.migrate(AFTER)  # where the other tests expect the database

    def test_strings_become_tags_and_back(self):
        apps = self.migrate(BEFORE)
        HistoricalUser = apps.get_model('shop', 'ShopUser')
        strings = {
            '+79160000001': 'аксессуары,швейная_машина,Janome',
            '+79160000002': '"Madeira Mouline"',
            '+79160000003': ',нитки  Dor Tak,janome,JANOME,',
            '+79160000004': 'Madeira Mouline,швейная машина',
            '+79160000005': '',
        }
        for phone, text in strings.items():
            HistoricalUser.objects.create(phone=phone, password='', tags_text=text)

        self.migrate(AFTER)
        tags = {user.phone: names(user) for user in ShopUser.objects.all()}
        self.assertEqual(tags, {
            '+79160000001': ['Janome', 'аксессуары', 'швейная машина'],
            '+79160000002': ['Madeira Mouline'],
            '+79160000003': ['Janome', 'нитки Dor Tak'],
            '+79160000004': ['Madeira Mouline', 'швейная машина'],
            '+79160000005': [],
        })
        self.assertEqual(counts(), {'Janome': 2, 'аксессуары': 1, 'швейная машина': 2, 'Madeira Mouline': 2,
                                    'нитки Dor Tak': 1})
        self.assertEqual(len(set(Tag.objects.values_list('slug', flat=True))), 5)

        apps = self.migrate(('shop', '0284_posterminal_fiscal_operator'))
        texts = dict(apps.get_model('shop', 'ShopUser').objects.values_list('phone', 'tags'))
        self.assertEqual(texts, {
            '+79160000001': 'Janome,аксессуары,швейная машина',
            '+79160000002': '"Madeira Mouline"',
            '+79160000003': 'Janome,нитки Dor Tak',
            '+79160000004': 'Madeira Mouline,швейная машина',
            '+79160000005': '',
        })
