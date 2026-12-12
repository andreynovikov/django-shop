"""
Account endpoints the other test modules leave out: the user list and other accounts read with the api_read_users
permission, other accounts kept out of sight of everyone else, limits and races of profile changes, bonuses and the
profile form.
See settings.py on how to run.
"""
from contextlib import contextmanager
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from rest_framework.validators import UniqueValidator

from sewingworld.serializers.users import UserSerializer
from shop.models import Bonus, ShopUser

from .clients import StorefrontClient, add_storefront_key, api_reader, signed_in, token_client

PHONE = '+79161234567'


class Base(TestCase):
    def setUp(self):
        add_storefront_key()
        self.user = ShopUser.objects.create(phone=PHONE)
        self.client = signed_in(self.user)
        self.superuser = signed_in(ShopUser.objects.create(phone='+79160000001', name='Админ', is_superuser=True))


class ListTests(Base):
    def test_reader_lists_whole_accounts(self):
        self.user.set_password('secret-password')
        self.user.save()
        reader, client = api_reader('api_read_users')
        response = client.get('/api/v0/users/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 3)
        self.assertEqual([user['phone'] for user in data['results']], [PHONE, '+79160000001', reader.phone])
        # first_name and last_name are aliases of name
        self.assertEqual(set(data['results'][0]),
                         {field.name for field in ShopUser._meta.concrete_fields} - {'password', 'first_name', 'last_name'})
        self.assertNotIn(self.user.password, response.content.decode())  # the hash

    def test_reader_through_a_group(self):
        _, client = api_reader('api_read_users', through_group=True)
        self.assertEqual(client.get('/api/v0/users/').json()['count'], 3)

    def test_others_cannot(self):
        _, orders_reader = api_reader('api_read_orders')
        self.assertEqual(orders_reader.get('/api/v0/users/').status_code, 403)
        self.assertEqual(orders_reader.get(f'/api/v0/users/{self.user.id}/').status_code, 404)  # as for no account
        # the superuser too: the permission has to be given, it is not implied
        for client in (self.client, self.superuser, StorefrontClient(), token_client(ShopUser.objects.get(is_superuser=True))):
            self.assertEqual(client.get('/api/v0/users/').status_code, 403)

    def test_users_are_not_deleted(self):
        _, reader = api_reader('api_read_users')
        for client in (self.client, self.superuser, reader):
            self.assertEqual(client.delete(f'/api/v0/users/{self.user.id}/').status_code, 403)
        self.assertTrue(ShopUser.objects.filter(pk=self.user.pk).exists())


class AnotherAccountTests(Base):
    def url(self, key=None):
        return f'/api/v0/users/{key or self.user.id}/'

    def test_reader_reads_any_account_whole(self):
        _, client = api_reader('api_read_users')
        for key in (self.user.id, PHONE):
            data = client.get(self.url(key)).json()
            self.assertEqual((data['id'], data['phone'], data['is_active']), (self.user.id, PHONE, True))
            self.assertNotIn('password', data)

    def test_reader_reads_itself_as_a_customer_does(self):
        reader, client = api_reader('api_read_users')
        data = client.get('/api/v0/users/current/').json()
        self.assertEqual((data['id'], data['full_name']), (reader.id, 'Аналитика'))
        self.assertNotIn('is_active', data)

    def test_reader_changes_nothing(self):
        _, client = api_reader('api_read_users')
        self.assertEqual(client.patch(self.url(), {'name': 'Чужое'}, format='json').status_code, 403)
        self.assertEqual(client.post(self.url() + 'email-link/').status_code, 403)
        self.user.refresh_from_db()
        self.assertEqual(self.user.name, '')

    def test_superuser_neither_reads_nor_changes(self):
        # Another's account is not there for whoever can't read them all, see AccountLookupTests
        self.assertEqual(self.superuser.get(self.url()).status_code, 404)
        self.assertEqual(self.superuser.patch(self.url(), {'name': 'Чужое'}, format='json').status_code, 404)
        self.user.refresh_from_db()
        self.assertEqual(self.user.name, '')

    def test_inactive_reader(self):
        reader, client = api_reader('api_read_users')
        reader.is_active = False
        reader.save()
        self.assertEqual(client.get(self.url()).status_code, 403)


class AccountLookupTests(Base):
    """
    Another's account is not there for whoever can't read them all: its id or phone answers as one without an account
    does, so that ids and phones of customers can't be tested
    """
    def setUp(self):
        super().setUp()
        cache.clear()
        self.other = ShopUser.objects.create(phone='+79167654321', name='Чужой')

    def requests(self, client, key):
        url = f'/api/v0/users/{key}/'
        return [client.get(url), client.put(url, {'phone': PHONE}, format='json'),
                client.patch(url, {'name': 'Чужое'}, format='json'), client.post(url + 'email-link/')]

    def test_another_account_answers_as_none(self):
        for key in (self.other.id, self.other.phone, self.other.phone[1:], 999999, '+79990000000'):
            self.assertEqual([response.status_code for response in self.requests(self.client, key)], [404] * 4, key)
        self.other.refresh_from_db()
        self.assertEqual(self.other.name, 'Чужой')

    def test_own_account_by_id_or_phone(self):
        for key in (self.user.id, PHONE):
            self.assertEqual(self.client.get(f'/api/v0/users/{key}/').json()['id'], self.user.id, key)
        self.assertEqual(self.client.patch(f'/api/v0/users/{PHONE}/', {'name': 'Иван'}, format='json').status_code, 200)

    def test_anonymous_changes_nothing(self):
        client = StorefrontClient()
        for key in ('current', self.other.id):
            response = client.put(f'/api/v0/users/{key}/', {'phone': self.other.phone, 'email': 'a@example.com'}, format='json')
            self.assertEqual(response.status_code, 403, key)
            self.assertNotIn('зарегистрирован', response.content.decode(), key)  # nothing about the phone taken
            self.assertEqual(client.patch(f'/api/v0/users/{key}/', {'name': 'Чужое'}, format='json').status_code, 403, key)
            self.assertEqual(client.post(f'/api/v0/users/{key}/email-link/').status_code, 403, key)
        self.assertEqual(client.get('/api/v0/users/current/').json(), {'id': None, 'is_anonymous': True})

    def test_changes_are_limited_per_client(self):
        # Each tells whether the phone, address or username sent is taken
        for n in range(20):
            self.assertEqual(self.client.patch('/api/v0/users/current/', {'name': str(n)}, format='json').status_code, 200)
        self.assertEqual(self.client.patch('/api/v0/users/current/', {'name': 'Иван'}, format='json').status_code, 429)
        self.assertEqual(self.client.get('/api/v0/users/current/').status_code, 200)  # reading is not counted


@contextmanager
def username_taken_after_the_check():
    """
    The checks of the first validation find the username free, as if another account took it right after them. Yields
    a list that is empty till that validation is done.
    """
    checked = []
    unique, own = UniqueValidator.__call__, UserSerializer.validate_username

    # The model's unique field is checked by DRF before the serializer's own check
    def unique_check(validator, value, field):
        if checked:
            unique(validator, value, field)

    def own_check(serializer, value):
        return own(serializer, value) if checked else value

    def validated(serializer, attrs):
        checked.append(True)
        return attrs

    with mock.patch.object(UniqueValidator, '__call__', unique_check), \
            mock.patch.object(UserSerializer, 'validate_username', own_check), \
            mock.patch.object(UserSerializer, 'validate', validated):
        yield checked


class RaceTests(Base):
    def test_username_taken_in_between_is_told(self):
        # The change's checks find the username free, and another account takes it before the change is saved
        ShopUser.objects.create(phone='+79167654321', username='taken')
        with username_taken_after_the_check() as checked:
            response = self.client.patch('/api/v0/users/current/', {'username': 'taken', 'name': 'Иван'}, format='json')
        self.assertTrue(checked)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ['username'])
        self.user.refresh_from_db()
        self.assertEqual((self.user.username, self.user.name), ('', ''))  # nothing of the change is saved


class BonusTests(Base):
    def bonus(self, client=None):
        return (client or self.client).get('/api/v0/users/bonus/')

    def test_unknown_balance(self):
        self.assertEqual(self.bonus().json(), {'value': 0, 'is_fresh': False, 'is_undefined': True, 'is_updating': False})

    def test_fresh_balance(self):
        Bonus.objects.create(user=self.user, value=150, status=Bonus.STATUS_OK, updated=timezone.now())
        self.assertEqual(self.bonus().json(), {'value': 150, 'is_fresh': True, 'is_undefined': False, 'is_updating': False})

    def test_anonymous(self):
        self.assertEqual(self.bonus(StorefrontClient()).status_code, 403)


class FormTests(Base):
    def test_profile_fields(self):
        fields = StorefrontClient().get('/api/v0/users/form/').json()
        self.assertEqual([(field['name'], field['required']) for field in fields],
                         [('name', False), ('phone', True), ('email', False), ('address', False), ('username', False)])
