"""
The DRF messages that the storefronts show to customers, see sewingworld/api/exceptions.py. See settings.py on how to run.
"""
from django.test import SimpleTestCase, TestCase

from rest_framework.exceptions import NotAuthenticated, Throttled

from sewingworld.api.exceptions import CSRF_FAILED, NOT_AUTHENTICATED, TOO_MANY_REQUESTS, exception_handler, \
    throttled_message
from sewingworld.serializers.users import TOO_MANY_PASSWORDS
from shop.models import ShopUser

from .clients import StorefrontClient, add_storefront_key
from .fixtures import add_product


class ThrottledMessageTests(SimpleTestCase):
    def test_wait_in_words(self):
        for wait, words in (
            (0.2, '1 секунду'), (2, '2 секунды'), (11, '11 секунд'), (21, '21 секунду'), (59.5, '1 минуту'), (59, '59 секунд'),
            (60, '1 минуту'), (61, '2 минуты'), (300, '5 минут'), (3599, '60 минут'),
            (3600, '1 час'), (7201, '3 часа'), (86400, '24 часа'), (18000, '5 часов'),
        ):
            with self.subTest(wait):
                self.assertEqual(throttled_message(wait), f'Слишком много запросов, попробуйте через {words}')

    def test_without_wait(self):
        self.assertEqual(throttled_message(None), TOO_MANY_REQUESTS)

    def test_handler_replaces_only_the_default(self):
        response = exception_handler(Throttled(wait=125), {})
        self.assertEqual(response.data, {'detail': 'Слишком много запросов, попробуйте через 3 минуты'})
        self.assertEqual(response['Retry-After'], '125')
        own = Throttled(detail=TOO_MANY_PASSWORDS)
        own.wait = 60
        self.assertEqual(exception_handler(own, {}).data, {'detail': TOO_MANY_PASSWORDS})
        self.assertEqual(exception_handler(NotAuthenticated('Свой текст'), {}).data, {'detail': 'Свой текст'})


class SessionMessageTests(TestCase):
    def setUp(self):
        add_storefront_key()
        add_product(1, price=1000)
        self.user = ShopUser.objects.create(phone='+79161234567')

    def test_not_signed_in(self):
        response = StorefrontClient().post('/api/v0/favorites/add/', {'product': 1}, format='json')
        self.assertEqual((response.status_code, response.json()), (403, {'detail': NOT_AUTHENTICATED}))

    def test_csrf_failure(self):
        client = StorefrontClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post('/api/v0/favorites/add/', {'product': 1}, format='json')
        self.assertEqual((response.status_code, response.json()), (403, {'detail': CSRF_FAILED}))
