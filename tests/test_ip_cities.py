"""
Cities by the buyers' IP addresses, a hint in the orders' meta, see shop/ip_cities.py. See settings.py on how to run.
"""
import importlib
import io
import struct
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock
from urllib.error import URLError
from zipfile import ZipFile

from django.apps import apps
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from celery.exceptions import Retry
from django_celery_beat.models import PeriodicTask
from django_celery_beat.schedulers import ModelEntry
from pysyge import GeoLocator

from shop import health, ip_cities
from shop.models import HealthCheck, Order, ShopUser
from shop.tasks import integrations, metrika

from . import test_api_orders, test_order_admin
from .clients import signed_in
from .fixtures import mock_constance

# The first octets of the addresses that the databases of these tests know
CITIES = {77: ('Москва', 'RU'), 78: ('Казань', 'RU'), 80: ('Амстердам', 'NL'), 81: ('', 'RU')}
MOSCOW, KAZAN, AMSTERDAM, NAMELESS, UNKNOWN = '77.88.8.8', '78.1.2.3', '80.1.2.3', '81.1.2.3', '90.1.2.3'


def database(cities=CITIES):
    """ The bytes of a Sypex Geo City 2.2 file with a city for each first octet """
    packs = b'\0'.join((b'T:id/c2:iso/n2:lat/n2:lon/b:name_ru/b:name_en', b'S:country_seek/M:id/b:name_ru/b:name_en/b:iso',
                        b'M:region_seek/T:country_id/M:id/N5:lat/N5:lon/b:name_ru/b:name_en'))
    places, blocks, index = b'\0', b'', []  # the place at 0 is that of addresses without a city
    for octet in range(224):
        blocks += bytes(3) + (len(places) if octet in cities else 0).to_bytes(3, 'big')
        index.append(len(blocks) // 6)
        if octet in cities:
            name, country = cities[octet]
            places += (bytes(3) + bytes([GeoLocator._cc2iso.index(country)]) + bytes(3) + struct.pack('<ii', 0, 0)
                       + name.encode() + b'\0' + b'\0')
    header = b'SxG' + struct.pack('>BLBBBHHLBHHLLHLH', 22, 1, 2, 0, len(index), 1, 1000, len(blocks) // 6, 3, 0, 100, 0,
                                  len(places), 0, 1, len(packs))
    return header + packs + struct.pack(f'>{len(index)}L', *index) + bytes(4) + blocks + places


def archive(content, name=ip_cities.MEMBER):
    file = io.BytesIO()
    with ZipFile(file, 'w') as files:
        files.writestr(name, content)
    file.seek(0)
    return file


class DatabaseMixin:
    """ Gives the test a directory with a database of its own """
    def setUp(self):
        super().setUp()
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'cache' / 'cities.dat'
        self.path.parent.mkdir()
        self.path.write_bytes(database())
        self.enterContext(override_settings(IP_CITIES_FILE=str(self.path)))


class LookupTests(DatabaseMixin, SimpleTestCase):
    def test_russian_cities(self):
        self.assertEqual([ip_cities.city_of(address) for address in (MOSCOW, KAZAN)], ['Москва', 'Казань'])

    def test_no_city(self):
        for address in (AMSTERDAM, NAMELESS, UNKNOWN, '2a02:6b8::1', '172.18.0.5', '10.0.0.1', '127.0.0.1', 'abc', '', None):
            with self.subTest(address), self.assertNoLogs('shop'):
                self.assertIsNone(ip_cities.city_of(address))

    def test_no_file(self):
        self.path.unlink()
        with self.assertNoLogs('shop'):
            self.assertIsNone(ip_cities.city_of(MOSCOW))

    def test_broken_file(self):
        for content in (b'', b'<html>', database()[:60]):
            with self.subTest(content[:10]):
                self.path.write_bytes(content)
                with self.assertLogs('shop', 'ERROR') as logs:
                    self.assertIsNone(ip_cities.city_of(MOSCOW))
                self.assertNotIn(MOSCOW, logs.output[0])


class InstallTests(DatabaseMixin, SimpleTestCase):
    def assert_kept(self):
        self.assertEqual(self.path.read_bytes(), database())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_replaces_the_file(self):
        new = database({**CITIES, 78: ('Уфа', 'RU')})
        ip_cities.install(archive(new))
        self.assertEqual(self.path.read_bytes(), new)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(ip_cities.city_of(KAZAN), 'Уфа')

    def test_first_file(self):
        self.path.unlink()
        self.path.parent.rmdir()
        ip_cities.install(archive(database()))
        self.assert_kept()

    def test_unusable_archives_leave_the_file(self):
        for name, content in (('not a zip', io.BytesIO(b'<html>')), ('another file', archive(database(), 'other.dat')),
                              ('not a database', archive(b'<html>')), ('without the probe', archive(database({78: ('Казань', 'RU')})))):
            with self.subTest(name):
                with self.assertRaises(Exception):
                    ip_cities.install(content)
                self.assert_kept()

    def test_too_large(self):
        with mock.patch.object(ip_cities, 'MAX_SIZE', 10), self.assertRaisesMessage(ValueError, 'larger'):
            ip_cities.install(archive(database()))
        self.assert_kept()


class UpdateTests(DatabaseMixin, TestCase):
    def setUp(self):
        super().setUp()
        mock_constance(self)

    def check(self):
        return HealthCheck.objects.get(operation=integrations.update_ip_cities.name)

    def test_downloads_the_file(self):
        self.path.unlink()
        with mock.patch('shop.tasks.integrations.urlopen', return_value=archive(database())) as urlopen:
            integrations.update_ip_cities()
        urlopen.assert_called_once_with(ip_cities.URL, timeout=integrations.TIMEOUT)
        self.assertEqual(ip_cities.city_of(KAZAN), 'Казань')
        self.assertIsNotNone(self.check().last_success_at)

    def test_failures_are_retried_and_recorded(self):
        for name, answer in (('network', {'side_effect': URLError('unreachable')}), ('cut off', {'return_value': io.BytesIO(archive(database()).read()[:100])})):
            with self.subTest(name), mock.patch('shop.tasks.integrations.urlopen', **answer), \
                    mock.patch.object(integrations.update_ip_cities, 'retry', side_effect=Retry) as retry:
                with self.assertRaises(Retry):
                    integrations.update_ip_cities()
                retry.assert_called_once()
        self.assertEqual(self.check().failures, 2)
        self.assertEqual(self.path.read_bytes(), database())

    def test_operation_is_the_systems(self):
        """ Its failures are no business of the managers """
        self.assertEqual(health.group(integrations.update_ip_cities.name), health.SYSTEM_GROUP)


class RegistrationTests(DatabaseMixin, test_api_orders.Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.multiple('sewingworld.api.orders', notify_user_order_new_mail=mock.DEFAULT, notify_user_order_new_sms=mock.DEFAULT))

    def registered(self, address=KAZAN, path='/api/v0/orders/', body=None):
        self.client = signed_in(ShopUser.objects.get(pk=self.user.pk))
        if body is None:
            basket = self.client.post('/api/v0/baskets/').json()['id']
            self.client.post(f'/api/v0/baskets/{basket}/add/', {'product': 1}, format='json')
        response = self.client.post(path, body, format='json', headers={'X-Real-IP': address})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn('Казань', response.content.decode())  # the buyer isn't told
        return Order.objects.get(pk=response.json()['id'])

    def test_order_keeps_the_hint_apart_from_its_city(self):
        order = self.registered()
        self.assertEqual((order.meta, order.city), ({'ipCity': 'Казань'}, ''))

    def test_beside_the_metrika_client_id(self):
        with mock.patch.object(metrika, 'checkout_meta', return_value={'clientID': '1'}):
            self.assertEqual(self.registered().meta, {'clientID': '1', 'ipCity': 'Казань'})

    def test_buyer_with_a_city(self):
        ShopUser.objects.filter(pk=self.user.pk).update(city='Тула')
        order = self.registered()
        self.assertEqual((order.meta, order.city), (None, 'Тула'))

    def test_address_without_a_city(self):
        self.assertIsNone(self.registered(AMSTERDAM).meta)

    def test_broken_database_does_not_stop_orders(self):
        self.path.write_bytes(b'<html>')
        with self.assertLogs('shop', 'ERROR'):
            self.assertIsNone(self.registered().meta)

    def test_preorder(self):
        self.assertEqual(self.registered(path='/api/v0/orders/preorder/', body={'product': 1}).meta, {'ipCity': 'Казань'})


class AdminTests(test_order_admin.Base):
    def shown(self, order):
        """ Whether the order's page shows the hint """
        response = self.admin.change_view(self.request(query={}), str(order.pk))
        html = response.render().content.decode()
        self.assertEqual('Город по IP' in html, 'Казань' in html)
        return 'Казань' in html

    def test_hint_until_the_order_has_a_city(self):
        order = self.order((self.machine, 1), meta={'ipCity': 'Казань'})
        self.assertTrue(self.shown(order))
        Order.objects.filter(pk=order.pk).update(city='Тула')
        self.assertFalse(self.shown(order))

    def test_orders_without_a_hint(self):
        for meta in (None, {'clientID': '1'}):
            with self.subTest(meta):
                self.assertFalse(self.shown(self.order((self.machine, 1), meta=meta)))


class ScheduleMigrationTests(TestCase):
    def test_schedules_the_update_once_and_takes_it_back(self):
        migration = importlib.import_module('shop.migrations.0318_ip_cities_schedule')
        scheduled = PeriodicTask.objects.filter(task=migration.TASK)
        self.assertEqual(scheduled.count(), 1)  # by the migration
        self.assertEqual(migration.TASK, integrations.update_ip_cities.name)
        migration.unschedule(apps, None)
        self.assertFalse(scheduled.exists())
        migration.schedule(apps, None)
        migration.schedule(apps, None)
        [task] = scheduled
        self.assertEqual((task.interval.every, task.interval.period), (7, 'days'))
        # beat runs it once the start time comes, not a week later
        self.assertFalse(ModelEntry(task).is_due().is_due)
        with mock.patch.object(ModelEntry, '_default_now', return_value=timezone.now() + migration.FIRST_RUN + timedelta(minutes=1)):
            self.assertTrue(ModelEntry(task).is_due().is_due)
