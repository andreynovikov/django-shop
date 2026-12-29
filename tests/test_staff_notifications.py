"""
The managers' notices and the channels chosen for them in the admin, see StaffNotification. The health notices are in
test_health.py, Wildberries' in test_wb.py, those of price watches in test_price_watches.py.
"""
from types import SimpleNamespace
from unittest import mock

from django.contrib.admin.sites import site as admin_site
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core import mail
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path
from django.utils import timezone

from sewingworld.models import SiteProfile

from shop.models import Order, Product, ProductReview, ShopUser, StaffNotification
from shop.signals import review_posted
from shop.tasks import stocks
from shop.tasks.admin import notify_manager, notify_manager_sms, notify_manager_telegram, notify_review_posted

from .fixtures import add_product, mock_constance

urlpatterns = [path('admin/', admin_site.urls)]

N = StaffNotification


class ChannelTests(TestCase):
    def test_events_without_rows_go_by_their_defaults(self):
        self.assertEqual(N.channels(N.ORDER), {N.MAIL})
        self.assertEqual(N.channels(N.EXPRESS), {N.MAIL, N.SMS, N.TELEGRAM})
        self.assertEqual(N.channels(N.RESERVATION), {N.MAIL, N.TELEGRAM})
        self.assertEqual(N.channels(N.HEALTH), {N.MAIL, N.TELEGRAM})

    def test_rows_override_the_defaults_but_only_for_channels_the_event_has(self):
        N.objects.create(event=N.REVIEW, mail=False, sms=True, telegram=True)
        self.assertEqual(N.channels(N.REVIEW), set())
        N.objects.create(event=N.ORDER, mail=True, telegram=True)
        self.assertEqual(N.channels(N.ORDER), {N.MAIL, N.TELEGRAM})

    def test_ensure_adds_the_missing_rows_and_keeps_the_changed_ones(self):
        N.objects.create(event=N.ORDER, mail=False)
        N.ensure()
        self.assertEqual(N.objects.count(), len(N.EVENTS))
        self.assertFalse(N.objects.get(pk=N.ORDER).mail)
        express = N.objects.get(pk=N.EXPRESS)
        self.assertEqual((express.mail, express.sms, express.telegram), (True, True, True))


class OrderTests(TestCase):
    def setUp(self):
        self.user = ShopUser.objects.create(phone='+79161234567')
        self.site = Site.objects.get_current()
        self.sent = {}
        for name in ('notify_manager', 'notify_manager_sms', 'notify_manager_telegram'):
            self.sent[name] = self.enterContext(mock.patch(f'shop.signals.{name}')).apply_async_on_commit
        self.enterContext(mock.patch('shop.signals.manager_phones', return_value=['+79990000001']))

    def channels(self, **fields):
        """ The tasks queued for a new order """
        for sent in self.sent.values():
            sent.reset_mock()
        Order.objects.create(user=self.user, site=self.site, **fields)
        return {name for name, sent in self.sent.items() if sent.called}

    def test_defaults(self):
        self.assertEqual(self.channels(), {'notify_manager'})
        self.assertEqual(self.channels(delivery=Order.DELIVERY_EXPRESS),
                         {'notify_manager', 'notify_manager_sms', 'notify_manager_telegram'})
        self.assertEqual(self.channels(status=Order.STATUS_RESERVED), {'notify_manager', 'notify_manager_telegram'})

    def test_mail_waits_for_the_checkout(self):
        # completing the checkout sends it sooner, and the delayed one is skipped then (shop/checkout.py)
        order = Order.objects.create(user=self.user, site=self.site)
        self.sent['notify_manager'].assert_called_once_with((order.id,), {'checkout_delay': 300.0}, countdown=300.0)

    def test_managers_choose_the_channels(self):
        N.objects.create(event=N.ORDER, mail=False, sms=True, telegram=True)
        N.objects.create(event=N.EXPRESS, mail=True)
        N.objects.create(event=N.RESERVATION)
        self.assertEqual(self.channels(), {'notify_manager_sms', 'notify_manager_telegram'})
        self.assertEqual(self.channels(delivery=Order.DELIVERY_EXPRESS), {'notify_manager'})
        self.assertEqual(self.channels(status=Order.STATUS_RESERVED), set())

    def test_sms_names_a_reservation(self):
        reservation = Order.objects.create(user=self.user, site=self.site, status=Order.STATUS_RESERVED)
        with mock.patch('shop.tasks.admin.send_sms') as send:
            notify_manager_sms.run(reservation.id, '+79990000001')
        send.assert_called_once_with('+79990000001', f'Резерв №{reservation.id}')

    def test_express_order_is_marked_in_every_channel(self):
        """ Staff hurry it, so its notices must not look like those of the other orders """
        mock_constance(self)
        SiteProfile.objects.create(site=self.site, manager_emails='main@shop.test')
        express = Order.objects.create(user=self.user, site=self.site, delivery=Order.DELIVERY_EXPRESS)
        ordinary = Order.objects.create(user=self.user, site=self.site)
        with mock.patch('shop.tasks.admin.get_default_site', return_value=self.site), \
                mock.patch('shop.tasks.admin.send_sms') as sms, mock.patch('shop.tasks.admin.send_message') as post:
            for order in (express, ordinary):
                notify_manager.run(order.id)
                notify_manager_sms.run(order.id, '+79990000001')
                notify_manager_telegram.run(order.id)
        titles = [f'ЭКСПРЕСС: новый заказ №{express.id}', f'Новый заказ №{ordinary.id}']
        self.assertEqual([call.args[1] for call in sms.call_args_list], titles)
        self.assertEqual([call.args[0].splitlines()[0] for call in post.call_args_list], titles)
        self.assertEqual([message.subject for message in mail.outbox], titles)
        express_mail, ordinary_mail = mail.outbox
        self.assertIn('ЭКСПРЕСС-ДОСТАВКА', express_mail.body)
        self.assertIn('>ЭКСПРЕСС<', express_mail.alternatives[0].content)
        self.assertNotIn('ЭКСПРЕСС', ordinary_mail.body)
        self.assertNotIn('ЭКСПРЕСС', ordinary_mail.alternatives[0].content)


class OtherEventTests(TestCase):
    def test_review(self):
        """ Queued once the review is committed, which the task reads """
        review = SimpleNamespace(id=7)
        with mock.patch.object(notify_review_posted, 'apply_async') as send:
            with self.captureOnCommitCallbacks(execute=True):
                review_posted(None, review, None)
                send.assert_not_called()
            send.assert_called_once_with((7,))
            N.objects.create(event=N.REVIEW, mail=False)
            with self.captureOnCommitCallbacks(execute=True):
                review_posted(None, review, None)
        send.assert_called_once()

    def test_review_mail(self):
        """ Sent by a worker, which doesn't route the admin's URLs (settings.IS_ADMIN_SITE): the link is written out """
        review = ProductReview.objects.create(content_type=ContentType.objects.get_for_model(Product), object_pk=str(add_product(1).pk),
                                              site=Site.objects.get_current(), rating=5, comment='Хорошо', submit_date=timezone.now())
        notify_review_posted.run(review.id)
        message, = mail.outbox
        self.assertIn(f'https://admin.sewing-world.ru/admin/shop/productreview/{review.id}/change/', message.body)

    def test_import_start_and_failure(self):
        with mock.patch.object(stocks.notify_staff, 'delay') as post:
            stocks.notify_import('Импорт 1С из stock.csv начат')
            N.objects.create(event=N.IMPORT, telegram=False)
            stocks.notify_import('Импорт 1С из stock.csv начат')
        post.assert_called_once_with('Импорт 1С из stock.csv начат')


@override_settings(ROOT_URLCONF=__name__)
class AdminTests(TestCase):
    def setUp(self):
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        self.admin = admin_site._registry[N]

    def request(self, data=None):
        request = RequestFactory().post('/', data) if data is not None else RequestFactory().get('/')
        request.user = self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request._dont_enforce_csrf_checks = True
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def test_list_shows_every_event_in_order_and_changes_only_their_channels(self):
        response = self.admin.changelist_view(self.request())
        response.render()
        events = [row.event for row in response.context_data['cl'].result_list]
        self.assertEqual(events, list(N.EVENTS))
        self.assertFalse(self.admin.has_add_permission(self.request()))
        self.assertFalse(self.admin.has_delete_permission(self.request(), N.objects.get(pk=N.ORDER)))
        self.assertNotIn('delete_selected', self.admin.get_actions(self.request()))

        data = {'form-TOTAL_FORMS': str(len(events)), 'form-INITIAL_FORMS': str(len(events)), '_save': 'Сохранить'}
        for index, event in enumerate(events):
            data[f'form-{index}-event'] = event
            for channel, on in N.EVENTS[event][1].items():
                if on:
                    data[f'form-{index}-{channel}'] = 'on'
        order = events.index(N.ORDER)
        data[f'form-{order}-telegram'] = 'on'
        review = events.index(N.REVIEW)
        data[f'form-{review}-sms'] = 'on'  # not a channel of reviews: the field is disabled and ignored
        response = self.admin.changelist_view(self.request(data))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(N.channels(N.ORDER), {N.MAIL, N.TELEGRAM})
        self.assertFalse(N.objects.get(pk=N.REVIEW).sms)
        self.assertEqual(N.channels(N.EXPRESS), {N.MAIL, N.SMS, N.TELEGRAM})
