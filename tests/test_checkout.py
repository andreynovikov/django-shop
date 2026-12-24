"""
The checkout steps of an order placed from the cart (sewingworld/api/checkout.py): the site's ways of delivery, the
CDEK choice, read from CDEK through urlopen mocked with the operations of the bundled API schema, the completion, and
the notices of the new order, each sent once (shop/checkout.py). See settings.py on how to run.
"""
import importlib
import threading
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.apps import apps
from django.contrib.admin.models import LogEntry
from django.contrib.admin.sites import site as admin_site
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from openapi_schema_validator import OAS30ReadValidator

from sewingworld.api.checkout import ADDRESS_NEEDED, CDEK_FAILED, CDEK_NEEDED, CITY_NEEDED, CITY_UNKNOWN, \
    DELIVERY_NEEDED, NAME_NEEDED, NOT_OFFERED, ORDER_IN_WORK, POINT_GONE, QUERY_TOO_SHORT, SHIPPED, STORE_NOT_OFFERED
from shop.checkout import completed_within
from shop.models import CdekAccount, Contractor, DeliveryOption, Order, Shipment, ShopUser, StaffNotification, Store, \
    Supplier
from shop.tasks.admin import notify_manager
from shop.tasks.user_interaction import notify_user_order_new_mail, notify_user_order_new_sms

from .clients import StorefrontClient, add_storefront_key, signed_in
from .fixtures import add_city, mock_constance
from .marketplace_api import OpenAPIMock, load_spec, validate_json
from .test_product_admin import AdminPageTests

SPEC = load_spec('marketplaces/cdek.json')
KEYS = {'grant_type': 'client_credentials', 'client_id': 'client-id', 'client_secret': 'client-secret'}
PHONE = '+79161234567'
KALUGA = 438


def office(code='KLG1', kind='PVZ', status='ACTIVE', city_code=KALUGA, city='Калуга', address='ул. Глаголева, 2А', is_handout=True,
           country='RU'):
    """ CDEK's point, as GET /v2/deliverypoints lists it """
    return {
        'code': code, 'uuid': str(uuid4()), 'name': f'Пункт {code}', 'type': kind, 'status': status, 'owner_code': 'cdek',
        'allowed_cod': True, 'have_cash': True, 'have_cashless': True, 'have_fast_payment_system': False,
        'is_dressing_room': False, 'is_handout': is_handout, 'is_reception': True, 'take_only': False, 'phones': [],
        'work_time': 'Пн-Пт 10:00-20:00', 'work_time_list': [{'day': 1, 'time': '10:00/20:00'}],
        'address_comment': 'Вход со двора',
        'location': {
            'country_code': country, 'region_code': 40, 'region': 'Калужская обл.', 'city_code': city_code, 'city': city,
            'postal_code': '248000', 'latitude': 54.51, 'longitude': 36.26, 'address': address,
            'address_full': f'248000, Россия, {city}, {address}'[:255],
        },
    }


def described(code='KLG1', mode='office', address='ул. Глаголева, 2А'):
    """ The point as the checkout shows it """
    return {
        'code': code, 'mode': mode, 'name': f'Пункт {code}', 'city_code': KALUGA, 'city': 'Калуга', 'postal_code': '248000',
        'address': address, 'work_time': 'Пн-Пт 10:00-20:00', 'note': 'Вход со двора', 'latitude': 54.51, 'longitude': 36.26,
    }


class Checkout:
    """ A buyer's new order placed from the cart, on a site that offers pickup, courier, CDEK and Russian Post """

    def setUp(self):
        mock_constance(self)
        cache.clear()
        self.addCleanup(cache.clear)
        add_storefront_key()
        self.site = Site.objects.get_current()
        self.seller = Contractor.objects.create(code='seller', name='ИП Продавец', is_seller=True)
        self.account = CdekAccount.objects.create(seller=self.seller, enabled=True, client_id='client-id',
                                                  client_secret='client-secret')
        self.user = ShopUser.objects.create(phone=PHONE, name='Покупатель', phone_verified=True)
        self.client = signed_in(self.user)
        for position, (delivery, title) in enumerate(((Order.DELIVERY_SELF, 'Самовывоз'), (Order.DELIVERY_COURIER, 'Курьер'),
                                                      (Order.DELIVERY_CDEK, 'СДЭК'), (Order.DELIVERY_POST, 'Почта России')), 1):
            DeliveryOption.objects.create(site=self.site, delivery=delivery, title=title, position=position)
        supplier = Supplier.objects.create(code='м1', code1c='m1', name='Склад магазина', order=1)
        # without Store.save(), which asks the storefront to revalidate its pages; only the first has orders picked up
        self.store, self.no_warehouse, self.closed = Store.objects.bulk_create([
            Store(city=add_city('Тула'), site=self.site, supplier=supplier, address='Ленина, 1', name='Магазин'),
            Store(city=add_city('Тверь'), site=self.site, address='Советская, 2', name='Магазин'),
            Store(city=add_city('Орёл'), site=self.site, supplier=supplier, address='Мира, 3', name='Магазин', enabled=False),
        ])
        self.cdek = OpenAPIMock(self, {'Authorization': 'Bearer token-1', 'Accept': 'application/json'})
        self.enterContext(mock.patch('integrations.cdek.client.urlopen', side_effect=self.cdek))
        self.notices = self.enterContext(mock.patch.multiple(
            'sewingworld.api.checkout', notify_manager=mock.DEFAULT, notify_user_order_new_mail=mock.DEFAULT,
            notify_user_order_new_sms=mock.DEFAULT, ym_upload_user=mock.DEFAULT,
        ))
        self.publish = self.enterContext(mock.patch('sewingworld.notifications.publish'))

    def order(self, **fields):
        return Order.objects.create(**{
            'user': self.user, 'site': self.site, 'seller': self.seller, 'name': 'Покупатель', 'phone': PHONE,
            'city': 'Калуга', 'basket_checkout_key': f'{self.site.pk}:{uuid4()}', **fields,
        })

    def expect_token(self):
        response = {'access_token': 'token-1', 'expires_in': 3599, 'token_type': 'bearer', 'scope': 'order:all', 'jti': str(uuid4())}
        self.cdek.expect(SPEC, '/v2/oauth/token', 'POST', response, form=KEYS, headers={'Authorization': None})

    def expect_point(self, code, *points, status=200):
        self.cdek.expect(SPEC, '/v2/deliverypoints', 'GET', list(points) if status == 200 else b'Bad gateway',
                         query={'code': [code], 'country_code': ['RU']}, status=status)

    def expect_city(self, code, *cities, country='RU'):
        self.cdek.expect(SPEC, '/v2/location/cities', 'GET', [
            {'code': code, 'city': city, 'city_uuid': str(uuid4()), 'country': 'Россия', 'country_code': country,
             'region': 'Калужская обл.', 'payment_limit': -1} for city in cities
        ], query={'code': [str(code)], 'country_codes': ['RU']})

    def choose(self, order, **choice):
        return self.client.put(f'/api/v0/orders/{order.pk}/delivery/', choice, format='json')

    def complete(self, order):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(f'/api/v0/orders/{order.pk}/complete/')

    def draft(self, order, **fields):
        return Shipment.objects.create(**{
            'order': order, 'account': self.account, 'origin': Shipment.ORIGIN_BUYER, 'state': Shipment.STATE_DRAFT,
            'mode': Shipment.MODE_OFFICE, 'point_code': 'KLG1', 'point_address': 'Калуга, ул. Глаголева, 2А',
            'city_code': KALUGA, 'city': 'Калуга', **fields,
        })


class Base(Checkout, TestCase):
    pass


class OrderOfTheCheckoutTests(Base):
    """ Every step works only on the caller's own new order placed from the cart """
    PATHS = ('delivery/', 'delivery/cdek/cities/?q=Калу', 'delivery/cdek/points/?city=438&mode=office')

    def test_another_users_or_a_missing_order(self):
        other = self.order(user=ShopUser.objects.create(phone='+79160000000'))
        for target in (other, SimpleNamespace(pk=999), SimpleNamespace(pk='²')):
            for path in self.PATHS:
                with self.subTest(target.pk, path=path):
                    self.assertEqual(self.client.get(f'/api/v0/orders/{target.pk}/{path}').status_code, 404)
            self.assertEqual(self.choose(target, delivery=Order.DELIVERY_COURIER).status_code, 404)
            self.assertEqual(self.complete(target).status_code, 404)
        other.refresh_from_db()
        self.assertEqual((other.delivery, other.checkout_completed), (Order.DELIVERY_UNKNOWN, None))

    def test_order_in_work_or_not_from_the_cart(self):
        orders = [self.order(status=status) for status in (Order.STATUS_ACCEPTED, Order.STATUS_CANCELED, Order.STATUS_RESERVED)]
        orders.append(self.order(basket_checkout_key=None))  # a preorder, or one placed by a store assistant
        for order in orders:
            for path in self.PATHS:
                with self.subTest(order.status, path=path):
                    response = self.client.get(f'/api/v0/orders/{order.pk}/{path}')
                    self.assertEqual((response.status_code, response.json()), (409, {'detail': ORDER_IN_WORK}))
            self.assertEqual(self.choose(order, delivery=Order.DELIVERY_COURIER).status_code, 409)
            self.assertEqual(self.complete(order).status_code, 409)
            order.refresh_from_db()
            self.assertEqual((order.delivery, order.checkout_completed), (Order.DELIVERY_UNKNOWN, None))
        self.assertFalse(LogEntry.objects.exists())

    def test_anonymous(self):
        order = self.order()
        self.assertEqual(StorefrontClient().get(f'/api/v0/orders/{order.pk}/delivery/').status_code, 403)
        self.assertEqual(StorefrontClient().post(f'/api/v0/orders/{order.pk}/complete/').status_code, 403)

    def test_order_shows_its_checkout(self):
        order = self.order()
        self.draft(order)
        Order.objects.filter(pk=order.pk).update(delivery=Order.DELIVERY_CDEK)
        data = self.client.get(f'/api/v0/orders/{order.pk}/').json()
        self.assertEqual((data['in_checkout'], data['checkout_completed'], data['city']), (True, None, 'Калуга'))
        self.assertEqual(data['shipment'], {'mode': 'office', 'point_code': 'KLG1', 'point_address': 'Калуга, ул. Глаголева, 2А',
                                            'city_code': KALUGA, 'city': 'Калуга', 'tariff_code': None, 'period_min': None,
                                            'period_max': None, 'cdek_number': ''})
        listed = self.client.get('/api/v0/orders/').json()['results']
        self.assertEqual([(item['id'], item['in_checkout']) for item in listed], [(order.pk, True)])

        Order.objects.filter(pk=order.pk).update(delivery=Order.DELIVERY_COURIER, checkout_completed=timezone.now())
        data = self.client.get(f'/api/v0/orders/{order.pk}/').json()
        self.assertEqual((data['in_checkout'], data['shipment']), (False, None))
        self.assertIsNotNone(data['checkout_completed'])


class OptionsTests(Base):
    def options(self, order):
        response = self.client.get(f'/api/v0/orders/{order.pk}/delivery/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_the_sites_options_in_their_order(self):
        options = self.options(self.order())
        self.assertEqual([(option['delivery'], option['title'], option['cdek']) for option in options],
                         [(3, 'Самовывоз', False), (1, 'Курьер', False), (12, 'СДЭК', True), (8, 'Почта России', False)])
        # pickup at the enabled stores that have a warehouse
        self.assertEqual([[store['id'] for store in option['stores']] for option in options], [[self.store.pk], [], [], []])

    def test_pickup_needs_a_store_and_cdek_the_sellers_account(self):
        Store.objects.update(supplier=None)
        CdekAccount.objects.update(enabled=False)
        self.assertEqual([option['delivery'] for option in self.options(self.order())], [1, 8])
        # an order of a seller without an account at all
        self.assertEqual([option['delivery'] for option in self.options(self.order(seller=None))], [1, 8])

    def test_disabled_options_and_those_of_other_sites(self):
        DeliveryOption.objects.filter(delivery=Order.DELIVERY_POST).update(enabled=False)
        other = Site.objects.create(domain='other.test', name='other')
        DeliveryOption.objects.create(site=other, delivery=Order.DELIVERY_TRANSPORT, title='ТК')
        self.assertEqual([option['delivery'] for option in self.options(self.order())], [3, 1, 12])


class ChoiceTests(Base):
    def test_courier(self):
        order = self.order(delivery_info='Было')
        response = self.choose(order, delivery=Order.DELIVERY_COURIER)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['delivery'], response.json()['shipment']), (Order.DELIVERY_COURIER, None))
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.store, order.delivery_info), (Order.DELIVERY_COURIER, None, ''))
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertEqual(entry.user, self.user)
        self.assertIn('доставка: курьер', entry.change_message)

    def test_pickup_at_one_of_the_stores(self):
        order = self.order()
        for store in (None, self.no_warehouse, self.closed):
            with self.subTest(store):
                response = self.choose(order, delivery=Order.DELIVERY_SELF, store=getattr(store, 'pk', None))
                self.assertEqual((response.status_code, response.json()), (400, {'store': [STORE_NOT_OFFERED]}))
        response = self.choose(order, delivery=Order.DELIVERY_SELF, store=self.store.pk)
        self.assertEqual((response.status_code, response.json()['store']['id']), (200, self.store.pk))
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.store), (Order.DELIVERY_SELF, self.store))
        self.assertIn('Ленина, 1', LogEntry.objects.get(object_id=str(order.pk)).change_message)

        # another option takes the store away
        self.assertEqual(self.choose(order, delivery=Order.DELIVERY_POST).status_code, 200)
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.store), (Order.DELIVERY_POST, None))

    def test_only_the_sites_options(self):
        DeliveryOption.objects.filter(delivery=Order.DELIVERY_POST).update(enabled=False)
        order = self.order()
        for delivery in (Order.DELIVERY_POST, Order.DELIVERY_TRANSPORT, Order.DELIVERY_EXPRESS, 0):
            with self.subTest(delivery):
                response = self.choose(order, delivery=delivery)
                self.assertEqual((response.status_code, response.json()), (400, {'delivery': [NOT_OFFERED]}))
        self.assertEqual(self.choose(order).status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.delivery, Order.DELIVERY_UNKNOWN)

    def test_cdek_point_is_read_from_cdek(self):
        order = self.order()
        self.expect_token()
        self.expect_point('KLG1', office(address='ул. Кирова, 1'))
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code='KLG1')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['shipment'], {'mode': 'office', 'point_code': 'KLG1', 'point_address': 'Калуга, ул. Кирова, 1',
                                                       'city_code': KALUGA, 'city': 'Калуга', 'tariff_code': None, 'period_min': None,
                                                       'period_max': None, 'cdek_number': ''})
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.delivery_info), (Order.DELIVERY_CDEK, 'СДЭК, пункт выдачи KLG1: Калуга, ул. Кирова, 1'))
        shipment = order.shipments.get()
        self.assertEqual((shipment.account, shipment.origin, shipment.state, shipment.mode, shipment.point_code, shipment.city_code),
                         (self.account, Shipment.ORIGIN_BUYER, Shipment.STATE_DRAFT, Shipment.MODE_OFFICE, 'KLG1', KALUGA))
        self.cdek.assert_consumed()

    def test_cdek_point_with_a_long_address(self):
        order = self.order()
        self.expect_token()
        address = ('ул. ' + 'Очень длинная ' * 18)[:250]  # CDEK allows 255; with the city it is longer than a shipment keeps
        self.expect_point('KLG1', office(address=address))
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code='KLG1')
        self.assertEqual(response.status_code, 200, response.content)
        shipment = order.shipments.get()
        self.assertEqual(shipment.point_address, f'Калуга, {address}'[:255])
        order.refresh_from_db()
        self.assertEqual(order.delivery_info, f'СДЭК, пункт выдачи KLG1: Калуга, {address}')

    def test_cdek_parcel_lockers_are_no_longer_chosen(self):
        order = self.order()
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='postamat', city_code=KALUGA, point_code='KLG5')
        self.assertEqual((response.status_code, list(response.json())), (400, ['mode']))
        # an order that has one already shows it
        self.draft(order, mode=Shipment.MODE_POSTAMAT, point_code='KLG5')
        Order.objects.filter(pk=order.pk).update(delivery=Order.DELIVERY_CDEK)
        response = self.client.get(f'/api/v0/orders/{order.pk}/')
        self.assertEqual((response.json()['shipment']['mode'], response.json()['shipment']['point_code']), ('postamat', 'KLG5'))

    def test_another_cdek_point_voids_the_quote(self):
        order = self.order()
        shipment = self.draft(order, tariff_code=136, tariff_name='Посылка', price_prepaid=500, price_cod=500)
        self.expect_token()
        for code, tariff in (('KLG1', 136), ('KLG2', None)):
            with self.subTest(code):
                self.expect_point(code, office(code))
                response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code=code)
                self.assertEqual(response.status_code, 200, response.content)
                shipment.refresh_from_db()
                self.assertEqual((shipment.point_code, shipment.tariff_code), (code, tariff))

    def test_cdek_point_where_parcels_cannot_be_taken(self):
        order = self.order()
        self.expect_token()
        for code, points in (('KLG1', [office(status='CLOSED')]), ('KLG1', [office(is_handout=False)]), ('KLG5', [office('KLG5', kind='POSTAMAT')]),
                             ('KLG9', []), ('ALA1', [office('ALA1', country='KZ')])):
            with self.subTest(code, points=points):
                self.expect_point(code, *points)
                response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code=code)
                self.assertEqual((response.status_code, response.json()), (400, {'point_code': [POINT_GONE]}))
        self.assertFalse(Shipment.objects.exists())
        order.refresh_from_db()
        self.assertEqual(order.delivery, Order.DELIVERY_UNKNOWN)

    def test_cdek_to_the_door(self):
        order = self.order(city='Калуга, Калужская обл.', address='ул. Ленина, 5, кв. 7')
        self.expect_token()
        self.expect_city(KALUGA, 'Калуга')
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='door', city_code=KALUGA)
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertEqual((order.delivery_info, order.city, order.address), ('СДЭК до двери, Калуга', 'Калуга', 'ул. Ленина, 5, кв. 7'))
        shipment = order.shipments.get()
        self.assertEqual((shipment.mode, shipment.point_code, shipment.point_address, shipment.city), (Shipment.MODE_DOOR, '', '', 'Калуга'))

        for cities, country in (((), 'RU'), (('Алматы',), 'KZ')):
            with self.subTest(cities, country=country):
                self.expect_city(4242, *cities, country=country)
                response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='door', city_code=4242)
                self.assertEqual((response.status_code, response.json()), (400, {'city_code': [CITY_UNKNOWN]}))

    def test_cdek_choice_is_whole(self):
        order = self.order()
        for choice, errors in (
            ({}, {'mode': [CDEK_NEEDED], 'city_code': [CDEK_NEEDED]}),
            ({'mode': 'office', 'city_code': KALUGA}, {'point_code': [CDEK_NEEDED]}),
            ({'mode': 'door', 'city_code': KALUGA, 'point_code': 'KLG1'}, {'point_code': ['До двери пункт выдачи не выбирают']}),
        ):
            with self.subTest(choice):
                response = self.choose(order, delivery=Order.DELIVERY_CDEK, **choice)
                self.assertEqual((response.status_code, response.json()), (400, errors))
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='pickup', city_code=KALUGA, point_code='KLG1')
        self.assertEqual((response.status_code, list(response.json())), (400, ['mode']))

    def test_cdek_needs_the_sellers_account(self):
        order = self.order()
        CdekAccount.objects.update(enabled=False)
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code='KLG1')
        self.assertEqual((response.status_code, response.json()), (400, {'delivery': [NOT_OFFERED]}))

    def test_cdek_failure(self):
        order = self.order()
        self.expect_token()
        self.expect_point('KLG1', status=502)
        response = self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code='KLG1')
        self.assertEqual((response.status_code, response.json()), (503, {'detail': CDEK_FAILED}))
        self.assertFalse(Shipment.objects.exists())

    def test_another_choice_replaces_or_deletes_the_draft(self):
        order = self.order()
        self.expect_token()
        self.expect_point('KLG1', office())
        self.expect_point('KLG2', office('KLG2', address='ул. Кирова, 1'))
        self.assertEqual(self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code='KLG1').status_code, 200)
        draft = order.shipments.get()
        self.assertEqual(self.choose(order, delivery=Order.DELIVERY_CDEK, mode='office', city_code=KALUGA, point_code='KLG2').status_code, 200)
        self.assertEqual(order.shipments.get().pk, draft.pk)
        draft.refresh_from_db()
        self.assertEqual((draft.point_code, draft.point_address), ('KLG2', 'Калуга, ул. Кирова, 1'))

        self.assertEqual(self.choose(order, delivery=Order.DELIVERY_COURIER).status_code, 200)
        self.assertFalse(order.shipments.exists())
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.delivery_info), (Order.DELIVERY_COURIER, ''))

    def test_shipment_of_the_managers_is_kept(self):
        order = self.order(delivery=Order.DELIVERY_CDEK)
        for origin, state in ((Shipment.ORIGIN_ATTACHED, Shipment.STATE_REGISTERED), (Shipment.ORIGIN_BUYER, Shipment.STATE_FAILED)):
            with self.subTest(origin, state=state):
                shipment = self.draft(order, origin=origin, state=state)
                response = self.choose(order, delivery=Order.DELIVERY_COURIER)
                self.assertEqual((response.status_code, response.json()), (409, {'detail': SHIPPED}))
                self.assertTrue(Shipment.objects.filter(pk=shipment.pk).exists())
                shipment.delete()
        order.refresh_from_db()
        self.assertEqual(order.delivery, Order.DELIVERY_CDEK)


class CdekSearchTests(Base):
    def test_cities(self):
        order = self.order()
        self.expect_token()
        self.cdek.expect(SPEC, '/v2/location/suggest/cities', 'GET', [
            {'city_uuid': str(uuid4()), 'code': KALUGA, 'full_name': 'Калуга, Калужская обл., Россия', 'country_code': 'RU'},
        ], query={'name': ['Калу'], 'country_code': ['RU']})
        for _ in range(2):  # the second from the cache
            response = self.client.get(f'/api/v0/orders/{order.pk}/delivery/cdek/cities/', {'q': ' Калу '})
            self.assertEqual((response.status_code, response.json()), (200, [{'code': KALUGA, 'name': 'Калуга, Калужская обл., Россия'}]))
        self.cdek.assert_consumed()

    def test_too_short_a_query(self):
        order = self.order()
        for query in ('', 'К', ' К '):
            with self.subTest(query):
                response = self.client.get(f'/api/v0/orders/{order.pk}/delivery/cdek/cities/', {'q': query})
                self.assertEqual((response.status_code, response.json()), (400, {'q': [QUERY_TOO_SHORT]}))

    def test_points_where_parcels_can_be_taken(self):
        order = self.order()
        self.expect_token()
        self.cdek.expect(SPEC, '/v2/deliverypoints', 'GET', [
            office(), office('KLG2', status='CLOSED'), office('KLG3', is_handout=False), office('KLG4', kind='POSTAMAT'),
            office('MSK1', city_code=44, city='Москва'), office('ALA1', country='KZ'),
            office('K' * 51),  # a code longer than a shipment keeps
        ], query={'city_code': [str(KALUGA)], 'type': ['PVZ'], 'is_handout': ['true'], 'country_code': ['RU']})
        for _ in range(2):  # the second from the cache
            response = self.client.get(f'/api/v0/orders/{order.pk}/delivery/cdek/points/', {'city': KALUGA, 'mode': 'office'})
            self.assertEqual((response.status_code, response.json()), (200, [described()]))
        self.cdek.assert_consumed()

    def test_invalid_points_query(self):
        order = self.order()
        for params in ({'city': KALUGA, 'mode': 'postamat'}, {'city': KALUGA, 'mode': 'door'}, {'city': 'Калуга', 'mode': 'office'}, {'mode': 'office'}):
            with self.subTest(params):
                self.assertEqual(self.client.get(f'/api/v0/orders/{order.pk}/delivery/cdek/points/', params).status_code, 400)

    def test_only_while_the_site_offers_cdek(self):
        order = self.order()
        DeliveryOption.objects.filter(delivery=Order.DELIVERY_CDEK).update(enabled=False)
        for path in ('delivery/cdek/cities/?q=Калу', 'delivery/cdek/points/?city=438&mode=office'):
            with self.subTest(path):
                response = self.client.get(f'/api/v0/orders/{order.pk}/{path}')
                self.assertEqual((response.status_code, response.json()), (400, {'detail': NOT_OFFERED}))

    def test_refusals_as_the_schema_has_them(self):
        # the storefronts' contract tests check each answer against the schema
        with GENERATOR_STATS.silence():  # warnings about the reviews app
            schema = SchemaGenerator().get_schema(request=None, public=True)
        order = self.order()
        cities, points = '/api/v0/orders/{id}/delivery/cdek/cities/', '/api/v0/orders/{id}/delivery/cdek/points/'
        for offered in (True, False):
            DeliveryOption.objects.filter(delivery=Order.DELIVERY_CDEK).update(enabled=offered)
            for path, params in ((cities, {'q': 'К' if offered else 'Калу'}), (points, {'city': 'Калуга', 'mode': 'door'} if offered else {'city': KALUGA, 'mode': 'office'})):
                with self.subTest(path, offered=offered):
                    response = self.client.get(path.replace('{id}', str(order.pk)), params)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual('detail' in response.json(), not offered)
                    validate_json(schema, OAS30ReadValidator, schema['paths'][path]['get']['responses']['400'], response.json())

    def test_cdek_failure(self):
        order = self.order()
        self.expect_token()
        self.cdek.expect(SPEC, '/v2/location/suggest/cities', 'GET', b'Bad gateway', query={'name': ['Калу'], 'country_code': ['RU']},
                         status=502)
        response = self.client.get(f'/api/v0/orders/{order.pk}/delivery/cdek/cities/', {'q': 'Калу'})
        self.assertEqual((response.status_code, response.json()), (503, {'detail': CDEK_FAILED}))


class CompletionTests(Base):
    def test_details_and_delivery_needed(self):
        order = self.order(name=' ', city='')
        response = self.complete(order)
        self.assertEqual((response.status_code, response.json()),
                         (400, {'name': [NAME_NEEDED], 'city': [CITY_NEEDED], 'delivery': [DELIVERY_NEEDED]}))
        order.refresh_from_db()
        self.assertIsNone(order.checkout_completed)
        for notice in self.notices.values():
            notice.delay.assert_not_called()

    def test_address_of_a_delivery_to_the_door(self):
        for delivery in (Order.DELIVERY_COURIER, Order.DELIVERY_POST, Order.DELIVERY_TRANSPORT):
            with self.subTest(delivery):
                response = self.complete(self.order(delivery=delivery))
                self.assertEqual((response.status_code, response.json()), (400, {'address': [ADDRESS_NEEDED]}))
        door = self.order(delivery=Order.DELIVERY_CDEK)
        self.draft(door, mode=Shipment.MODE_DOOR, point_code='', point_address='')
        response = self.complete(door)
        self.assertEqual((response.status_code, response.json()), (400, {'address': [ADDRESS_NEEDED]}))
        # a pickup point and pickup at a store need none
        point = self.order(delivery=Order.DELIVERY_CDEK)
        self.draft(point)
        self.assertEqual(self.complete(point).status_code, 200)
        self.assertEqual(self.complete(self.order(delivery=Order.DELIVERY_SELF, store=self.store)).status_code, 200)

    def test_cdek_without_a_choice(self):
        response = self.complete(self.order(delivery=Order.DELIVERY_CDEK, address='ул. Ленина, 5'))
        self.assertEqual((response.status_code, response.json()), (400, {'delivery': [CDEK_NEEDED]}))

    def test_site_without_options(self):
        DeliveryOption.objects.all().delete()
        self.assertEqual(self.complete(self.order()).status_code, 200)

    def test_options_the_order_is_not_offered(self):
        # pickup without a store with a warehouse, CDEK without the seller's account: the buyer has nothing to choose
        DeliveryOption.objects.exclude(delivery__in=(Order.DELIVERY_SELF, Order.DELIVERY_CDEK)).delete()
        Store.objects.update(supplier=None)
        CdekAccount.objects.update(enabled=False)
        self.assertEqual(self.complete(self.order()).status_code, 200)

    def test_completed_once(self):
        order = self.order(delivery=Order.DELIVERY_COURIER, address='ул. Ленина, 5')
        response = self.complete(order)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['in_checkout'], False)
        order.refresh_from_db()
        completed = order.checkout_completed
        self.assertIsNotNone(completed)
        entry = LogEntry.objects.get(object_id=str(order.pk))
        self.assertEqual(entry.user, self.user)
        self.assertIn('оформление завершено', entry.change_message)

        # the repeat, even once managers have taken the order up, answers it as it is
        Order.objects.filter(pk=order.pk).update(status=Order.STATUS_ACCEPTED)
        response = self.complete(order)
        self.assertEqual((response.status_code, response.json()['status']), (200, Order.STATUS_ACCEPTED))
        order.refresh_from_db()
        self.assertEqual(order.checkout_completed, completed)
        self.assertEqual(LogEntry.objects.filter(object_id=str(order.pk)).count(), 1)
        for notice in ('notify_manager', 'notify_user_order_new_mail', 'notify_user_order_new_sms'):
            self.notices[notice].delay.assert_called_once_with(order.pk)
        # no contact for Metrika without its client id
        self.notices['ym_upload_user'].delay.assert_not_called()


class NoticesAtCompletionTests(Base):
    """ Completing the checkout sends the notices whose delay isn't over: the managers' 5 minutes, the buyer's 30 """

    def completed_after(self, minutes, **fields):
        order = self.order(delivery=Order.DELIVERY_SELF, store=self.store, **fields)
        Order.objects.filter(pk=order.pk).update(created=timezone.now() - timedelta(minutes=minutes))
        self.assertEqual(self.complete(order).status_code, 200)
        return order

    def sent(self):
        return {name for name, notice in self.notices.items() if notice.delay.called}

    def test_within_five_minutes(self):
        order = self.completed_after(4)
        self.assertEqual(self.sent(), {'notify_manager', 'notify_user_order_new_mail', 'notify_user_order_new_sms'})
        self.notices['notify_manager'].delay.assert_called_once_with(order.pk)

    def test_within_half_an_hour(self):
        self.completed_after(10)
        self.assertEqual(self.sent(), {'notify_user_order_new_mail', 'notify_user_order_new_sms'})

    def test_later(self):
        self.completed_after(40)
        self.assertEqual(self.sent(), set())

    def test_managers_who_get_no_mail(self):
        StaffNotification.objects.create(event=StaffNotification.ORDER, mail=False)
        self.completed_after(1)
        self.assertEqual(self.sent(), {'notify_user_order_new_mail', 'notify_user_order_new_sms'})

    def test_contact_for_metrika(self):
        order = self.completed_after(40, meta={'clientID': '123'})
        self.notices['ym_upload_user'].delay.assert_called_once_with(self.user.pk, order.pk)


class DelayedNoticeTests(Base):
    """ A delayed notice is skipped when the completion within its delay sent it """

    def completed(self, minutes):
        order = self.order()
        if minutes is not None:
            Order.objects.filter(pk=order.pk).update(checkout_completed=order.created + timedelta(minutes=minutes))
        return order

    def test_completed_within(self):
        for minutes, within in ((None, (False, False)), (4, (True, True)), (10, (False, True)), (40, (False, False))):
            with self.subTest(minutes):
                order = self.completed(minutes)
                self.assertEqual((completed_within(order.pk, 300), completed_within(order.pk, 1800)), within)
        self.assertFalse(completed_within(999, 300))

    def test_tasks_skip_what_was_sent(self):
        order = self.completed(4)
        for task, module in ((notify_manager, 'admin'), (notify_user_order_new_sms, 'user_interaction'),
                             (notify_user_order_new_mail, 'user_interaction')):
            with self.subTest(task.name), mock.patch(f'shop.tasks.{module}.existing_order', return_value=None) as existing:
                self.assertEqual(task.run(order.pk, checkout_delay=300.0), 'sent at completion')
                existing.assert_not_called()
                # queued before the checkout steps, without the delay: sent as before
                task.run(order.pk)
                existing.assert_called_once_with(order.pk)

    def test_tasks_send_what_wasnt_sent(self):
        order = self.completed(10)
        with mock.patch('shop.tasks.admin.existing_order', return_value=None) as existing:
            self.assertIsNone(notify_manager.run(order.pk, checkout_delay=300.0))
        existing.assert_called_once_with(order.pk)


class CompletionRaceTests(Checkout, TransactionTestCase):
    """ The delayed notice runs while the completion holds the order's lock """
    serialized_rollback = True  # the current Site from migrations, which an earlier TransactionTestCase flushes

    def test_waits_for_the_completion(self):
        order = self.order()
        locked, checked = threading.Event(), []

        def check():
            try:
                locked.wait(5)
                checked.append(completed_within(order.pk, 300))
            finally:
                connection.close()

        thread = threading.Thread(target=check)
        thread.start()
        with transaction.atomic():
            Order.objects.select_for_update().get(pk=order.pk)
            locked.set()
            thread.join(0.5)
            self.assertTrue(thread.is_alive())  # waiting for the lock
            Order.objects.filter(pk=order.pk).update(checkout_completed=timezone.now())
        thread.join(5)
        self.assertEqual(checked, [True])


class SeededOptionsTests(TestCase):
    def test_storefronts_get_the_starting_options(self):
        migration = importlib.import_module('shop.migrations.0310_checkout_delivery')
        sites = [Site.objects.create(domain=domain, name=domain) for domain in ('janome.club', 'dor-tak.ru')]
        Site.objects.create(domain='familysew.ru', name='familysew.ru')
        DeliveryOption.objects.create(site=sites[0], delivery=Order.DELIVERY_POST, title='Почта', position=9, enabled=False)
        for _ in range(2):
            migration.add_options(apps, None)
        self.assertEqual(
            [(option.site.domain, option.delivery, option.position, option.enabled) for option in DeliveryOption.objects.all()],
            [('dor-tak.ru', 3, 1, True), ('dor-tak.ru', 1, 2, True), ('dor-tak.ru', 12, 3, True), ('dor-tak.ru', 8, 4, True),
             ('janome.club', 3, 1, True), ('janome.club', 1, 2, True), ('janome.club', 12, 3, True), ('janome.club', 8, 9, False)],
        )

    def test_earlier_new_orders_are_no_longer_in_checkout(self):
        migration = importlib.import_module('shop.migrations.0310_checkout_delivery')
        user = ShopUser.objects.create(phone=PHONE)
        site = Site.objects.get_current()
        placed = Order.objects.create(user=user, site=site, basket_checkout_key=f'{site.pk}:1')
        preorder = Order.objects.create(user=user, site=site)
        accepted = Order.objects.create(user=user, site=site, basket_checkout_key=f'{site.pk}:2', status=Order.STATUS_ACCEPTED)
        migration.complete_earlier_checkouts(apps, None)
        for order, completed in ((placed, placed.created), (preorder, None), (accepted, None)):
            order.refresh_from_db()
            self.assertEqual(order.checkout_completed, completed)
        self.assertFalse(placed.in_checkout)


@override_settings(ROOT_URLCONF='tests.test_order_admin')  # the admin's URLs
class OptionsOfSiteAdminTests(AdminPageTests):
    """ The options on the site's page of the admin, which staff drag into the order of the checkout """

    def setUp(self):
        super().setUp()
        add_storefront_key()  # the site's profile, which the page needs
        self.site = Site.objects.get_current()
        self.post, self.courier, self.pickup = (
            DeliveryOption.objects.create(site=self.site, delivery=delivery, title=title, position=position)
            for delivery, title, position in ((Order.DELIVERY_POST, 'Почта России', 3), (Order.DELIVERY_COURIER, 'Курьер', 2),
                                              (Order.DELIVERY_SELF, 'Самовывоз', 1)))

    def page(self, data=None):
        return admin_site._registry[Site].change_view(self.request(data), str(self.site.pk))

    def options(self):
        return [(option.title, option.position) for option in DeliveryOption.objects.filter(site=self.site)]

    def test_dragged_and_added(self):
        page = self.page()
        data = self.form_data(page, 'site_form')
        self.assertContains(page, 'adminsortable2/js/adminsortable2')
        self.assertEqual([data[f'delivery_options-{row}-id'] for row in range(3)],
                         [[str(option.pk)] for option in (self.pickup, self.courier, self.post)])
        # the script numbers the rows as they stand after the drag; a new row is left as the page made it
        for row, position in enumerate((2, 3, 1)):
            data[f'delivery_options-{row}-position'] = [str(position)]
        new = {name.replace('__prefix__', '3'): value for name, value in data.items() if '__prefix__' in name}
        data.update(new)
        data['delivery_options-3-delivery'] = [str(Order.DELIVERY_CDEK)]
        data['delivery_options-3-title'] = ['СДЭК']
        data['delivery_options-TOTAL_FORMS'] = ['4']
        self.assertEqual(self.page(data).status_code, 302)
        self.assertEqual(self.options(), [('Почта России', 1), ('Самовывоз', 2), ('Курьер', 3), ('СДЭК', 4)])
