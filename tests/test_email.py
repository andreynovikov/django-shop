"""
Email confirmation, and mail that goes only to confirmed addresses. SMS, Celery and Unisender are mocked,
mail goes to Django's test outbox. See settings.py on how to run.
"""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.admin.sites import site as admin_site
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.forms.models import model_to_dict
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from rest_framework.throttling import SimpleRateThrottle

from shop import email_confirmation
from shop.tasks import user_interaction
from sewingworld.models import SiteProfile
from sewingworld.serializers.users import EMAIL_TAKEN, PHONE_FIRST
from shop.models import Basket, Integration, LoginCode, Order, ShopUser

from .clients import StorefrontClient, add_storefront_key

PHONE = '+79161234567'
EMAIL = 'buyer@example.com'
# Throttles count attempts in cache and tests clear it, so that they never touch the shared memcached
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


def token_for(user):
    return email_confirmation.make_token(user)


def mock_constance(test):
    # Constance refuses the local-memory cache that the throttles need, and the senders are all the tasks read from it
    config = SimpleNamespace(sw_email_from='shop@example.com', sw_email_unisender='shop@example.com')
    patcher = mock.patch('shop.tasks.user_interaction.config', new=config)  # given, so that mock does not look into the lazy original
    patcher.start()
    test.addCleanup(patcher.stop)


@override_settings(CACHES=CACHES)
class ApiBase(TestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch('sewingworld.api.users.send_email_confirmation')
        self.link = patcher.start()
        self.addCleanup(patcher.stop)
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.user = ShopUser.objects.create(phone=PHONE, phone_verified=True)
        self.client = StorefrontClient()
        self.client.force_login(self.user)

    def put(self, **body):
        body.setdefault('phone', self.user.phone)
        return self.client.put(f'/api/v0/users/{self.user.id}/', body, format='json')

    def send_link(self, client=None, user=None):
        return (client or self.client).post(f'/api/v0/users/{(user or self.user).id}/email-link/')

    def confirm(self, token, client=None):
        return (client or StorefrontClient()).post('/api/v0/users/confirm-email/', {'token': token}, format='json')


class ProfileTests(ApiBase):
    def test_new_email_is_unconfirmed_and_gets_a_link(self):
        self.user.email, self.user.email_verified = 'old@example.com', True
        self.user.save()
        response = self.put(email=EMAIL)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['email_verified'])
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)
        self.link.delay.assert_called_once_with(self.user.id, EMAIL, self.site.id, phone_verified=True)

    def test_same_email_stays_confirmed(self):
        self.user.email, self.user.email_verified = EMAIL, True
        self.user.save()
        self.put(email=EMAIL, name='Иван')
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_verified)
        self.link.delay.assert_not_called()

    def test_removed_email_gets_no_link(self):
        self.user.email, self.user.email_verified = EMAIL, True
        self.user.save()
        self.put(email='')
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)
        self.link.delay.assert_not_called()

    def test_taken_email_in_any_case(self):
        ShopUser.objects.create(phone='+79160000000', email=EMAIL)
        for email in (EMAIL, EMAIL.upper()):
            response = self.put(email=email)
            self.assertEqual(response.status_code, 400, email)
            self.assertEqual(response.json(), {'email': [EMAIL_TAKEN]}, email)
        self.link.delay.assert_not_called()

    def test_own_email_in_another_case(self):
        self.user.email = EMAIL
        self.user.save()
        self.assertEqual(self.put(email=EMAIL.upper()).status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, EMAIL.upper())

    def test_unchanged_email_that_another_account_has_too(self):
        # Addresses were compared in the case they were typed in, so accounts may share one in another case
        self.user.email = EMAIL.upper()
        self.user.save()
        ShopUser.objects.create(phone='+79160000000', email=EMAIL)
        self.assertEqual(self.put(email=EMAIL.upper(), name='Иван').status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual((self.user.name, self.user.email), ('Иван', EMAIL.upper()))
        self.link.delay.assert_not_called()


class UnprovenPhoneTests(ApiBase):
    """ An account made at checkout, whose phone no code has proven yet: its address comes from orders only """
    def setUp(self):
        super().setUp()
        self.user.phone_verified = False
        self.user.save()

    def test_address_waits_for_an_sms_login(self):
        response = self.put(email=EMAIL)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'email': [PHONE_FIRST]})
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, '')
        self.link.delay.assert_not_called()

    def test_taken_address_is_not_told(self):
        ShopUser.objects.create(phone='+79160000000', email=EMAIL)
        for email in (EMAIL, EMAIL.upper()):
            self.assertEqual(self.put(email=email).json(), {'email': [PHONE_FIRST]}, email)

    def test_the_rest_of_the_profile_changes(self):
        self.user.email = EMAIL  # from an order, see adopt_order_email
        self.user.save()
        # The profile form sends the address it shows
        self.assertEqual(self.put(email=EMAIL, name='Иван').status_code, 200)
        self.assertEqual(self.put(email='').status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual((self.user.name, self.user.email), ('Иван', ''))

    def test_after_an_sms_login(self):
        with mock.patch('sewingworld.api.users.send_password') as sms:
            self.client.post(f'/api/v0/users/{PHONE}/check/', {}, format='json')
            self.client.post('/api/v0/users/login/', {'phone': PHONE, 'password': sms.delay.call_args.args[1]}, format='json')
        self.assertEqual(self.put(email=EMAIL).status_code, 200)
        self.link.delay.assert_called_once_with(self.user.id, EMAIL, self.site.id, phone_verified=True)


class LinkTests(ApiBase):
    def setUp(self):
        super().setUp()
        self.user.email = EMAIL
        self.user.save()

    def test_link_again(self):
        self.assertEqual(self.send_link().status_code, 204)
        self.link.delay.assert_called_once_with(self.user.id, EMAIL, self.site.id, phone_verified=True)

    def test_own_account_only(self):
        self.assertEqual(self.send_link(client=StorefrontClient()).status_code, 403)
        other = ShopUser.objects.create(phone='+79160000000', email='other@example.com')
        self.assertEqual(self.send_link(user=other).status_code, 404)  # as for no account, see AccountLookupTests
        self.link.delay.assert_not_called()

    def test_nothing_to_confirm(self):
        self.user.email_verified = True
        self.user.save()
        self.assertEqual(self.send_link().status_code, 400)
        self.user.email, self.user.email_verified = '', False
        self.user.save()
        self.assertEqual(self.send_link().status_code, 400)
        self.link.delay.assert_not_called()

    def test_links_per_user_are_limited(self):
        for _ in range(3):
            self.assertEqual(self.send_link().status_code, 204)
        self.assertEqual(self.send_link().status_code, 429)
        self.assertEqual(self.link.delay.call_count, 3)

    def test_automatic_links_count_too_and_saving_goes_on(self):
        for n in range(4):
            self.assertEqual(self.put(email=f'{n}@example.com').status_code, 200)
        self.assertEqual(self.link.delay.call_count, 3)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, '3@example.com')

    def test_links_per_client_are_limited(self):
        for n in range(10):
            user = ShopUser.objects.create(phone=f'+7916000000{n}', email=f'{n}@example.com')
            client = StorefrontClient()
            client.force_login(user)
            self.assertEqual(self.send_link(client=client, user=user).status_code, 204)
        self.assertEqual(self.send_link().status_code, 429)


class ConfirmTests(ApiBase):
    def setUp(self):
        super().setUp()
        self.user.email = EMAIL
        self.user.save()

    def test_link_confirms_without_a_session(self):
        response = self.confirm(token_for(self.user))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'email': EMAIL})
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_verified)

    def test_used_again(self):
        token = token_for(self.user)
        self.confirm(token)
        self.assertEqual(self.confirm(token).status_code, 200)

    def test_bad_tokens(self):
        for token in ('', 'garbage', token_for(self.user)[:-2] + 'xx', None):
            response = self.confirm(token)
            self.assertEqual(response.status_code, 400, token)
            self.assertEqual(response.json(), {'token': ['Ссылка недействительна или устарела']})
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)

    def test_expired(self):
        token = token_for(self.user)
        later = timezone.now() + email_confirmation.LIFETIME + timedelta(minutes=1)
        with mock.patch('django.core.signing.time.time', return_value=later.timestamp()):
            self.assertEqual(self.confirm(token).status_code, 400)

    def test_address_changed_since(self):
        token = token_for(self.user)
        self.user.email = 'new@example.com'
        self.user.save()
        self.assertEqual(self.confirm(token).status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)

    def test_token_of_another_purpose_is_refused(self):
        from django.core import signing
        token = signing.dumps({'user': self.user.pk, 'email': EMAIL})  # no salt, as other signed values have
        self.assertEqual(self.confirm(token).status_code, 400)

    def test_token_made_before_it_told_the_phone(self):
        from django.core import signing
        token = signing.dumps({'user': self.user.pk, 'email': EMAIL}, salt=email_confirmation.SALT, compress=True)
        self.assertEqual(self.confirm(token).status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)

    def test_link_of_an_unproven_phone_works_till_it_is_proven(self):
        # Whoever made the account at checkout for someone else's phone may have put their own address in it
        self.user.phone_verified = False
        self.user.save()
        token = token_for(self.user)
        self.assertEqual(self.confirm(token).status_code, 200)
        with mock.patch('sewingworld.api.users.send_password') as sms:
            client = StorefrontClient()
            client.post(f'/api/v0/users/{PHONE}/check/', {}, format='json')
            login = client.post('/api/v0/users/login/', {'phone': PHONE, 'password': sms.delay.call_args.args[1]}, format='json')
        self.assertEqual(login.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual((self.user.phone_verified, self.user.email_verified), (True, False))
        # The owner's first SMS login has made the old link dead
        self.assertEqual(self.confirm(token).status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)
        self.assertFalse(LoginCode.objects.exists())  # used up
        self.assertEqual(self.confirm(token_for(self.user)).status_code, 200)


class OrderEmailTests(ApiBase):
    def order(self, **kwargs):
        return Order.objects.create(user=self.user, site=self.site, **kwargs)

    def put_order(self, order, email):
        return self.client.put(f'/api/v0/orders/{order.id}/', {'email': email}, format='json')

    def test_address_typed_for_the_order_becomes_the_buyers(self):
        order = self.order()
        self.assertEqual(self.put_order(order, EMAIL).status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, EMAIL)
        self.assertFalse(self.user.email_verified)
        self.link.delay.assert_called_once_with(self.user.id, EMAIL, self.site.id, phone_verified=True)

    def test_buyer_with_an_address_keeps_it(self):
        self.user.email = 'own@example.com'
        self.user.save()
        self.put_order(self.order(), EMAIL)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'own@example.com')
        self.link.delay.assert_not_called()

    def test_address_of_another_user_is_not_taken(self):
        ShopUser.objects.create(phone='+79160000000', email=EMAIL.upper())
        self.put_order(self.order(), EMAIL)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, '')
        self.link.delay.assert_not_called()

    def test_changes_are_limited_per_client_with_those_of_the_profile(self):
        # Each tells whether another account has the address, as a change of the profile does
        order = self.order()
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {'user_update': '2/hour'}):
            self.assertEqual(self.put(name='Иван').status_code, 200)
            self.assertEqual(self.put_order(order, EMAIL).status_code, 200)
            self.assertEqual(self.put_order(order, 'other@example.com').status_code, 429)
            self.assertEqual(self.put(name='Пётр').status_code, 429)
            other = StorefrontClient(headers={'X-Real-IP': '203.0.113.9'})
            other.force_login(self.user)
            self.assertEqual(other.put(f'/api/v0/orders/{order.id}/', {'comment': 'Позвоните'}, format='json').status_code, 200)


@override_settings(CACHES=CACHES)
class ConfirmationMailTests(TestCase):
    def setUp(self):
        mock_constance(self)
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.user = ShopUser.objects.create(phone=PHONE, email=EMAIL)

    def test_sends_the_link_to_the_storefront(self):
        user_interaction.send_email_confirmation(self.user.id, EMAIL, self.site.id)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [EMAIL])
        self.assertIn(f'https://{self.site.domain}/confirm-email/?token=', message.body)
        token = message.body.split('?token=')[1].split()[0]
        self.assertEqual(StorefrontClient().post('/api/v0/users/confirm-email/', {'token': token.replace('%3A', ':')},
                                                 format='json').status_code, 200)

    def test_skips_changed_or_confirmed_address(self):
        user_interaction.send_email_confirmation(self.user.id, 'old@example.com', self.site.id)
        self.user.email_verified = True
        self.user.save()
        user_interaction.send_email_confirmation(self.user.id, EMAIL, self.site.id)
        user_interaction.send_email_confirmation(0, EMAIL, self.site.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_skips_link_asked_for_before_the_phone_was_proven(self):
        # The link names the phone's state of the request, see read_token: one asked for before the first SMS login
        # would no longer confirm the address
        self.user.phone_verified = True
        self.user.save()
        user_interaction.send_email_confirmation(self.user.id, EMAIL, self.site.id, phone_verified=False)
        self.assertEqual(len(mail.outbox), 0)
        user_interaction.send_email_confirmation(self.user.id, EMAIL, self.site.id, phone_verified=True)
        self.assertEqual(len(mail.outbox), 1)


@override_settings(CACHES=CACHES, UNISENDER_KEY='key', UNISENDER_PRODUCT_REVIEW_LIST=1, UNISENDER_ABANDONED_BASKET_LIST=2)
class OrderMailTests(TestCase):
    def setUp(self):
        mock_constance(self)
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.user = ShopUser.objects.create(phone=PHONE, email=EMAIL, email_verified=True)
        patcher = mock.patch('shop.tasks.user_interaction.send_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)

    def order(self, **kwargs):
        kwargs.setdefault('email', EMAIL)
        kwargs.setdefault('site', self.site)
        return Order.objects.create(user=self.user, phone=PHONE, **kwargs)

    def unconfirm(self):
        self.user.email_verified = False
        self.user.save()

    def test_confirmed_address_gets_mail(self):
        order = self.order(email=EMAIL.upper())  # the same address
        user_interaction.notify_user_order_new_mail(order.id)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [EMAIL.upper()])

    def test_unconfirmed_address_postpones_mail(self):
        self.unconfirm()
        order = self.order()
        with mock.patch.object(user_interaction.notify_user_order_new_mail, 'apply_async') as later:
            self.assertEqual(user_interaction.notify_user_order_new_mail(order.id), 'postponed')
        self.assertEqual(len(mail.outbox), 0)
        args, kwargs = later.call_args.args, later.call_args.kwargs
        self.assertEqual(args[0], (order.id,))
        self.assertEqual(kwargs['countdown'], 600)
        since = args[1]['since']

        # confirmed meanwhile: the postponed run sends it
        self.user.email_verified = True
        self.user.save()
        user_interaction.notify_user_order_new_mail(order.id, since=since)
        self.assertEqual(len(mail.outbox), 1)

    def test_waiting_grows_up_to_six_hours(self):
        self.unconfirm()
        order = self.order()
        for waited, delay in ((timedelta(0), 600), (timedelta(minutes=40), 2400), (timedelta(days=2), 6 * 3600)):
            since = (timezone.now() - waited).isoformat()
            with mock.patch.object(user_interaction.notify_user_order_new_mail, 'apply_async') as later:
                user_interaction.notify_user_order_new_mail(order.id, since=since)
            self.assertAlmostEqual(later.call_args.kwargs['countdown'], delay, delta=5)
            self.assertEqual(later.call_args.args[1], {'since': since})

    def test_dropped_when_the_link_would_have_expired(self):
        self.unconfirm()
        order = self.order()
        since = (timezone.now() - email_confirmation.LIFETIME).isoformat()
        with mock.patch.object(user_interaction.notify_user_order_new_mail, 'apply_async') as later:
            self.assertIsNone(user_interaction.notify_user_order_new_mail(order.id, since=since))
        later.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)

    def test_no_address_nothing_to_wait_for(self):
        order = self.order(email='')
        with mock.patch.object(user_interaction.notify_user_order_new_mail, 'apply_async') as later:
            self.assertIsNone(user_interaction.notify_user_order_new_mail(order.id))
        later.assert_not_called()

    def test_address_other_than_the_buyers_waits(self):
        # It may still become the buyer's confirmed one, in the profile
        order = self.order(email='other@example.com')
        with mock.patch.object(user_interaction.notify_user_order_new_mail, 'apply_async') as later:
            user_interaction.notify_user_order_new_mail(order.id)
        later.assert_called_once()
        self.assertEqual(len(mail.outbox), 0)

    def test_status_mail_sends_sms_once(self):
        self.unconfirm()
        order = self.order(delivery=Order.DELIVERY_TRANSPORT)
        for task in (user_interaction.notify_user_order_collected, user_interaction.notify_user_order_delivered):
            self.sms.reset_mock()
            with mock.patch.object(task, 'apply_async') as later:
                task(order.id)
                self.sms.assert_called_once()
                task(order.id, since=later.call_args.args[1]['since'])
                self.sms.assert_called_once()  # not again
            self.assertEqual(later.call_count, 2)
        self.assertEqual(len(mail.outbox), 0)

    def notify(self, task, order):
        """ The task on the order, and the run of its mail that it queues as a worker would take it """
        with mock.patch.object(task, 'apply_async', side_effect=lambda args, kwargs: task.apply(args, kwargs)):
            return task.apply((order.id,))

    def test_status_mail_to_confirmed_address(self):
        order = self.order(delivery=Order.DELIVERY_TRANSPORT)
        self.notify(user_interaction.notify_user_order_collected, order)
        self.notify(user_interaction.notify_user_order_delivered, order)
        self.assertEqual([message.to for message in mail.outbox], [[EMAIL], [EMAIL]])

    def test_a_mail_failure_repeats_the_mail_not_the_sms(self):
        order = self.order(delivery=Order.DELIVERY_TRANSPORT)
        for task in (user_interaction.notify_user_order_collected, user_interaction.notify_user_order_delivered):
            with self.subTest(task.name):
                self.sms.reset_mock()
                with mock.patch('shop.tasks.user_interaction.send_mail', side_effect=OSError('SMTP down')) as send:
                    self.notify(task, order)  # applied, its retries run at once
                self.assertGreater(send.call_count, 1)
                self.sms.assert_called_once()

    def test_no_mail_to_send_queues_none(self):
        order = self.order(email='')
        with mock.patch.object(user_interaction.notify_user_order_collected, 'apply_async') as later:
            user_interaction.notify_user_order_collected(order.id)
        self.sms.assert_called_once()
        later.assert_not_called()

    def test_links_lead_to_the_storefront_of_the_order(self):
        other = Site.objects.create(domain='janome.example', name='Janome')
        SiteProfile.objects.create(site=other, title='Janome', frontend_key='other-key')
        order = self.order(site=other)
        self.notify(user_interaction.notify_user_order_collected, order)
        self.assertIn(f'https://janome.example/user/orders/{order.id}/', self.sms.call_args.args[1])
        self.assertIn(f'https://janome.example/user/orders/{order.id}/', mail.outbox[0].body)
        self.assertIn('"Janome"', mail.outbox[0].body)

    def test_review_request(self):
        order = self.order()
        with mock.patch('shop.tasks.user_interaction.Unisender') as unisender:
            unisender.return_value.errorMessage = None
            unisender.return_value.sendEmail.return_value = {'result': [{'index': 0, 'id': 'sent'}]}
            self.assertEqual(user_interaction.notify_user_review_products(order.id), 'sent')
            self.assertEqual(unisender.return_value.sendEmail.call_args.args[0], EMAIL)

            self.unconfirm()
            unisender.reset_mock()
            with mock.patch.object(user_interaction.notify_user_review_products, 'apply_async') as later:
                self.assertEqual(user_interaction.notify_user_review_products(order.id), 'postponed')
            later.assert_called_once()
            unisender.return_value.sendEmail.assert_not_called()

    def abandoned_basket(self, user_id=None):
        session = SessionStore()
        session['_auth_user_id'] = str(user_id or self.user.id)
        session.create()
        basket = Basket.objects.create(site=self.site, session_id=session.session_key)
        Basket.objects.filter(pk=basket.pk).update(created=timezone.now() - timedelta(hours=3, minutes=30))
        # Not empty: saving a real product sets off integrations' signals
        patcher = mock.patch.object(Basket, 'items', new_callable=mock.PropertyMock,
                                    return_value=mock.Mock(count=mock.Mock(return_value=1)))
        patcher.start()
        self.addCleanup(patcher.stop)
        return basket

    def test_abandoned_basket_only_to_confirmed_address(self):
        basket = self.abandoned_basket()
        with mock.patch.object(user_interaction.notify_abandoned_basket, 'delay') as notify:
            self.unconfirm()
            self.assertEqual(user_interaction.notify_abandoned_baskets(), 0)
            notify.assert_not_called()
            self.user.email_verified = True
            self.user.save()
            self.assertEqual(user_interaction.notify_abandoned_baskets(), 1)
            notify.assert_called_once_with(basket.id, EMAIL, PHONE)

    def test_abandoned_baskets_past_a_deleted_account(self):
        self.abandoned_basket(user_id=self.user.id + 1000)  # its session outlives the account
        basket = self.abandoned_basket()
        self.user.email_verified = True
        self.user.save()
        with mock.patch.object(user_interaction.notify_abandoned_basket, 'delay') as notify:
            self.assertEqual(user_interaction.notify_abandoned_baskets(), 1)
        notify.assert_called_once_with(basket.id, EMAIL, PHONE)

    def test_abandoned_basket_gone_by_its_notice(self):
        basket = self.abandoned_basket()
        Basket.objects.filter(pk=basket.pk).delete()  # ordered or cleared meanwhile
        with mock.patch('shop.tasks.user_interaction.Unisender') as unisender:
            self.assertIsNone(user_interaction.notify_abandoned_basket(basket.id, EMAIL, PHONE))
        unisender.assert_not_called()


class StorefrontTests(TestCase):
    """ The storefront that links sent about an order lead to """
    def setUp(self):
        add_storefront_key()
        self.main = Site.objects.get_current()
        self.other = Site.objects.create(domain='janome.example', name='Janome')
        SiteProfile.objects.create(site=self.other, frontend_key='other-key')
        self.marketplace = Site.objects.create(domain='market.example', name='Market')  # no profile
        self.staff_site = Site.objects.create(domain='spb.example', name='SPb')
        SiteProfile.objects.create(site=self.staff_site)  # no key
        self.user = ShopUser.objects.create(phone=PHONE)

    def storefront(self, site, integration=None):
        order = Order.objects.create(user=self.user, site=site, integration=integration, phone=PHONE)
        return Order.objects.get(pk=order.pk).storefront

    def integration(self, target_site):
        return Integration.objects.create(name='Market', utm_source='market', source_site=self.marketplace, target_site=target_site)

    def test_the_storefront_the_order_was_made_on(self):
        self.assertEqual(self.storefront(self.other), self.other)
        self.assertEqual(self.storefront(self.main), self.main)

    def test_of_an_integration_the_storefront_the_order_was_made_on(self):
        self.assertEqual(self.storefront(self.other, self.integration(self.other)), self.other)

    def test_of_an_order_on_a_marketplace_site_its_integrations_storefront(self):
        self.assertEqual(self.storefront(self.marketplace, self.integration(self.other)), self.other)

    def test_the_main_storefront_for_a_site_without_one(self):
        self.assertEqual(self.storefront(self.staff_site), self.main)
        self.assertEqual(self.storefront(self.marketplace), self.main)


class AdminTests(TestCase):
    def setUp(self):
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        self.user = ShopUser.objects.create(phone=PHONE)

    def request(self):
        request = RequestFactory().post('/')
        request.user = self.staff
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def change_user(self, **changes):
        model_admin = admin_site._registry[ShopUser]
        request = self.request()
        form_class = model_admin.get_form(request, self.user, change=True)
        data = {key: value for key, value in model_to_dict(self.user).items() if value is not None}
        data.update(changes)
        form = form_class(data, instance=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        return form.save()

    def test_staff_entered_email_and_phone_are_confirmed(self):
        user = self.change_user(email=EMAIL, phone='+79167654321')
        self.assertTrue(user.email_verified)
        self.assertTrue(user.phone_verified)

    def test_staff_can_leave_them_unconfirmed(self):
        user = self.change_user(email=EMAIL, email_verified=True)
        self.assertTrue(user.email_verified)
        self.user.refresh_from_db()
        user = self.change_user(email='other@example.com', email_verified=False)
        self.assertFalse(user.email_verified)

    def test_other_edits_keep_the_flags(self):
        user = self.change_user(name='Иван')
        self.assertFalse(user.email_verified)
        self.assertFalse(user.phone_verified)

    def test_permissions_are_picked_side_by_side(self):
        form = admin_site._registry[ShopUser].get_form(self.request(), self.user, change=True)(instance=self.user)
        for name in ('groups', 'user_permissions'):
            self.assertIsInstance(form.fields[name].widget.widget, FilteredSelectMultiple, name)
        # Permission names read their content types: not one query per permission
        with CaptureQueriesContext(connection) as queries:
            str(form['user_permissions'])
        self.assertLessEqual(len(queries), 2)

    def add_user(self, **data):
        model_admin = admin_site._registry[ShopUser]
        form_class = model_admin.get_form(self.request(), None, change=False)
        return form_class({'phone': '+79161111111', 'name': '', **data})

    def test_technical_user_without_password(self):
        form = self.add_user()
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.phone_verified)

    def test_short_password_is_refused(self):
        self.assertFalse(self.add_user(password1='short', password2='short').is_valid())
        self.assertFalse(self.add_user(password1='long-enough', password2='other-one').is_valid())
        form = self.add_user(password1='long-enough', password2='long-enough')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.save().check_password('long-enough'))

    def test_order_email_entered_by_staff(self):
        order = Order.objects.create(user=self.user, site=Site.objects.get_current(), email=EMAIL)
        request = self.request()
        admin_site._registry[Order].confirm_user_email(request, order)
        self.user.refresh_from_db()
        self.assertEqual((self.user.email, self.user.email_verified), (EMAIL, True))

    def test_order_email_of_another_user(self):
        ShopUser.objects.create(phone='+79160000000', email=EMAIL)
        self.user.email = 'own@example.com'
        self.user.save()
        order = Order.objects.create(user=self.user, site=Site.objects.get_current(), email=EMAIL)
        request = self.request()
        admin_site._registry[Order].confirm_user_email(request, order)
        self.user.refresh_from_db()
        self.assertEqual((self.user.email, self.user.email_verified), ('own@example.com', False))
        self.assertEqual(len(request._messages), 1)

    def test_order_of_a_marketplace_account(self):
        service = ShopUser.objects.create(phone='0001')
        order = Order.objects.create(user=service, site=Site.objects.get_current(), email=EMAIL)
        admin_site._registry[Order].confirm_user_email(self.request(), order)
        service.refresh_from_db()
        self.assertEqual(service.email, '')
