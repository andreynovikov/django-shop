"""
«Хочу дешевле» (PriceWatch): the API that starts, prolongs and removes the watches of prices, the hourly task that tells
customers of drops, by SMS and mail, what ends a watch, the managers' notices and the staff's list of them. See
settings.py on how to run.
"""
import importlib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import mock
from urllib.parse import urlencode

from django.apps import apps
from django.contrib.admin.sites import site as admin_site
from django.contrib.sites.models import Site
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import path
from django.utils import timezone

from django_celery_beat.models import PeriodicTask

from sewingworld.api.shopping import NOT_WATCHED, PHONE_NOT_VERIFIED, PRODUCT_NOT_ORDERABLE
from sewingworld.models import SiteProfile
from sewingworld.serializers.shopping import PRODUCT_NOT_FOUND
from shop.models import Basket, Currency, ImportRun, Order, PriceWatch, Product, ProductPrice, ProductSet, ShopUser, StaffNotification, \
    Stock, Supplier
from shop.tasks import admin as admin_tasks, user_interaction, workflow

from .clients import StorefrontClient, add_storefront_key, count_queries, signed_in
from .fixtures import add_product, mock_constance
from .test_api_orders import Assistant
from .test_product_admin import AdminPageTests

PHONE = '+79161234567'
WEEKS, MONTH, QUARTER, HALF_YEAR = '2weeks', 'month', '3months', 'halfyear'

# The admin is served by a process of its own (ADMIN=True), its views and templates need its URLs
urlpatterns = [path('admin/', admin_site.urls)]


def days_left(watch):
    return round((watch.expires - timezone.now()) / timedelta(days=1))


class Base(TestCase):
    def setUp(self):
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.machine = add_product(1, title='Janome 920', code='janome-920', price=10000, sites=[self.site], enabled=True)
        self.needles = add_product(2, title='Иглы', price=300, sites=[self.site], enabled=True)
        self.user = ShopUser.objects.create(phone=PHONE, name='Покупатель', phone_verified=True)
        self.client = signed_in(self.user)

    def watch(self, product=None, user=None, days=30, **fields):
        product = product or self.machine
        fields.setdefault('cost', product.price)
        fields.setdefault('site', self.site)
        fields.setdefault('expires', timezone.now() + timedelta(days=days))
        return PriceWatch.objects.create(user=user or self.user, product=product, **fields)


class ApiTests(Base):
    def post(self, action, product=1, client=None, **body):
        return (client or self.client).post(f'/api/v0/pricewatches/{action}/', {'product': product, **body}, format='json')

    def watched(self, client=None):
        response = (client or self.client).get('/api/v0/pricewatches/')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_start(self):
        Product.objects.filter(pk=1).update(pct_discount=10)
        self.assertEqual(self.post('add', period=MONTH).status_code, 204)
        [watch] = self.watched()
        self.assertEqual((watch['cost'], watch['product']['id'], watch['product']['cost'], watch['product']['enabled']), (9000, 1, 9000, True))
        self.assertEqual(days_left(PriceWatch.objects.get()), 30)
        self.assertEqual(datetime.fromisoformat(watch['expires']), PriceWatch.objects.get().expires)

    def test_periods(self):
        for period, days in ((WEEKS, 14), (MONTH, 30), (QUARTER, 91), (HALF_YEAR, 183)):
            with self.subTest(period):
                PriceWatch.objects.all().delete()
                self.post('add', period=period)
                self.assertEqual(days_left(PriceWatch.objects.get()), days)

    def test_the_price_is_the_sites(self):
        ProductPrice.objects.create(product=self.machine, site=self.site, cur_price=8000, val_discount=500)
        self.post('add', period=MONTH)
        self.assertEqual(PriceWatch.objects.get().cost, 7500)

    def test_started_again_keeps_the_price_and_the_later_end(self):
        self.post('add', period=QUARTER)
        Product.objects.filter(pk=1).update(price=12000)
        self.assertEqual(self.post('add', period=WEEKS).status_code, 204)
        watch = PriceWatch.objects.get()
        self.assertEqual((watch.cost, days_left(watch)), (10000, 91))
        self.post('add', period=HALF_YEAR)
        self.assertEqual(days_left(PriceWatch.objects.get()), 183)

    def test_one_that_is_over_starts_anew(self):
        started = timezone.now() - timedelta(days=40)
        self.watch(cost=5000, days=-1, created=started)
        self.assertEqual(self.watched(), [])
        self.post('add', period=WEEKS)
        watch = PriceWatch.objects.get()
        self.assertEqual((watch.cost, days_left(watch)), (10000, 14))
        self.assertGreater(watch.created, started + timedelta(days=39))

    def test_prolong_adds_to_the_end(self):
        self.watch(days=10, cost=9000)
        self.assertEqual(self.post('prolong', period=WEEKS).status_code, 204)
        watch = PriceWatch.objects.get()
        self.assertEqual((watch.cost, days_left(watch)), (9000, 24))

    def test_prolong_one_that_is_gone(self):
        self.watch(days=-1)
        other = ShopUser.objects.create(phone='+79160000000')
        self.watch(self.needles, user=other)
        for product in (1, 2):
            response = self.post('prolong', product, period=MONTH)
            self.assertEqual((response.status_code, response.json()), (404, {'detail': NOT_WATCHED}))

    def test_remove(self):
        self.watch()
        self.watch(self.needles)
        self.assertEqual(self.post('remove').status_code, 204)
        self.assertEqual(self.post('remove').status_code, 204)
        self.assertEqual([watch['product']['id'] for watch in self.watched()], [2])

    def test_per_user_and_site(self):
        other_site = Site.objects.create(domain='other.test', name='other')
        others = [self.watch(site=other_site), self.watch(self.needles, user=ShopUser.objects.create(phone='+79160000000'))]
        self.assertEqual(self.watched(), [])
        for product in (1, 2):
            self.post('remove', product)
        self.assertEqual({watch.pk for watch in others}, set(PriceWatch.objects.values_list('pk', flat=True)))

    def test_only_signed_in(self):
        client = StorefrontClient()
        self.assertEqual(client.get('/api/v0/pricewatches/').status_code, 403)
        for action in ('add', 'prolong', 'remove'):
            self.assertEqual(self.post(action, client=client, period=MONTH).status_code, 403)

    def test_an_unproven_phone_gets_no_notices(self):
        ShopUser.objects.filter(pk=self.user.pk).update(phone_verified=False)
        response = self.post('add', period=MONTH)
        self.assertEqual((response.status_code, response.json()), (400, {'non_field_errors': [PHONE_NOT_VERIFIED]}))
        self.assertFalse(PriceWatch.objects.exists())

    def test_a_product_that_cannot_be_ordered(self):
        add_product(3, sites=[self.site])  # disabled
        add_product(4, enabled=True)  # on sale elsewhere
        add_product(5, price=0, sites=[self.site], enabled=True)
        for product in (3, 4, 5):
            with self.subTest(product):
                response = self.post('add', product, period=MONTH)
                self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_ORDERABLE]}))

    def test_wrong_requests(self):
        response = self.post('add', 999, period=MONTH)
        self.assertEqual((response.status_code, response.json()), (400, {'product': [PRODUCT_NOT_FOUND]}))
        for body in ({}, {'period': 'year'}):
            for action in ('add', 'prolong'):
                response = self.post(action, **body)
                self.assertEqual((response.status_code, list(response.json())), (400, ['period']))

    def test_a_product_off_sale_stays_in_the_list(self):
        self.watch()
        Product.objects.filter(pk=1).update(enabled=False)
        self.assertIs(self.watched()[0]['product']['enabled'], False)

    def test_newest_first_in_queries_that_dont_grow_with_them(self):
        self.post('add', 1, period=MONTH)
        few = count_queries(lambda: self.client.get('/api/v0/pricewatches/'))
        add_product(3, sites=[self.site], enabled=True)
        self.post('add', 3, period=MONTH)
        self.post('add', 2, period=MONTH)
        self.assertEqual([watch['product']['id'] for watch in self.watched()], [2, 3, 1])
        self.assertEqual(count_queries(lambda: self.client.get('/api/v0/pricewatches/')), few)


class StaffNoticeTests(Base):
    """ The managers hear of a watch that a customer starts or prolongs, by the channels of StaffNotification.PRICE_WATCH """
    MAIL, TELEGRAM = 'shop.tasks.notify_price_watch', 'shop.tasks.notify_price_watch_telegram'

    def setUp(self):
        super().setUp()
        mock_constance(self)
        SiteProfile.objects.update_or_create(site=self.site, defaults={'manager_emails': 'main@shop.test,second@shop.test'})
        main = Site.objects.get(pk=self.site.pk)  # read anew, with the profile above
        self.enterContext(mock.patch.object(admin_tasks, 'get_default_site', return_value=main))
        self.post = self.enterContext(mock.patch.object(admin_tasks, 'send_message'))

    def queued(self, change):
        """ The notices queued once the change is committed, [(task, whether the watch is new)] """
        with mock.patch.object(admin_tasks.notify_price_watch, 'delay') as mailed, \
                mock.patch.object(admin_tasks.notify_price_watch_telegram, 'delay') as posted:
            with self.captureOnCommitCallbacks(execute=True):
                change()
                mailed.assert_not_called()
                posted.assert_not_called()
        calls = [(name, call.args) for name, sent in ((self.MAIL, mailed), (self.TELEGRAM, posted)) for call in sent.call_args_list]
        self.assertEqual({args[0] for _, args in calls} - set(PriceWatch.objects.values_list('pk', flat=True)), set())
        return [(name, new) for name, (_, new) in calls]

    def request(self, action, **body):
        def change():
            response = self.client.post(f'/api/v0/pricewatches/{action}/', {'product': 1, **body}, format='json')
            self.assertEqual(response.status_code, 204)
        return change

    def test_started_and_prolonged(self):
        self.assertEqual(self.queued(self.request('add', period=MONTH)), [(self.MAIL, True)])
        self.assertEqual(self.queued(self.request('prolong', period=WEEKS)), [(self.MAIL, False)])
        self.assertEqual(self.queued(self.request('add', period=HALF_YEAR)), [(self.MAIL, False)])

    def test_one_that_is_over_is_new_again(self):
        self.watch(days=-1)
        self.assertEqual(self.queued(self.request('add', period=WEEKS)), [(self.MAIL, True)])

    def test_nothing_to_tell_of(self):
        """ Started again without a later end, told of a drop, or stopped """
        watch = self.watch(days=60)
        self.assertEqual(self.queued(self.request('add', period=WEEKS)), [])
        Product.objects.filter(pk=1).update(price=9000)
        with mock.patch.object(user_interaction, 'send_message'):
            self.assertEqual(self.queued(user_interaction.check_price_watches), [])
        watch.refresh_from_db()
        self.assertEqual(watch.cost, 9000)
        self.assertEqual(self.queued(self.request('remove')), [])

    def test_managers_choose_the_channels(self):
        row = StaffNotification.objects.create(event=StaffNotification.PRICE_WATCH, mail=True, sms=True, telegram=True)
        self.assertEqual(self.queued(self.request('add', period=MONTH)), [(self.MAIL, True), (self.TELEGRAM, True)])
        row.mail = row.telegram = False
        row.save()
        self.assertEqual(self.queued(self.request('prolong', period=MONTH)), [])

    def test_mail(self):
        self.machine.article = 'JN-920'
        self.machine.save()
        watch = self.watch(expires=datetime(2027, 1, 28, 22, 30, tzinfo=UTC))
        admin_tasks.notify_price_watch.run(watch.pk, True)
        admin_tasks.notify_price_watch.run(watch.pk, False)
        new, prolonged = mail.outbox
        self.assertEqual(new.subject, 'Новый запрос «Хочу дешевле»: Janome 920')
        self.assertEqual(prolonged.subject, 'Продлён запрос «Хочу дешевле»: Janome 920')
        self.assertEqual(new.to, ['main@shop.test', 'second@shop.test'])
        self.assertEqual(new.body.replace('\xa0', ' '), (
            'Новый запрос «Хочу дешевле»\n\n'
            'Товар: Janome 920, артикул JN-920\n'
            f'Покупатель: Покупатель ({PHONE})\n'
            'Ждёт цены ниже 10 000 руб. до 29.01.2027\n\n'  # the day in Moscow
            f'https://admin.sewing-world.ru/admin/shop/pricewatch/{watch.pk}/change/\n'))

    def test_post_leaves_the_customer_out(self):
        watch = self.watch(expires=datetime(2027, 1, 28, 12, tzinfo=UTC))
        admin_tasks.notify_price_watch_telegram.run(watch.pk, True)
        self.assertEqual(self.post.call_args.args[0].replace('\xa0', ' '), (
            'Новый запрос «Хочу дешевле»\nJanome 920\nЖдёт цены ниже 10 000 руб. до 28.01.2027\n'
            f'https://admin.sewing-world.ru/admin/shop/pricewatch/{watch.pk}/change/'))

    def test_another_site_is_named_and_has_managers_of_its_own(self):
        janome = Site.objects.create(domain='janome.club', name='Janome')
        watch = self.watch(site=janome)
        admin_tasks.notify_price_watch.run(watch.pk, True)  # no profile: the main site's managers
        SiteProfile.objects.create(site=janome, manager_emails='janome@shop.test')
        admin_tasks.notify_price_watch.run(watch.pk, True)
        self.assertEqual([message.to for message in mail.outbox], [['main@shop.test', 'second@shop.test'], ['janome@shop.test']])
        self.assertEqual(mail.outbox[0].subject, 'Новый запрос «Хочу дешевле» (janome.club): Janome 920')

    def test_one_that_is_gone_is_skipped(self):
        for task in (admin_tasks.notify_price_watch, admin_tasks.notify_price_watch_telegram):
            result = task.apply((999, True))
            self.assertEqual((result.status, result.result), ('SUCCESS', None))
        self.assertEqual(mail.outbox, [])
        self.post.assert_not_called()


class Check:
    """ Runs the check of prices, with the SMS and the mail captured """

    def setUp(self):
        super().setUp()
        self.sms = self.enterContext(mock.patch.object(user_interaction, 'send_sms'))
        self.enterContext(mock.patch.object(user_interaction, 'config', new=mock.Mock(sw_email_from='robot@shop.test')))
        for task in (user_interaction.send_message, user_interaction.notify_user_price_drop):
            self.enterContext(mock.patch.object(task, 'delay_on_commit', side_effect=lambda *args, run=task.run: transaction.on_commit(lambda: run(*args))))

    def check(self):
        """ The SMS that a run of the task sends, as (phone, text) """
        self.sms.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            self.told = user_interaction.check_price_watches()
        return [call.args for call in self.sms.call_args_list]

    def link(self, path):
        return f'https://{self.site.domain}/{path}/'


class CheckTests(Check, Base):
    def price(self, price, product=None):
        """ Saves the product with the price, as its page in the admin does """
        product = Product.objects.get(pk=(product or self.machine).pk)
        product.cur_price = price
        product.save()

    def test_tells_of_a_drop_and_waits_for_the_next(self):
        self.watch()
        self.assertEqual(self.check(), [])
        self.price(9500)
        self.assertEqual(self.check(), [(PHONE, f"Цена снизилась до 9 500 руб.: Janome 920. {self.link('products/janome-920')}")])
        self.assertEqual(self.told, 1)
        self.assertEqual(self.check(), [])
        self.price(10000)
        self.assertEqual(self.check(), [])
        self.price(9500)  # as told already
        self.assertEqual(self.check(), [])
        self.price(9000)
        self.assertEqual(len(self.check()), 1)
        self.assertEqual(PriceWatch.objects.get().cost, 9000)

    def test_small_drops_add_up_to_one_percent(self):
        self.watch()
        self.price(9901)
        self.assertEqual(self.check(), [])
        self.assertEqual(PriceWatch.objects.get().cost, 10000)
        self.price(9900)
        self.assertEqual(len(self.check()), 1)

    def test_a_discount_is_a_drop(self):
        self.watch()
        Product.objects.filter(pk=1).update(pct_discount=5)
        self.assertIn('до 9 500 руб.', self.check()[0][1])

    def test_the_price_of_the_site(self):
        self.watch()
        ProductPrice.objects.create(product=self.machine, site=Site.objects.create(domain='other.test', name='other'), cur_price=5000)
        self.assertEqual(self.check(), [])
        ProductPrice.objects.create(product=self.machine, site=self.site, cur_price=8000)
        self.assertIn('до 8 000 руб.', self.check()[0][1])

    def test_a_set_priced_from_its_parts(self):
        bundle = add_product(3, title='Комплект', sites=[self.site], enabled=True, recalculate_price=True)
        for part in (self.machine, self.needles):
            ProductSet.objects.create(declaration=bundle, constituent=part)
        supplier = Supplier.objects.create(code='S', code1c='001', name='Склад', order=1, count_in_stock=Supplier.COUNT_STOCK)
        Stock.objects.bulk_create(Stock(product=part, supplier=supplier, quantity=3) for part in (self.machine, self.needles))
        bundle.refresh_from_db()
        self.assertEqual(bundle.price, 10300)
        self.watch(bundle)
        self.price(9000)
        self.assertIn('до 9 300 руб.: Комплект', self.check()[0][1])

    def test_a_new_rate_of_the_currency(self):
        dollar = Currency.objects.create(code=840, name='USD', rate=100)
        Product.objects.filter(pk=1).update(cur_code=dollar, cur_price=100)
        self.watch()
        dollar.rate = 90
        dollar.save()
        self.assertIn('до 9 000 руб.', self.check()[0][1])

    def test_only_in_stock(self):
        self.watch()
        Product.objects.filter(pk=1).update(num=0, price=9000)
        self.assertEqual(self.check(), [])
        self.assertEqual(PriceWatch.objects.get().cost, 10000)
        # it comes back, its stock reset
        supplier = Supplier.objects.create(code='S', code1c='001', name='Склад', order=1, count_in_stock=Supplier.COUNT_STOCK)
        Stock.objects.create(product=self.machine, supplier=supplier, quantity=3)
        Product.objects.filter(pk=1).update(num=-1)
        self.assertEqual(len(self.check()), 1)
        self.assertEqual(Product.objects.get(pk=1).num, 3)

    def test_only_what_can_be_ordered(self):
        self.watch()
        for fields in ({'enabled': False}, {'price': 0}):
            with self.subTest(fields):
                Product.objects.filter(pk=1).update(**{'enabled': True, 'price': 9000, **fields})
                self.assertEqual(self.check(), [])
        Product.objects.filter(pk=1).update(enabled=True, price=9000)
        self.machine.sites.clear()
        self.assertEqual(self.check(), [])

    def test_only_active_watches_of_proven_phones(self):
        self.watch(days=-1)
        self.watch(user=ShopUser.objects.create(phone='+79160000001'))
        self.watch(user=ShopUser.objects.create(phone='+79160000002', phone_verified=True, is_active=False))
        self.price(9000)
        self.assertEqual(self.check(), [])

    def test_waits_for_the_import_to_end(self):
        self.watch()
        self.price(9000)
        run = ImportRun.start('stock.csv')
        self.assertEqual((self.check(), self.told), ([], None))
        run.finish('27.11.2026 10:00:00', 1, 1, 0)
        self.assertEqual(len(self.check()), 1)

    def test_several_products_in_one_message(self):
        ShopUser.objects.filter(pk=self.user.pk).update(email='buyer@shop.test', email_verified=True)
        self.watch()
        self.watch(self.needles)
        self.price(9000)
        self.price(250, self.needles)
        self.assertEqual(self.check(), [(PHONE, f"Снизились цены на 2 товара, за которыми Вы следите: {self.link('user/watches')}")])
        [message] = mail.outbox
        self.assertEqual((message.subject, message.to), ('Снизились цены на товары, за которыми Вы следите', ['buyer@shop.test']))
        for body in (message.body, message.alternatives[0].content):
            for text in ('Janome 920', 'Иглы', '9\xa0000 руб.', '10\xa0000 руб.', '250 руб.', '300 руб.',
                         self.link('products/janome-920'), self.link('products/p2'), self.link('user/watches')):
                self.assertIn(text, body)

    def test_customers_and_sites_apart(self):
        other = Site.objects.create(domain='other.test', name='other')
        SiteProfile.objects.create(site=other)
        self.machine.sites.add(other)
        self.watch()
        self.watch(site=other)
        self.watch(user=ShopUser.objects.create(phone='+79160000000', phone_verified=True))
        self.price(9000)
        links = {(phone, text.rpartition(' ')[2]) for phone, text in self.check()}
        self.assertEqual(links, {(PHONE, self.link('products/janome-920')), ('+79160000000', self.link('products/janome-920')),
                                 (PHONE, 'https://other.test/products/janome-920/')})
        self.assertEqual(self.told, 3)

    def test_mail_only_to_a_confirmed_address(self):
        ShopUser.objects.filter(pk=self.user.pk).update(email='buyer@shop.test')
        self.watch()
        self.price(9000)
        self.assertEqual(len(self.check()), 1)
        self.assertEqual(mail.outbox, [])
        ShopUser.objects.filter(pk=self.user.pk).update(email_verified=True)
        self.price(8000)
        self.check()
        self.assertEqual([message.subject for message in mail.outbox], ['Снизилась цена на товар, за которым Вы следите'])

    def test_mail_to_an_address_changed_since(self):
        """ The mail waits in its queue, or is retried """
        self.assertIsNone(user_interaction.notify_user_price_drop.run(self.user.pk, self.site.pk, [[1, '10000.00', '9000.00']]))
        self.assertIsNone(user_interaction.notify_user_price_drop.run(999, self.site.pk, [[1, '10000.00', '9000.00']]))
        self.assertEqual(mail.outbox, [])

    def test_message_fits_two_sms(self):
        product = Product(code='г69018', title='Швейно-вышивальная машина с очень длинным названием ' * 3)
        message = user_interaction.price_drop_message(self.site, [(product, Decimal(10000), Decimal('9999.50'))])
        self.assertLessEqual(len(message), 134)
        self.assertRegex(message, r'^Цена снизилась до 9 999,50 руб\.: Швейно-вышивальная .*…\. https://\S+/products/%D0%B369018/$')

    def test_queries_dont_grow_with_products_that_kept_their_prices(self):
        def queries():
            with CaptureQueriesContext(connection) as context:
                self.assertEqual(self.check(), [])
            return len(context.captured_queries)

        self.watch()
        few = queries()
        for pk in (3, 4, 5):
            self.watch(add_product(pk, sites=[self.site], enabled=True))
        self.assertEqual(queries(), few)


class HeldWatchTests(TransactionTestCase):
    serialized_rollback = True  # the content types and the current Site from migrations, which a flush would recreate

    def test_one_that_the_customer_is_changing_is_left_for_the_next_run(self):
        site = Site.objects.get_current()
        SiteProfile.objects.get_or_create(site=site)
        product = add_product(1, price=9000, sites=[site], enabled=True)
        user = ShopUser.objects.create(phone=PHONE, phone_verified=True)
        watch = PriceWatch.objects.create(user=user, site=site, product=product, cost=10000, expires=timezone.now() + timedelta(days=1))
        customer = connection.copy()
        self.addCleanup(customer.close)
        customer.set_autocommit(False)
        with customer.cursor() as cursor:
            cursor.execute('SELECT 1 FROM shop_pricewatch WHERE id = %s FOR UPDATE', [watch.pk])
        with mock.patch.object(user_interaction.send_message, 'delay_on_commit') as sms:
            self.assertEqual(user_interaction.check_price_watches(), 0)
            sms.assert_not_called()
            customer.rollback()
            self.assertEqual(user_interaction.check_price_watches(), 1)
            sms.assert_called_once()


class OrderedTests(Assistant):
    """ A customer who ordered the product no longer waits for it to get cheaper """

    def setUp(self):
        super().setUp()
        self.other_site = Site.objects.create(domain='other.test', name='other')
        self.other_user = ShopUser.objects.create(phone='+79167654321')

    def watch(self, product, user=None, site=None):
        return PriceWatch.objects.create(user=user or self.user, site=site or self.site, product=product, cost=1000,
                                         expires=timezone.now() + timedelta(days=30))

    def assertLeft(self, *watches):
        self.assertEqual(set(PriceWatch.objects.all()), set(watches))

    def checkout(self, product):
        basket = self.client.post('/api/v0/baskets/').json()['id']
        self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': product.pk}, format='json')
        response = self.client.post('/api/v0/orders/', format='json')
        self.assertEqual(response.status_code, 200, response.content)

    def test_ordered(self):
        left = [self.watch(self.needles), self.watch(self.machine, user=self.other_user)]
        self.watch(self.machine)
        self.watch(self.machine, site=self.other_site)
        self.checkout(self.machine)
        self.assertFalse(Basket.objects.exists())
        self.assertLeft(*left)

    def test_a_set_ordered_as_its_parts(self):
        bundle = add_product(3, sites=[self.site], enabled=True)
        for part in (self.machine, self.needles):
            ProductSet.objects.create(declaration=bundle, constituent=part)
        for product in (bundle, self.machine):
            self.watch(product)
        left = self.watch(bundle, user=self.other_user)
        self.checkout(bundle)
        self.assertLeft(left)

    def test_asked_to_tell_of_its_arrival(self):
        self.watch(self.machine)
        self.assertEqual(self.client.post('/api/v0/orders/preorder/', {'product': self.machine.pk}, format='json').status_code, 200)
        self.assertLeft()

    def test_reserved_by_a_store_assistant(self):
        left = self.watch(self.machine)
        self.watch(self.machine, user=self.other_user)
        self.assertEqual(self.reserve().status_code, 200)
        self.assertLeft(left)

    def test_only_a_new_item_counts(self):
        """ Staff who change an order ordered before the watch don't end it """
        order = Order.objects.create(user=self.user, site=self.site)
        item = order.items.create(product=self.machine, product_price=20000, quantity=1)
        left = self.watch(self.machine)
        item.quantity = 2
        item.save()
        self.assertLeft(left)


class RemovalTests(Base):
    def test_nightly_removal_of_those_that_are_over(self):
        self.watch(days=-1)
        active = self.watch(self.needles, days=1)
        self.assertEqual(workflow.remove_outdated_price_watches(), 1)
        self.assertEqual(list(PriceWatch.objects.all()), [active])


class ScheduleMigrationTests(TestCase):
    def test_schedules_the_tasks_once_and_takes_them_back(self):
        migration = importlib.import_module('shop.migrations.0320_price_watch_schedule')
        names = {user_interaction.check_price_watches.name, workflow.remove_outdated_price_watches.name}
        scheduled = PeriodicTask.objects.filter(task__in=[entry['task'] for entry in migration.TASKS])
        self.assertEqual(sorted(scheduled.values_list('task', flat=True)), sorted(names))  # by the migration
        migration.unschedule(apps, None)
        self.assertFalse(scheduled.exists())
        migration.schedule(apps, None)
        migration.schedule(apps, None)
        self.assertEqual(scheduled.count(), 2)

    def test_checks_prices_by_day_in_moscow(self):
        """ And drops a run that no worker took in half an hour, whose SMS could go out at night """
        task = PeriodicTask.objects.get(task=user_interaction.check_price_watches.name)
        crontab = task.crontab
        self.assertEqual((crontab.minute, crontab.hour, str(crontab.timezone), task.expire_seconds), ('0', '9-20', 'Europe/Moscow', 1800))
        # not before the deploy has restarted the workers
        self.assertGreater(task.start_time, timezone.now() + timedelta(minutes=30))


@override_settings(ROOT_URLCONF=__name__)
class AdminTests(AdminPageTests):
    """ Which products are in demand, and by whom """

    def setUp(self):
        super().setUp()
        add_storefront_key()
        self.admin = admin_site._registry[PriceWatch]
        self.site = Site.objects.get_current()
        self.users = [ShopUser.objects.create(phone=f'+7916000000{digit}', name=name) for digit, name in enumerate(('Анна', 'Борис', 'Вера'))]
        self.products = [add_product(pk, title=f'Машина {pk}', article=f'a{pk}') for pk in (11, 12, 13)]
        for user in self.users:
            self.watch(self.products[1], user)
        self.watch(self.products[0], self.users[0])

    def watch(self, product, user, site=None):
        return PriceWatch.objects.create(user=user, site=site or self.site, product=product, cost=1000, expires=timezone.now() + timedelta(days=30))

    def page(self, **params):
        return self.admin.changelist_view(self.request(path=f'/?{urlencode(params)}'))

    def filter(self, page, title):
        [spec] = [spec for spec in page.context_data['cl'].filter_specs if spec.title == title]
        return spec

    def test_list(self):
        page = self.page()
        self.assertContains(page.render(), 'Борис (+79160000001)')
        self.assertEqual(len(page.context_data['cl'].result_list), 4)

    def test_products_in_demand(self):
        page = self.page()
        self.assertEqual(self.filter(page, 'товар').lookup_choices, [(12, 'Машина 12 (3)'), (11, 'Машина 11 (1)')])
        found = self.page(product__id__exact=11).context_data['cl'].result_list
        self.assertEqual([(watch.product_id, watch.user_id) for watch in found], [(11, self.users[0].pk)])

    def test_sites_with_watches(self):
        self.assertEqual([pk for pk, _ in self.filter(self.watched_elsewhere(), 'сайт').lookup_choices], sorted([self.site.pk, self.other.pk]))
        found = self.page(site__id__exact=self.other.pk).context_data['cl'].result_list
        self.assertEqual([watch.product_id for watch in found], [13])

    def watched_elsewhere(self):
        self.other = Site.objects.create(domain='other.test', name='other')
        self.watch(self.products[2], self.users[0], site=self.other)
        return self.page()

    def test_search(self):
        for text, count in (('Машина 12', 3), ('a11', 1), ('+79160000001', 1), ('Анна', 2)):
            with self.subTest(text):
                self.assertEqual(len(self.page(q=text).context_data['cl'].result_list), count)

    def test_queries_dont_grow_with_the_list(self):
        def queries():
            with CaptureQueriesContext(connection) as context:
                self.page().render()
            return len(context.captured_queries)

        few = queries()
        self.watch(self.products[2], self.users[1])
        self.watch(self.products[2], self.users[2])
        self.assertEqual(queries(), few)

    def test_staff_can_only_see_and_delete_them(self):
        watch = PriceWatch.objects.first()
        page = self.admin.change_view(self.request(), str(watch.pk)).render()
        self.assertContains(page, 'Машина 1')
        self.assertNotContains(page, '<input type="submit"')
        with self.assertRaises(PermissionDenied):
            self.admin.add_view(self.request())
        with self.assertRaises(PermissionDenied):
            self.admin.change_view(self.request({'cost': '1'}), str(watch.pk))
        self.admin.delete_view(self.request({'post': 'yes'}), str(watch.pk))
        self.assertFalse(PriceWatch.objects.filter(pk=watch.pk).exists())
