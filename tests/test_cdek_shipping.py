"""
Shipping orders by CDEK: the buyer's price, the boxes and the quotes, the registration of shipments and its answers,
by itself once an order is collected and paid, the popup of the order's page, and the printed forms. urlopen is mocked
as in test_cdek.py. See settings.py on how to run.
"""
import json
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock
from urllib.error import HTTPError
from uuid import UUID, uuid4

from django.contrib.admin.sites import site as admin_site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.utils import timezone

from celery.exceptions import Retry

from integrations.cdek import packages, places, pricing, printing, quotes, registration, tasks, tracking
from integrations.cdek.client import CdekError, ShippingError
from shop.admin import order_cdek
from shop.admin.forms import CdekAccountAdminForm, SupplierAdminForm
from shop.models import Box, CdekAccount, Contractor, HealthCheck, Integration, Order, SalesAction, Shipment, ShopUser, Supplier

from .fixtures import add_product
from .test_cdek import FIRST, NUMBER, ORDER, ORDERS, SECOND, SPEC, CdekTestCase, cdek_order, moment, refusal, reply, status
from .test_checkout import KALUGA, office

MOSCOW = 44
KALUGA_REGION = 40
FAR = 23  # Новосибирская область
TARIFFS = '/v2/calculator/tarifflist'
PRICES = '/v2/calculator/tariffAndService'
POINTS = '/v2/deliverypoints'
CITIES = '/v2/location/cities'
OFFICE = {'mode': Shipment.MODE_OFFICE, 'point_code': 'KLG1', 'point_address': 'Калуга, ул. Глаголева, 2А', 'city_code': KALUGA, 'city': 'Калуга'}
DOOR = {'mode': Shipment.MODE_DOOR, 'point_code': '', 'point_address': '', 'city_code': KALUGA, 'city': 'Калуга'}
NOT_INSURED = 'Доп услуга "Страхование" недоступна'
PLACE = {'weight': 5000, 'length': 50, 'width': 40, 'height': 30}


def tariff(code, price, days, mode=4, name='Посылка склад-склад'):
    return {'tariff_code': code, 'tariff_name': name, 'tariff_description': '', 'delivery_mode': mode, 'delivery_sum': price,
            'period_min': days - 1, 'period_max': days}


def accepted(uuid=FIRST, kind='CREATE'):
    """ CDEK's reply to a request that it will look into later """
    request = {'request_uuid': str(uuid4()), 'type': kind, 'date_time': moment(19), 'state': 'ACCEPTED'}
    return {'entity': {'uuid': str(uuid)}, 'requests': [request], 'related_entities': []}


def asked(entity, kind='CREATE', state='ACCEPTED', message=None, others=()):
    """ CDEK's order with what became of the latest request about it """
    request = {'request_uuid': str(uuid4()), 'type': kind, 'date_time': moment(20), 'state': state}
    if message:
        request['errors'] = [{'code': 'v2_error', 'additional_code': '0x1', 'message': message}]
    return {'entity': entity, 'requests': [request, *others], 'related_entities': []}


class ShippingTestCase(CdekTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Contractor.objects.filter(pk=cls.seller.pk).update(vat_rate=Contractor.VAT_RATE_22)
        CdekAccount.objects.filter(pk=cls.account.pk).update(shipment_point='MSK660')
        cls.seller.refresh_from_db()
        cls.account.refresh_from_db()
        cls.machine = add_product(1, article='A1', title='Janome', prom_weight=5, length=50, width=40, height=Decimal('29.5'))
        cls.thread = add_product(2, article='', title='Нитки')
        cls.staff = ShopUser.objects.create(phone='+79990000000', name='Менеджер', is_staff=True, is_superuser=True)

    def setUp(self):
        super().setUp()
        self.publish = self.enterContext(mock.patch('sewingworld.notifications.publish'))

    def order(self, *items, **fields):
        """ An order without a CDEK number, of one machine unless other (product, quantity, price) items are given """
        order = super().order(**{
            'delivery_tracking_number': '', 'status': Order.STATUS_ACCEPTED, 'name': 'Покупатель', 'phone': '+79161234567',
            'payment': Order.PAYMENT_CARD, 'paid': True, **fields,
        })
        for product, quantity, price in items or ((self.machine, 1, 10000),):
            order.items.create(product=product, product_price=price, quantity=quantity)
        order.refresh_from_db()
        return order

    def box(self, order, *items, **measures):
        """ A box of the order with the items in it """
        box = Box.objects.create(order=order, **{'weight': 5, 'length': 50, 'width': 40, 'height': Decimal('29.5'), **measures})
        order.items.filter(pk__in=[item.pk for item in items]).update(box=box)
        return box

    def draft(self, order, **fields):
        """ A draft that may be registered; its order has its box """
        if not order.boxes.exists():
            self.box(order, *order.items.all())
        return self.shipment(order, **{
            'origin': Shipment.ORIGIN_MANAGER, 'state': Shipment.STATE_DRAFT, 'uuid': None, 'cdek_number': '', **OFFICE,
            'tariff_code': 136, 'tariff_name': 'Посылка склад-склад',
            'quoted_cost': 451, 'price_prepaid': 460, 'price_cod': 460, 'period_min': 2, 'period_max': 3, **fields,
        })

    def free_delivery(self, active=True):
        action = SalesAction.objects.create(name='Бесплатная доставка', slug=pricing.FREE_DELIVERY, active=active, order=1)
        self.machine.sales_actions.add(action)

    def expect_number(self, order, entity=None):
        """ The lookup of the CDEK order that the order's number has already """
        response, code = (reply(entity), 200) if entity is not None else (refusal('v2_entity_not_found_im_number', 'Not found'), 400)
        self.cdek.expect(SPEC, ORDERS, 'GET', response, query={'im_number': [str(order.pk)]}, status=code)

    def expect_point(self, *points, code='KLG1'):
        self.cdek.expect(SPEC, POINTS, 'GET', list(points), query={'code': [code], 'country_code': ['RU']})

    def expect_sender(self):
        self.expect_point(office('MSK660', city_code=MOSCOW, city='Москва'), code='MSK660')

    def expect_city(self, payment_limit=-1):
        self.cdek.expect(SPEC, CITIES, 'GET', [
            {'code': KALUGA, 'city': 'Калуга', 'city_uuid': str(uuid4()), 'country': 'Россия', 'country_code': 'RU',
             'region': 'Калужская обл.', 'region_code': KALUGA_REGION, 'payment_limit': payment_limit},
        ], query={'code': [str(KALUGA)], 'country_codes': ['RU']})

    def expect_quotes(self, *tariffs, priced=(), insured='10000', place=PLACE, **route):
        """
        The list of tariffs, then their prices, [(code, price with VAT and insurance)], unless none is to be asked
        for. A tariff without one can't be insured.
        """
        body = {'type': 1, 'shipment_point': 'MSK660', 'from_location': {'code': MOSCOW}, 'to_location': {'code': KALUGA},
                'packages': [place], 'delivery_point': 'KLG1', **route}
        body = {name: value for name, value in body.items() if value is not None}
        self.cdek.expect(SPEC, TARIFFS, 'POST', {'tariff_codes': list(tariffs)}, body=body)
        if priced is None:
            return
        prices = dict(priced)
        refused = {'errors': [{'code': 've_additional_service_unavailable', 'additional_code': '0x1', 'message': NOT_INSURED}]}
        self.cdek.expect(SPEC, PRICES, 'POST', {'tariff_codes': [{
            'tariff_code': str(listed['tariff_code']), 'status': str(listed['tariff_code'] in prices).lower(),
            'result': {**{field: listed[field] for field in ('delivery_sum', 'period_min', 'period_max')}, 'weight_calc': 5000,
                       'currency': 'RUB', 'total_sum': prices[listed['tariff_code']]} if listed['tariff_code'] in prices else refused,
        } for listed in tariffs]}, body={**body, 'services': [{'code': 'INSURANCE', 'parameter': insured}]})


class PricingTests(ShippingTestCase):
    def test_cdeks_price_is_rounded_up_to_ten_roubles(self):
        order = self.order()
        for cost, price in (('451.20', 460), ('450', 450), ('450.01', 460), ('0', 0)):
            with self.subTest(cost):
                self.assertEqual(pricing.buyer_prices(order, Decimal(cost), KALUGA_REGION), (price, price))

    def test_one_product_with_free_delivery_frees_the_order(self):
        self.free_delivery()
        order = self.order((self.machine, 1, 10000), (self.thread, 3, 145))
        self.assertEqual(pricing.buyer_prices(order, Decimal(700), KALUGA_REGION), (0, 0))  # however it is paid
        self.assertEqual(pricing.buyer_prices(order, Decimal(700), FAR), (0, 320))  # 3 % of 10435 is 313.05
        self.assertEqual(pricing.buyer_prices(self.order((self.thread, 1, 145)), Decimal(700), FAR), (700, 700))
        self.assertEqual(pricing.buyer_prices(self.order((self.machine, 0, 10000), (self.thread, 1, 145)), Decimal(700), FAR), (700, 700))

    def test_an_ended_action_frees_nothing(self):
        self.free_delivery(active=False)
        self.assertEqual(pricing.buyer_prices(self.order(), Decimal(700), FAR), (700, 700))

    def test_far_regions(self):
        # Калининград, Свердловская, Новосибирская, Приморский край; Пермский край, Башкортостан, Москва and Калуга aren't
        self.assertLessEqual({38, 24, 23, 18}, pricing.FAR_REGIONS)
        self.assertEqual(len(pricing.FAR_REGIONS), 1 + 6 + 10 + 11)

    def test_the_price_that_the_payment_takes(self):
        prices = SimpleNamespace(price_prepaid=0, price_cod=320)
        for fields, price in (({'payment': Order.PAYMENT_COD}, 320), ({'payment': Order.PAYMENT_COD, 'paid': True}, 0), ({'payment': Order.PAYMENT_CARD}, 0),
                              ({'payment': Order.PAYMENT_UNKNOWN, 'paid': False}, None), ({'payment': Order.PAYMENT_UNKNOWN, 'paid': True}, 0)):
            with self.subTest(fields):
                self.assertEqual(pricing.suggested_price(Order(**fields), prices), price)
        same = SimpleNamespace(price_prepaid=460, price_cod=460)
        self.assertEqual(pricing.suggested_price(Order(payment=Order.PAYMENT_UNKNOWN), same), 460)


class BoxTests(ShippingTestCase):
    """ The order's boxes as CDEK's places """

    def measures(self, order):
        return [(box.weight, box.length, box.width, box.height) for box in order.boxes.all()]

    def test_the_box_that_the_products_suggest(self):
        order = self.order()
        [place] = packages.packed(order)
        self.assertEqual((packages.measures(place), place['items']), (PLACE, [order.items.get()]))
        packages.pack(order)
        self.assertFalse(order.boxes.exists())  # not until it is asked for
        packages.pack(order, suggest=True)
        self.assertEqual(self.measures(order), [(5, 50, 40, Decimal('29.5'))])
        self.assertEqual(order.items.get().box, order.boxes.get())
        self.assertEqual(packages.measures(packages.packed(order)[0]), PLACE)
        packages.pack(order, suggest=True)
        self.assertEqual(order.boxes.count(), 1)

    def test_products_that_suggest_none(self):
        for items in (((self.machine, 2, 10000),), ((self.machine, 1, 10000), (self.thread, 1, 145)), ((self.thread, 1, 145),)):
            with self.subTest(items):
                order = self.order(*items)
                packages.pack(order, suggest=True)
                self.assertFalse(order.boxes.exists())
                with self.assertRaisesMessage(ShippingError, 'не указаны коробки'):
                    packages.packed(order)

    def test_a_single_box_holds_the_order(self):
        order = self.order((self.machine, 2, 10000), (self.machine, 1, 9000))
        box = self.box(order, weight=0, length=60)
        self.assertRaisesMessage(ShippingError, f'не указаны вес и размеры коробки {box.code}', packages.packed, order)
        packages.pack(order)
        self.assertEqual(self.measures(order), [(15, 60, 40, Decimal('29.5'))])  # weights add up, what was entered stays
        self.assertEqual(set(order.items.values_list('box', flat=True)), {box.pk})
        self.assertEqual(sum(item.quantity for item in packages.packed(order)[0]['items']), 3)

    def test_what_the_products_do_not_tell_is_left_to_staff(self):
        order = self.order((self.machine, 1, 10000), (self.thread, 1, 145))
        self.box(order, weight=0, length=0, width=0, height=0)
        packages.pack(order)
        self.assertEqual(self.measures(order), [(0, 0, 0, 0)])  # not the machine's weight alone

    def test_several_boxes(self):
        order = self.order((self.machine, 1, 10000), (self.thread, 1, 145))
        machine, thread = order.items.order_by('pk')
        first, second = self.box(order, machine, weight=0, length=0), self.box(order, weight=0)
        packages.pack(order)
        self.assertEqual([box[:2] for box in self.measures(order)], [(5, 50), (0, 50)])
        self.assertRaisesMessage(ShippingError, 'не выбрана коробка товара Нитки', packages.packed, order)
        other = self.box(self.order())  # of another order
        order.items.filter(pk=thread.pk).update(box=other)
        self.assertRaisesMessage(ShippingError, 'не выбрана коробка товара Нитки', packages.packed, order)
        order.items.filter(pk=thread.pk).update(box=second)
        self.assertRaisesMessage(ShippingError, second.code, packages.packed, order)
        Box.objects.filter(pk=second.pk).update(weight=0.35)
        self.assertEqual([(place['weight'], place['items']) for place in packages.packed(order)], [(5000, [machine]), (350, [thread])])
        self.assertEqual(first.order, order)

    def test_places_as_cdek_takes_them(self):
        order = self.order((self.machine, 1, 10000), (self.thread, 1, Decimal('33.33')), (self.thread, 2, Decimal('33.34')))
        machine, one, two = order.items.order_by('pk')
        order.items.filter(pk=two.pk).update(val_discount=Decimal('0.01'))
        self.box(order, machine, one)
        self.box(order, two, weight=1)
        self.box(order, weight=0.7)  # a part of the machine
        found = packages.cdek_packages(order, lambda price: {'value': float(price)})
        self.assertEqual([(place['number'], place['weight'], place['height']) for place in found], [('1', 5000, 30), ('2', 1000, 30), ('3', 700, 30)])
        self.assertEqual(found[0]['items'], [
            {'name': 'Janome', 'ware_key': 'A1', 'payment': {'value': 10000.0}, 'weight': 3333, 'amount': 1, 'cost': 10000.0},
            {'name': 'Нитки', 'ware_key': 'p2', 'payment': {'value': 33.33}, 'weight': 1666, 'amount': 1, 'cost': 33.33},
        ])
        self.assertEqual([(item['amount'], item['cost'], item['weight']) for item in found[1]['items']], [(2, 33.33, 500)])
        # CDEK wants something in every place
        self.assertEqual(found[2]['items'], [{'name': f'Часть товара заказа {order.pk}', 'ware_key': str(order.pk), 'payment': {'value': 0},
                                              'weight': 700, 'amount': 1, 'cost': 0}])

    def test_items_weigh_no_more_than_their_place(self):
        def item(weight, quantity=1):
            return SimpleNamespace(product=SimpleNamespace(prom_weight=weight), quantity=quantity)

        for weight, items, expected in (
            (1000, [item(0.9)], [900]),
            (1000, [item(0.9), item(0)], [900, 100]),
            (1000, [item(0.2, 2), item(0, 4)], [200, 150]),
            (1000, [item(0, 3)], [333]),
            (900, [item(0.6), item(0.4, 3)], [300, 200]),  # the box was weighed lighter than the products
            (1000, [item(1), item(0)], [666, 333]),
            (1000, [item(2), item(0)], [800, 200]),
        ):
            with self.subTest(expected):
                self.assertEqual(packages.unit_weights({'weight': weight, 'items': items}), expected)
                self.assertLessEqual(sum(item.quantity * unit for item, unit in zip(items, expected)), weight)

    def test_a_price_that_does_not_divide_evenly_stays_exact(self):
        order = self.order((self.thread, 3, 0))
        order.items.update(total=100)
        self.box(order)
        [place] = packages.cdek_packages(order, lambda price: {'value': float(price)})
        self.assertEqual([(position['amount'], position['cost']) for position in place['items']], [(2, 33.33), (1, 33.34)])


class QuoteTests(ShippingTestCase):
    def quotes(self, order, destination=OFFICE):
        return quotes.quotes(self.account, order, destination, KALUGA_REGION)

    def test_every_tariff_of_the_mode_the_cheapest_first(self):
        self.expect_token()
        self.expect_sender()
        self.expect_quotes(tariff(62, 900, 2), tariff(136, 300, 4), tariff(234, 250, 6), tariff(483, 300, 3), tariff(137, 100, 1, mode=3),
                           tariff(368, 90, 1, mode=7), priced=[(62, 1200), (136, 500), (234, 451.2), (483, 500), (137, 200), (368, 190)])
        found = self.quotes(self.order())
        self.assertEqual([(quote.tariff_code, quote.price_prepaid) for quote in found], [(234, 460), (483, 500), (136, 500), (62, 1200)])
        self.assertEqual((found[0].quoted_cost, found[0].price_cod, found[0].period_min, found[0].period_max), (Decimal('451.2'), 460, 5, 6))

    def test_a_tariff_that_cannot_be_insured(self):
        self.expect_token()
        self.expect_sender()
        self.expect_quotes(tariff(751, 100, 9), tariff(136, 250, 3), priced=[(136, 451)])
        self.assertEqual([quote.tariff_code for quote in self.quotes(self.order())], [136])
        self.expect_quotes(tariff(751, 100, 9), tariff(752, 100, 9))
        with self.assertRaisesMessage(CdekError, NOT_INSURED) as raised:
            self.quotes(self.order())
        self.assertEqual(str(raised.exception), NOT_INSURED)  # once

    def test_to_the_door(self):
        self.expect_token()
        self.expect_sender()
        self.expect_quotes(tariff(136, 250, 3), tariff(137, 400, 3, mode=3), priced=[(137, 600)], delivery_point=None)
        self.assertEqual([quote.tariff_code for quote in self.quotes(self.order(), DOOR)], [137])

    def test_boxes_yet_to_be_told_are_not_asked_about(self):
        with self.assertRaises(ShippingError):
            self.quotes(self.order((self.thread, 1, 145)))

    def test_no_tariff(self):
        self.expect_token()
        self.expect_sender()
        self.expect_quotes(tariff(137, 400, 3, mode=3), priced=None)
        with self.assertRaises(ShippingError):
            self.quotes(self.order())

    def test_the_point_of_the_warehouse_comes_before_the_accounts(self):
        warehouse = Supplier.objects.create(code='Ур', code1c='own', name='Уржумская', order=1)
        order = self.order(wirehouse=warehouse)
        self.assertEqual(quotes.shipment_point(self.account, order), 'MSK660')
        order.wirehouse.cdek_point = 'MSK2'
        self.assertEqual(quotes.shipment_point(self.account, order), 'MSK2')
        self.account.shipment_point = order.wirehouse.cdek_point = ''
        with self.assertRaises(ShippingError):
            quotes.shipment_point(self.account, order)

    def test_a_point_that_takes_no_parcels_in(self):
        self.expect_token()
        closed = {**office('MSK660', city_code=MOSCOW), 'is_reception': False}
        self.expect_point(closed, code='MSK660')
        with self.assertRaises(ShippingError):
            self.quotes(self.order())


class PayloadTests(ShippingTestCase):
    def body(self, order, **fields):
        [item] = order.items.all()
        return {
            'type': 1, 'number': str(order.pk), 'tariff_code': 136, 'shipment_point': 'MSK660', 'delivery_point': 'KLG1',
            'recipient': {'name': 'Покупатель', 'phones': [{'number': '+79161234567'}]},
            'packages': [{'number': '1', **PLACE, 'items': [
                {'name': 'Janome', 'ware_key': 'A1', 'payment': {'value': 0.0}, 'weight': 5000, 'amount': item.quantity, 'cost': 10000.0}]}],
            **fields,
        }

    def test_a_paid_order(self):
        order = self.order(delivery_price=460)
        self.assertEqual(registration.payload(order, self.draft(order)), self.body(order))

    def test_an_order_paid_on_delivery(self):
        order = self.order(payment=Order.PAYMENT_COD, paid=False, delivery_price=460, phone_aux='+79160000001')
        body = self.body(order, delivery_recipient_cost={'value': 460.0, 'vat_rate': 22, 'vat_sum': 82.95},
                         recipient={'name': 'Покупатель', 'phones': [{'number': '+79161234567'}, {'number': '+79160000001'}]})
        body['packages'][0]['items'][0]['payment'] = {'value': 10000.0, 'vat_rate': 22, 'vat_sum': 1803.28}
        self.assertEqual(registration.payload(order, self.draft(order)), body)

    def test_the_recipient_that_staff_gave(self):
        buyer, aux, given = '+79161234567', '+79160000001', '+79160000002'
        for fields, name, phones in (
            ({'recipient_name': ' Анна Иванова ', 'recipient_phone': given}, 'Анна Иванова', [given]),  # not the buyer's phones
            ({'recipient_name': 'Анна Иванова'}, 'Анна Иванова', [buyer, aux]),
            ({'recipient_phone': given}, 'Покупатель', [given]),
            ({}, 'Покупатель', [buyer, aux]),
        ):
            with self.subTest(fields):
                order = self.order(phone_aux=aux, **fields)
                self.assertEqual(registration.payload(order, self.draft(order))['recipient'],
                                 {'name': name, 'phones': [{'number': phone} for phone in phones]})

    def test_vat_of_the_seller(self):
        self.assertEqual(registration.collected(Decimal(100), None), {'value': 100.0})
        self.assertEqual(registration.collected(Decimal(100), 0), {'value': 100.0, 'vat_rate': 0, 'vat_sum': 0.0})
        self.assertEqual(registration.collected(Decimal(105), 5), {'value': 105.0, 'vat_rate': 5, 'vat_sum': 5.0})

    def test_to_the_door(self):
        order = self.order(address=' ул. Ленина, 5 ')
        fields = registration.payload(order, self.draft(order, **DOOR))
        self.assertEqual(fields['to_location'], {'code': KALUGA, 'address': 'ул. Ленина, 5'})
        self.assertNotIn('delivery_point', fields)

    def test_problems(self):
        for fields, changes, problems in (
            ({}, {}, []),
            ({'paid': False}, {}, ['заказ не оплачен']),
            ({'status': Order.STATUS_CANCELED}, {}, ['заказ завершён или отменён']),
            ({'paid': False, 'payment': Order.PAYMENT_UNKNOWN}, {}, ['заказ не оплачен']),
            ({'paid': False, 'payment': Order.PAYMENT_COD}, {}, []),
            ({'name': ' ', 'phone': ''}, {}, ['не указано имя получателя', 'не указан телефон получателя']),
            ({'name': '', 'phone': '', 'recipient_name': 'Анна', 'recipient_phone': '+79160000002'}, {}, []),
            ({'recipient_phone': '+35799123456'}, {}, ['не указан телефон получателя']),
            ({}, DOOR, ['не указан адрес']),
            ({}, {'tariff_code': None}, ['не выбран тариф']),
            ({'delivery_price': 320}, {'price_prepaid': 0, 'price_cod': 320}, ['стоимость доставки рассчитана для другой оплаты, должна быть 0 руб.']),
            ({'delivery_price': 0, 'payment': Order.PAYMENT_COD, 'paid': False}, {'price_prepaid': 0, 'price_cod': 320},
             ['стоимость доставки рассчитана для другой оплаты, должна быть 320 руб.']),
            ({'delivery_price': 100}, {'price_prepaid': 0, 'price_cod': 320}, []),  # the manager's own
        ):
            with self.subTest(fields=fields, changes=changes):
                order = self.order(**fields)
                self.assertEqual(registration.problems(order, self.draft(order, **changes)), problems)
        self.assertEqual(registration.problems(self.order(), None), ['не выбран пункт выдачи или адрес'])
        order = self.order()
        shipment = self.draft(order)
        self.box(order, weight=0)
        order.items.update(box=None)
        self.assertEqual(registration.problems(order, shipment), ['не выбрана коробка товара Janome'])

    def test_problems_of_the_seller(self):
        order = self.order(payment=Order.PAYMENT_COD, paid=False)
        shipment = self.draft(order)
        order.seller.vat_rate = Contractor.VAT_RATE_20
        self.assertEqual(registration.problems(order, shipment), ['у продавца не указана ставка НДС, которую принимает СДЭК'])
        order.seller = self.other_account().seller
        self.assertEqual(registration.problems(order, shipment), ['изменился продавец, рассчитайте доставку заново'])
        order.seller = None
        self.assertEqual(registration.problems(order, shipment), ['у продавца нет аккаунта СДЭК'])


class RegistrationTests(ShippingTestCase):
    def setUp(self):
        super().setUp()
        self.follow = self.enterContext(mock.patch.object(tasks.follow_shipment, 'apply_async'))
        self.alerts = self.enterContext(mock.patch.object(tasks.update_shipping_alert, 'delay'))

    def register(self, shipment):
        with self.captureOnCommitCallbacks(execute=True):
            result = tasks.register_shipment.run(shipment.pk)
        shipment.refresh_from_db()
        return result

    def pending(self, order, **fields):
        return self.draft(order, **{'state': Shipment.STATE_PENDING, **fields})

    def test_creates_the_cdek_order(self):
        order = self.order()
        shipment = self.pending(order)
        self.expect_token()
        self.expect_number(order)
        self.cdek.expect(SPEC, ORDERS, 'POST', accepted(), body=registration.payload(order, shipment), status=202)
        with self.assertLogs('cdek', 'WARNING'):  # of the number that CDEK doesn't know
            self.assertEqual(self.register(shipment), 'created')
        self.assertEqual((shipment.state, shipment.uuid, registration.unanswered(shipment)), (Shipment.STATE_PENDING, FIRST, False))
        with mock.patch.object(registration.timezone, 'now', return_value=timezone.now() + 2 * registration.ANSWER_DUE):
            self.assertTrue(registration.unanswered(shipment))  # though no status of it could be read
        self.follow.assert_called_once_with((shipment.pk,), countdown=tasks.FOLLOWED_AFTER[0])
        self.assertIsNone(self.register(shipment))  # a repeated run asks for nothing
        self.cdek.assert_consumed()

    def test_takes_the_cdek_order_that_the_number_has_already(self):
        for statuses, taken in (([status('ACCEPTED', 19)], True), ([status('CREATED', 19)], True), ([status('REMOVED', 20), status('CREATED', 19)], False),
                                ([status('INVALID', 20)], False)):
            with self.subTest(statuses[0]['code']):
                order = self.order()
                shipment = self.pending(order)
                self.expect_token()
                self.expect_number(order, cdek_order(SECOND, NUMBER, *statuses))
                if not taken:
                    self.cdek.expect(SPEC, ORDERS, 'POST', accepted(), body=registration.payload(order, shipment), status=202)
                self.assertEqual(self.register(shipment), 'created')
                self.assertEqual(shipment.uuid, SECOND if taken else FIRST)
                shipment.delete()
                cache.clear()

    def test_a_cdek_order_of_another_order_fails_the_shipment(self):
        other = self.shipment(self.order(), uuid=SECOND)
        order = self.order()
        shipment = self.pending(order)
        self.expect_token()
        self.expect_number(order, cdek_order(SECOND, NUMBER, status('CREATED', 19)))
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(self.register(shipment), 'failed')
        self.assertIn(str(other.order_id), shipment.errors)

    def test_cdeks_refusal_fails_the_shipment(self):
        order = self.order()
        shipment = self.pending(order)
        self.expect_token()
        self.expect_number(order)
        refused = {'requests': [{'type': 'CREATE', 'date_time': moment(19), 'state': 'INVALID',
                                 'errors': [{'code': 'v2_bad', 'additional_code': '0x1', 'message': 'Вес не указан'}]}], 'related_entities': []}
        self.cdek.expect(SPEC, ORDERS, 'POST', refused, body=registration.payload(order, shipment), status=400)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(self.register(shipment), 'failed')
        self.assertEqual((shipment.state, shipment.errors, shipment.uuid), (Shipment.STATE_FAILED, 'Вес не указан', None))
        self.alerts.assert_called_once_with(order.pk)
        self.assertFalse(HealthCheck.objects.filter(failures__gt=0).exists())  # the order's problem, not the exchange's

    def test_refused_keys_and_failures_of_the_moment_leave_it_pending(self):
        order = self.order()
        shipment = self.pending(order)
        for code, error in ((403, CdekError), (502, HTTPError)):
            with self.subTest(code):
                cache.clear()
                self.expect_token()
                body = b'{"requests": []}'
                self.cdek.expect(SPEC, ORDERS, 'GET', body, query={'im_number': [str(order.pk)]}, status=code)
                with self.assertRaises(error), self.assertLogs('cdek', 'WARNING') if code == 403 else nullcontext():
                    self.register(shipment)
                shipment.refresh_from_db()
                self.assertEqual((shipment.state, shipment.uuid), (Shipment.STATE_PENDING, None))
        self.assertEqual(HealthCheck.objects.get(operation='integrations.cdek.tasks.register_shipment').failures, 2)

    def test_what_the_order_lacks_fails_the_shipment_before_cdek_is_asked(self):
        order = self.order(paid=False)
        shipment = self.pending(order)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(self.register(shipment), 'failed')
        self.assertEqual(shipment.errors, 'заказ не оплачен')

    def test_the_poll_queues_a_lost_registration_again(self):
        lost, fresh = self.pending(self.order()), self.pending(self.order())
        Shipment.objects.filter(pk=lost.pk).update(updated=timezone.now() - 2 * registration.ANSWER_DUE)
        with mock.patch.object(tasks.register_shipment, 'delay') as delay:
            tasks.sync_open_shipments.run()
        delay.assert_called_once_with(lost.pk)
        self.assertNotEqual(lost.pk, fresh.pk)
        self.alerts.assert_called_once_with(lost.order_id)


class AnswerTests(ShippingTestCase):
    """ What CDEK makes of our requests to create and to delete its order """

    def setUp(self):
        super().setUp()
        self.alerts = self.enterContext(mock.patch.object(tasks.update_shipping_alert, 'delay'))

    def follow(self, shipment, answer=None, retries=0, gone=False):
        """ The next state of the shipment, by the task that asks for it; None while it asks again """
        self.expect_token()
        if gone:
            self.cdek.expect(SPEC, ORDER, 'GET', refusal('v2_entity_not_found', 'Not found'), path_params={'uuid': FIRST}, status=404)
        else:
            self.cdek.expect(SPEC, ORDER, 'GET', answer, path_params={'uuid': FIRST})
        cache.clear()  # the token
        tasks.follow_shipment.push_request(retries=retries, called_directly=False)
        try:
            with self.captureOnCommitCallbacks(execute=True), mock.patch.object(tasks.follow_shipment, 'retry', side_effect=Retry()) as retry:
                try:
                    return tasks.follow_shipment.run(shipment.pk)
                except Retry:
                    self.countdown = retry.call_args.kwargs['countdown']
                    return None
        finally:
            tasks.follow_shipment.pop_request()
            shipment.refresh_from_db()

    def pending(self, order, **fields):
        return self.draft(order, **{'state': Shipment.STATE_PENDING, 'uuid': FIRST, **fields})

    def test_asks_again_until_cdek_has_checked_the_order(self):
        order = self.order(alert=f'{registration.ALERT}: СДЭК не ответил\nПозвонить')
        shipment = self.pending(order)
        waiting = asked(cdek_order(FIRST, None, status('ACCEPTED', 19)))
        waiting['entity'].pop('cdek_number')
        self.assertIsNone(self.follow(shipment, waiting))
        self.assertEqual((self.countdown, shipment.state), (tasks.FOLLOWED_AFTER[1], Shipment.STATE_PENDING))
        self.assertEqual(self.follow(shipment, waiting, retries=tasks.follow_shipment.max_retries), Shipment.STATE_PENDING)  # left to the poll

        self.assertEqual(self.follow(shipment, asked(cdek_order(FIRST, NUMBER, status('CREATED', 19), status('ACCEPTED', 19, 9)), state='SUCCESSFUL')),
                         Shipment.STATE_REGISTERED)
        order.refresh_from_db()
        self.assertEqual((shipment.cdek_number, order.delivery_tracking_number, order.alert, order.status),
                         (NUMBER, NUMBER, 'Позвонить', Order.STATUS_ACCEPTED))

    def test_the_number_waits_while_a_staff_page_holds_the_order(self):
        order = self.order(owner=self.staff, lock_token=uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        shipment = self.pending(order)
        created = asked(cdek_order(FIRST, NUMBER, status('CREATED', 19)), state='SUCCESSFUL')
        self.assertIsNone(self.follow(shipment, created))
        order.refresh_from_db()
        # the page shows it at once
        self.assertEqual((shipment.state, shipment.cdek_number, order.delivery_tracking_number), (Shipment.STATE_REGISTERED, NUMBER, ''))
        Order.objects.filter(pk=order.pk).update(owner=None, lock_token=None, locked_until=None)
        self.assertEqual(self.follow(shipment, created), Shipment.STATE_REGISTERED)
        order.refresh_from_db()
        self.assertEqual(order.delivery_tracking_number, NUMBER)

    def test_a_refused_order_fails_with_cdeks_reasons(self):
        for answer in (asked(cdek_order(FIRST, NUMBER, status('ACCEPTED', 19)), state='INVALID', message='Нет такого пункта'),
                       asked(cdek_order(FIRST, NUMBER, status('INVALID', 19), status('ACCEPTED', 19, 9)), state='INVALID', message='Нет такого пункта')):
            order = self.order()
            shipment = self.pending(order)
            self.assertEqual(self.follow(shipment, answer), Shipment.STATE_FAILED)
            self.assertEqual(shipment.errors, 'Нет такого пункта')
            self.alerts.assert_called_with(order.pk)
            shipment.delete()

    def test_an_order_that_cdek_does_not_know(self):
        shipment = self.pending(self.order())
        self.assertIsNone(self.follow(shipment, gone=True))  # it may not know it yet
        self.assertEqual(shipment.state, Shipment.STATE_PENDING)
        Shipment.objects.filter(pk=shipment.pk).update(updated=timezone.now() - 2 * tasks.NEW_ORDER)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(self.follow(shipment, gone=True), Shipment.STATE_FAILED)
        self.alerts.assert_called_once_with(shipment.order_id)

    def test_a_cancelled_order(self):
        for answer in (asked(cdek_order(FIRST, NUMBER, status('REMOVED', 20), status('CREATED', 19)), 'DELETE', 'SUCCESSFUL'), None):
            with self.subTest(removed=answer is not None):
                order = self.order()
                shipment = self.pending(order, state=Shipment.STATE_CANCELLING, status='CREATED', cdek_number=NUMBER)
                waiting = asked(cdek_order(FIRST, NUMBER, status('CREATED', 19)), 'DELETE', 'WAITING')
                self.assertIsNone(self.follow(shipment, waiting))
                with self.assertLogs('cdek', 'WARNING'):
                    self.assertEqual(self.follow(shipment, answer, gone=answer is None), Shipment.STATE_CANCELLED)
                    tasks.logger.warning('at least one')
                order.refresh_from_db()
                self.assertEqual((order.delivery_tracking_number, order.alert), ('', ''))
                shipment.delete()

    def test_the_number_of_a_cancelled_order_waits_while_a_staff_page_holds_the_order(self):
        removed = asked(cdek_order(FIRST, NUMBER, status('REMOVED', 20), status('CREATED', 19)), 'DELETE', 'SUCCESSFUL')
        for answer in (removed, None):
            with self.subTest(removed=answer is not None), self.assertLogs('cdek'):
                order = self.order(delivery_tracking_number=NUMBER, owner=self.staff, lock_token=uuid4(),
                                   locked_until=timezone.now() + timedelta(minutes=5))
                shipment = self.pending(order, state=Shipment.STATE_CANCELLING, status='CREATED', cdek_number=NUMBER)
                self.assertIsNone(self.follow(shipment, answer, gone=answer is None))
                order.refresh_from_db()
                self.assertEqual((shipment.state, order.delivery_tracking_number), (Shipment.STATE_CANCELLING, NUMBER))
                Order.objects.filter(pk=order.pk).update(owner=None, lock_token=None, locked_until=None)
                self.assertEqual(self.follow(shipment, answer, gone=answer is None), Shipment.STATE_CANCELLED)
                order.refresh_from_db()
                self.assertEqual((order.delivery_tracking_number, order.alert), ('', f'СДЭК: заказ {NUMBER} удалён'))
                shipment.delete()

    def test_a_cancellation_waits_for_an_order_without_statuses(self):
        shipment = self.pending(self.order(), state=Shipment.STATE_CANCELLING)
        waiting = asked(cdek_order(FIRST, NUMBER), 'DELETE', 'WAITING')
        self.assertIsNone(self.follow(shipment, waiting))
        self.assertEqual((shipment.state, shipment.errors), (Shipment.STATE_CANCELLING, ''))

    def test_the_latest_request_tells(self):
        refused = {'type': 'CREATE', 'state': 'INVALID', 'errors': [{'code': 'v2_bad', 'message': 'Нет такого пункта'}]}
        done = {'type': 'CREATE', 'state': 'SUCCESSFUL', 'date_time': moment(19)}
        for requests, reasons in (([refused, done], None), ([done, {**refused, 'date_time': moment(20)}], 'Нет такого пункта'), ([refused], 'Нет такого пункта')):
            with self.subTest(requests):
                self.assertEqual(tracking.refusal({'requests': requests}, 'CREATE'), reasons)

    def test_an_order_that_cdek_does_not_delete_is_registered_again(self):
        order = self.order()
        shipment = self.pending(order, state=Shipment.STATE_CANCELLING, status='CREATED', cdek_number=NUMBER)
        answer = asked(cdek_order(FIRST, NUMBER, status('CREATED', 19)), 'DELETE', 'INVALID', 'Заказ уже принят')
        self.assertEqual(self.follow(shipment, answer), Shipment.STATE_REGISTERED)
        order.refresh_from_db()
        self.assertEqual((shipment.errors, order.delivery_tracking_number), ('СДЭК не отменил заказ: Заказ уже принят', NUMBER))


class CollectedTests(ShippingTestCase):
    """ The registration of a collected order without a manager """

    def setUp(self):
        super().setUp()
        self.register = self.enterContext(mock.patch.object(tasks.register_shipment, 'delay'))

    def save(self, order, **fields):
        """ Saves the fields, with the tasks that it queues; returns the order's alert """
        with (mock.patch.object(tasks.register_collected, 'delay', side_effect=tasks.register_collected.run),
              mock.patch.object(tasks.update_shipping_alert, 'delay', side_effect=tasks.update_shipping_alert.run),
              self.captureOnCommitCallbacks(execute=True)):
            order = Order.objects.get(pk=order.pk)
            for field, value in fields.items():
                setattr(order, field, value)
            order.save(update_fields=fields)
        order.refresh_from_db()
        return order.alert

    def test_a_collected_paid_order(self):
        order = self.order()
        shipment = self.draft(order)
        self.assertEqual(self.save(order, status=Order.STATUS_COLLECTED), '')
        shipment.refresh_from_db()
        self.assertEqual(shipment.state, Shipment.STATE_PENDING)
        self.register.assert_called_once_with(shipment.pk)

    def test_an_unpaid_order_waits_for_its_payment(self):
        order = self.order(paid=False)
        shipment = self.draft(order)
        self.assertEqual(self.save(order, status=Order.STATUS_COLLECTED), '')
        self.register.assert_not_called()
        self.save(order, paid=True)
        self.register.assert_called_once_with(shipment.pk)

    def test_an_order_paid_on_delivery(self):
        order = self.order(paid=False, payment=Order.PAYMENT_COD)
        shipment = self.draft(order)
        self.save(order, status=Order.STATUS_COLLECTED)
        self.register.assert_called_once_with(shipment.pk)

    def test_only_a_collected_order(self):
        order = self.order(paid=False)
        self.draft(order)
        self.save(order, paid=True)
        self.save(order, status=Order.STATUS_COLLECTING)
        self.register.assert_not_called()

    def test_what_is_missing_alerts_the_managers(self):
        order = self.order(alert='Позвонить')
        self.assertEqual(self.save(order, status=Order.STATUS_COLLECTED), f'{registration.ALERT}: не выбран пункт выдачи или адрес\nПозвонить')
        self.draft(order, tariff_code=None)  # the buyer's choice
        order.boxes.update(weight=0)
        self.assertEqual(self.save(order, paid=False),
                         f'{registration.ALERT}: не выбран тариф; не указаны вес и размеры коробки {order.boxes.get().code}; заказ не оплачен\nПозвонить')
        self.register.assert_not_called()

    def test_what_is_mended_on_the_page_registers_the_order(self):
        other = Contractor.objects.create(code='other', name='ООО Без договора', is_seller=True)
        self.enterContext(mock.patch.object(tasks.attach_shipment, 'delay'))
        for broken, changes, mended in (
            ({'name': ''}, {}, {'name': 'Покупатель'}),
            ({'phone': ''}, {}, {'phone': '+79161234567'}),
            ({'name': ''}, {}, {'recipient_name': 'Анна'}),
            ({'recipient_phone': '+35799123456'}, {}, {'recipient_phone': '+79160000002'}),
            ({'address': ''}, DOOR, {'address': 'ул. Ленина, 5'}),
            ({'delivery_price': 320}, {'price_prepaid': 0, 'price_cod': 320}, {'delivery_price': 0}),
            ({'delivery': Order.DELIVERY_COURIER}, {}, {'delivery': Order.DELIVERY_CDEK}),
            ({'seller': other}, {}, {'seller': self.seller}),
            ({'delivery_tracking_number': NUMBER}, {}, {'delivery_tracking_number': ''}),
        ):
            with self.subTest(broken):
                order = self.order(**broken)
                shipment = self.draft(order, **changes)
                self.save(order, status=Order.STATUS_COLLECTED)
                self.register.assert_not_called()
                self.assertEqual(self.save(order, **mended), '')
                self.register.assert_called_once_with(shipment.pk)
                self.register.reset_mock()

    def test_the_alert_goes_with_its_reason(self):
        self.enterContext(mock.patch.object(tasks.attach_shipment, 'delay'))
        for mended in ({'delivery': Order.DELIVERY_COURIER}, {'delivery_tracking_number': NUMBER}, {'name': 'Покупатель'}):
            with self.subTest(mended):
                order = self.order(name='', paid=False)
                self.draft(order)
                self.assertIn(registration.ALERT, self.save(order, status=Order.STATUS_COLLECTED))
                self.assertEqual(self.save(order, **mended), '')  # the payment is waited for without one
        order = self.order(name='')
        self.draft(order)
        self.save(order, status=Order.STATUS_COLLECTED)
        self.assertEqual(self.save(order, status=Order.STATUS_COLLECTING), '')
        self.register.assert_not_called()

    def test_the_alert_of_a_refused_shipment_stays_while_it_ships_by_cdek(self):
        self.enterContext(mock.patch.object(tasks.attach_shipment, 'delay'))
        alert = f'{registration.ALERT}: Нет такого пункта'
        order = self.order(alert=alert)
        self.draft(order, state=Shipment.STATE_FAILED, errors='Нет такого пункта')
        self.assertEqual(self.save(order, name='Другой покупатель'), alert)
        self.assertEqual(self.save(order, delivery=Order.DELIVERY_COURIER), '')
        self.register.assert_not_called()

    def test_orders_left_to_staff(self):
        with mock.patch.object(tasks.attach_shipment, 'delay'):
            numbered = self.order(delivery_tracking_number=NUMBER)
            self.draft(numbered)
            failed = self.order()
            self.draft(failed, state=Shipment.STATE_FAILED)
            unregistered = self.order(seller=Contractor.objects.create(code='other', name='ООО Без договора', is_seller=True))
            for order in (numbered, failed, unregistered, self.order(delivery=Order.DELIVERY_COURIER)):
                with self.subTest(order.pk):
                    self.assertEqual(self.save(order, status=Order.STATUS_COLLECTED), '')
        self.register.assert_not_called()

    def test_the_alert_of_a_failed_shipment_goes_once_it_is_mended(self):
        order = self.order(status=Order.STATUS_COLLECTED)
        shipment = self.draft(order, state=Shipment.STATE_FAILED, errors='Нет такого\nпункта')
        self.assertEqual(registration.shipping_alert(order), f'{registration.ALERT}: Нет такого пункта')
        order.alert = registration.shipping_alert(order)
        Shipment.objects.filter(pk=shipment.pk).update(state=Shipment.STATE_PENDING)
        self.assertEqual(registration.shipping_alert(order), '')

        # a long reason leaves what staff wrote
        Shipment.objects.filter(pk=shipment.pk).update(state=Shipment.STATE_FAILED, errors='Нет такого пункта. ' * 20)
        order.alert = 'Позвонить'
        first, second = registration.shipping_alert(order).splitlines()
        self.assertEqual((len(first), first[-1], second), (registration.ALERT_LENGTH, '…', 'Позвонить'))

    def test_a_registration_that_cdek_leaves_without_an_answer(self):
        order = self.order(status=Order.STATUS_COLLECTED, alert='Позвонить')
        shipment = self.draft(order, state=Shipment.STATE_PENDING, uuid=FIRST, status='ACCEPTED')
        line = f'{registration.ALERT}: {registration.UNANSWERED}'
        # every poll saves the shipment, so only the status tells since when it waits
        for waits, alert in ((registration.ANSWER_DUE / 2, 'Позвонить'), (2 * registration.ANSWER_DUE, f'{line}\nПозвонить')):
            with self.subTest(waits):
                since = timezone.now() - waits
                Shipment.objects.filter(pk=shipment.pk).update(status_at=since)
                waiting = asked(cdek_order(FIRST, NUMBER, {**status('ACCEPTED', 19), 'date_time': since.strftime('%Y-%m-%dT%H:%M:%S%z')}))
                for run in range(2):
                    cache.clear()
                    self.expect_token()
                    self.cdek.expect(SPEC, ORDER, 'GET', waiting, path_params={'uuid': FIRST})
                    with mock.patch.object(tasks.update_shipping_alert, 'delay', side_effect=tasks.update_shipping_alert.run) as delay:
                        tasks.sync_open_shipments.run()
                    self.assertEqual(delay.call_count, 1 if '\n' in alert and not run else 0)  # not again on each poll
                order.refresh_from_db()
                shipment.refresh_from_db()
                self.assertEqual((order.alert, shipment.state), (alert, Shipment.STATE_PENDING))
        self.register.assert_not_called()  # CDEK has it

    def test_no_alert_of_an_order_that_we_do_not_register(self):
        """ Staff changed it before the alert was written, or a marketplace ships it """
        market = Integration.objects.create(name='Маркет', uses_api=True, settings={}, source_site=self.order().site, target_site=self.order().site)
        other = Contractor.objects.create(code='other', name='ООО Без договора', is_seller=True)
        for state, order_status in ((None, Order.STATUS_COLLECTED), (Shipment.STATE_FAILED, Order.STATUS_ACCEPTED)):
            for fields in ({}, {'delivery': Order.DELIVERY_COURIER}, {'delivery_tracking_number': NUMBER}, {'seller': other}, {'integration': market}):
                with self.subTest(state=state, fields=fields):
                    order = self.order(status=order_status, **fields)
                    if state:
                        self.draft(order, state=state, errors='Нет такого пункта')
                    self.assertEqual(bool(registration.shipping_alert(order)), not fields)
                    order.alert = f'{registration.ALERT}: что-то\nПозвонить'
                    self.assertEqual(registration.shipping_alert(order) == 'Позвонить', bool(fields))

    def test_a_registration_whose_order_cannot_be_read(self):
        """ CDEK refuses the keys after it has taken the order, or tells no status of it """
        shipment = self.draft(self.order(), state=Shipment.STATE_PENDING, uuid=FIRST, status_at=timezone.now() - 2 * registration.ANSWER_DUE)
        for answer, code in ((b'{"requests": []}', 403), (asked(cdek_order(FIRST, NUMBER)), 200)):
            with self.subTest(code):
                cache.clear()
                self.expect_token()
                self.cdek.expect(SPEC, ORDER, 'GET', answer, path_params={'uuid': FIRST}, status=code)
                with (mock.patch.object(tasks.update_shipping_alert, 'delay') as delay,
                      (self.assertRaises(CdekError) if code == 403 else nullcontext()), (self.assertLogs('cdek', 'WARNING') if code == 403 else nullcontext())):
                    tasks.sync_open_shipments.run()
                delay.assert_called_once_with(shipment.order_id)
                shipment.refresh_from_db()
                self.assertTrue(registration.unanswered(shipment))

    def test_a_typed_number_fills_a_failed_shipment(self):
        order = self.order(delivery_tracking_number=NUMBER)
        refused = {'state': Shipment.STATE_FAILED, 'status': 'INVALID', 'status_at': timezone.now(), 'errors': 'Нет такого пункта'}
        for history, latest in (([status('CREATED', 19)], 'CREATED'), ([], '')):
            with self.subTest(latest):
                shipment = self.draft(order, **refused)
                self.expect_token()
                self.cdek.expect(SPEC, ORDERS, 'GET', reply(cdek_order(FIRST, NUMBER, *history)), query={'cdek_number': [NUMBER]})
                self.assertEqual(tasks.attach_shipment.run(order.pk), 'attached')
                shipment.refresh_from_db()
                self.assertEqual((shipment.state, shipment.origin, shipment.uuid, shipment.errors, shipment.point_code),
                                 (Shipment.STATE_REGISTERED, Shipment.ORIGIN_ATTACHED, FIRST, '', 'KLG1'))
                self.assertEqual((shipment.status, shipment.status_at is not None), (latest, bool(latest)))
                shipment.delete()
                cache.clear()


class AdminTestCase(ShippingTestCase):
    def setUp(self):
        super().setUp()
        self.admin = admin_site._registry[Order]
        self.enterContext(mock.patch('shop.order_lock.config', new=SimpleNamespace(sw_order_lock_lease=180, sw_order_lock_idle=1800)))
        self.register = self.enterContext(mock.patch.object(tasks.register_shipment, 'delay'))
        self.follow = self.enterContext(mock.patch.object(tasks.follow_shipment, 'apply_async'))

    def request(self, data=None, query=None):
        request = RequestFactory().post('/', data) if data is not None else RequestFactory().get('/', query)
        request.user = self.staff
        request.user.is_verified = lambda: True
        request._dont_enforce_csrf_checks = True
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request


@override_settings(ROOT_URLCONF='tests.test_order_admin')
class PopupTests(AdminTestCase):
    def open(self, order, data=None):
        """ The popup's response, rendered, with the tasks it queues """
        with self.captureOnCommitCallbacks(execute=True):
            response = self.admin.cdek_form(self.request(data), order.pk)
            return response.render() if hasattr(response, 'render') else response

    def data(self, order, **fields):
        """ What the popup posts """
        return {'mode': 'office', 'city': KALUGA, 'city_name': 'Калуга', 'point': 'KLG1', 'point_name': 'KLG1', 'priced_for': 'office KLG1', **fields}

    def expect_saving(self, order, **route):
        self.expect_opening((136, 451), (62, 1000), **route)

    def expect_opening(self, *priced, **route):
        """ The questions about the destination and the tariffs, with their prices """
        self.expect_token()
        self.expect_point(office())
        self.expect_sender()
        self.expect_quotes(tariff(136, 250, 3), tariff(62, 700, 2), priced=priced, **route)

    def test_shows_who_takes_the_parcel(self):
        for fields, shown in (({}, 'Покупатель, +79161234567'),
                              ({'recipient_name': 'Анна', 'recipient_phone': '+79160000002'}, 'Анна, +79160000002')):
            with self.subTest(fields):
                self.assertIn(f'<dt>Получатель</dt><dd>{shown}</dd>', self.open(self.order(**fields)).content.decode())

    def test_boxes_that_staff_have_yet_to_tell(self):
        order = self.order((self.machine, 2, 10000))
        self.draft(order, origin=Shipment.ORIGIN_BUYER, tariff_code=None)
        order.boxes.all().delete()
        page = self.open(order)  # without asking CDEK
        self.assertContains(page, 'Не указаны коробки. Укажите на странице заказа')
        self.assertNotContains(page, 'name="tariff"')
        self.assertNotContains(page, 'errornote')
        Order.objects.filter(pk=order.pk).update(delivery=Order.DELIVERY_UNKNOWN)
        self.assertContains(self.open(order), 'Сохраните доставку, и коробки появятся на странице заказа')
        self.assertContains(self.open(order, self.data(order, _quote='1')), '<p class="errornote">Не указаны коробки</p>')

    def test_shows_the_boxes(self):
        order = self.order((self.machine, 1, 10000), (self.thread, 3, 145))
        machine, thread = order.items.order_by('pk')
        self.box(order, machine)
        self.box(order, thread, weight=0.35)
        self.box(order, weight=2)
        page = self.open(order)
        for line in ('5 кг, 50×40×30 см — Janome', '0.35 кг, 50×40×30 см — Нитки × 3', '2 кг, 50×40×30 см — часть товара'):
            self.assertContains(page, f'<li>{line}</li>')

    def test_quotes_at_once_what_the_buyer_chose(self):
        order = self.order()
        self.draft(order, origin=Shipment.ORIGIN_BUYER, tariff_code=None)
        order.boxes.all().delete()
        self.expect_opening((136, 451), (62, 1000.5))
        page = self.open(order)
        self.assertContains(page, 'По весу и размерам товара')
        self.assertContains(page, 'value="136" data-price="460" checked')
        self.assertContains(page, 'value="62" data-price="1010"')
        self.assertContains(page, '<option value="KLG1" selected>')
        self.assertFalse(order.boxes.exists())
        self.cdek.assert_consumed()

    def test_quotes_a_kept_choice_anew(self):
        order = self.order(delivery_price=500)
        self.draft(order, tariff_code=62, quoted_cost=Decimal('1000.50'), price_prepaid=1010, price_cod=1010)
        self.expect_opening((136, 451), (62, 1000.5))
        page = self.open(order)
        self.assertContains(page, 'value="62" data-price="1010" checked')
        self.assertRegex(page.content.decode(), r'name="delivery_price" value="500')  # agreed with the buyer
        self.assertNotContains(page, 'СДЭК теперь возьмёт')

        order.boxes.update(weight=9)
        cache.clear()
        self.expect_opening((136, 700), (62, 1500), place={**PLACE, 'weight': 9000})
        page = self.open(order)
        self.assertContains(page, 'СДЭК теперь возьмёт 1500 руб. вместо 1000,50,')
        self.assertRegex(page.content.decode(), r'name="delivery_price" value="500')

    def test_keeps_the_quote_while_cdek_does_not_answer(self):
        order = self.order(delivery_price=500)
        self.draft(order)
        self.expect_token()
        self.cdek.expect(SPEC, POINTS, 'GET', b'Bad gateway', query={'code': ['KLG1'], 'country_code': ['RU']}, status=502)
        with self.assertLogs('cdek', 'WARNING'):
            page = self.open(order)
        self.assertContains(page, 'СДЭК не отвечает')
        self.assertContains(page, 'value="136" data-price="460')

    def test_both_prices_while_the_payment_is_not_agreed(self):
        self.free_delivery()
        order = self.order(payment=Order.PAYMENT_UNKNOWN, paid=False)
        self.expect_token()
        far = office()
        far['location']['region_code'] = FAR
        self.expect_point(far)
        self.expect_sender()
        self.expect_quotes(tariff(136, 250, 3), priced=[(136, 451)])
        page = self.open(order, self.data(order, _quote='1'))
        self.assertContains(page, 'Покупателю по предоплате')
        self.assertContains(page, '<td>0</td><td>300</td>')

        self.expect_point(far)
        self.expect_quotes(tariff(136, 250, 3), priced=[(136, 451)])
        page = self.open(order, self.data(order, _save='1', tariff=136))
        self.assertContains(page, 'Укажите стоимость доставки')
        self.assertFalse(order.shipments.exists())

    def test_saves_the_draft_and_the_delivery(self):
        order = self.order((self.machine, 1, 10000), delivery=Order.DELIVERY_UNKNOWN, delivery_info='Позвонить за час\nСДЭК до двери, Тула',
                           owner=self.staff, lock_token=uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        self.expect_saving(order)
        page = self.open(order, self.data(order, _save='1', tariff=136))
        self.assertContains(page, 'dismissPopupAndReload')
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.delivery_info, order.delivery_price, order.lock_token),
                         (Order.DELIVERY_CDEK, 'СДЭК, пункт выдачи KLG1: Калуга, ул. Глаголева, 2А\nПозвонить за час', 460, None))
        self.publish.assert_not_called()  # to the page that opened the popup, which reloads
        shipment = order.shipments.get()
        self.assertEqual((shipment.state, shipment.origin, shipment.tariff_code, shipment.quoted_cost, shipment.price_cod),
                         (Shipment.STATE_DRAFT, Shipment.ORIGIN_MANAGER, 136, 451, 460))
        self.assertEqual((order.boxes.get().weight, order.items.get().box), (5, order.boxes.get()))  # the one that the product suggests
        self.register.assert_not_called()

    def test_the_managers_own_price(self):
        order = self.order()
        self.expect_saving(order)
        self.open(order, self.data(order, _save='1', tariff=136, delivery_price='399,50'))
        order.refresh_from_db()
        self.assertEqual(order.delivery_price, Decimal('399.50'))

    def test_a_price_for_another_destination_is_not_saved(self):
        order = self.order(delivery_price=300)
        self.draft(order, price_prepaid=300, price_cod=300)
        for action in ('_save', '_register'):
            with self.subTest(action):
                cache.clear()
                self.expect_token()
                self.expect_city()
                self.expect_sender()
                self.expect_quotes(tariff(136, 250, 3), tariff(137, 400, 3, mode=3), priced=[(137, 600)], delivery_point=None)
                page = self.open(order, self.data(order, **{action: '1'}, mode='door', tariff=136, delivery_price='300'))
                self.assertContains(page, 'Место доставки изменилось')
                self.assertContains(page, 'value="137" data-price="600" checked')
                self.assertContains(page, f'name="priced_for" value="door {KALUGA}"')
                self.assertRegex(page.content.decode(), r'name="delivery_price" value="600')
                order.refresh_from_db()
                self.assertEqual((order.delivery_price, order.shipments.get().mode), (300, Shipment.MODE_OFFICE))
        self.register.assert_not_called()

        self.expect_city()
        self.expect_quotes(tariff(137, 400, 3, mode=3), priced=[(137, 600)], delivery_point=None)
        self.open(order, self.data(order, _save='1', mode='door', tariff=137, delivery_price='600', priced_for=f'door {KALUGA}'))
        order.refresh_from_db()
        self.assertEqual((order.delivery_price, order.shipments.get().mode), (600, Shipment.MODE_DOOR))

    def test_saves_the_destination_without_a_tariff(self):
        order = self.order((self.thread, 1, 145), delivery_price=100)  # nor boxes
        self.draft(order)
        order.boxes.all().delete()
        self.expect_token()
        self.expect_city()
        self.open(order, self.data(order, _save='1', mode='door'))
        order.refresh_from_db()
        shipment = order.shipments.get()
        self.assertEqual((shipment.mode, shipment.point_code, shipment.tariff_code, order.city, order.delivery_price),
                         (Shipment.MODE_DOOR, '', None, 'Калуга', 100))

    def test_a_refused_shipment_saved_as_a_draft_forgets_its_cdek_order(self):
        order = self.order()
        self.draft(order, state=Shipment.STATE_FAILED, uuid=FIRST, cdek_number=NUMBER, status='INVALID', status_at=timezone.now(), errors='Нет такого пункта')
        self.expect_saving(order)
        self.open(order, self.data(order, _save='1', tariff=136))
        shipment = order.shipments.get()
        self.assertEqual((shipment.state, shipment.uuid, shipment.cdek_number, shipment.status, shipment.status_at, shipment.errors),
                         (Shipment.STATE_DRAFT, None, '', '', None, ''))

    def test_a_collected_order_mended_in_the_popup(self):
        order = self.order(status=Order.STATUS_COLLECTED, alert=f'{registration.ALERT}: Нет такого пункта\nПозвонить')
        self.draft(order, state=Shipment.STATE_FAILED, errors='Нет такого пункта')
        self.expect_saving(order)
        with mock.patch.object(tasks.register_collected, 'delay', side_effect=tasks.register_collected.run):
            self.open(order, self.data(order, _save='1', tariff=136))
        order.refresh_from_db()
        shipment = order.shipments.get()
        self.assertEqual((order.alert, shipment.state), ('Позвонить', Shipment.STATE_PENDING))
        self.register.assert_called_once_with(shipment.pk)

        # without a tariff it can't be registered, which the alert says
        order = self.order(status=Order.STATUS_COLLECTED)
        cache.clear()
        self.expect_token()
        self.expect_point(office())
        with mock.patch.object(tasks.register_collected, 'delay', side_effect=tasks.register_collected.run):
            self.open(order, self.data(order, _save='1'))
        order.refresh_from_db()
        self.assertEqual(order.alert, f'{registration.ALERT}: не выбран тариф')

    def test_registers(self):
        order = self.order()
        self.draft(order, state=Shipment.STATE_FAILED, uuid=FIRST, errors='Нет такого пункта')
        self.expect_saving(order)
        page = self.open(order, self.data(order, _register='1', tariff=136))
        self.assertContains(page, 'dismissPopupAndReload')
        shipment = order.shipments.get()
        self.assertEqual((shipment.state, shipment.uuid, shipment.errors), (Shipment.STATE_PENDING, None, ''))
        self.register.assert_called_once_with(shipment.pk)

    def test_registers_nothing_while_something_is_missing(self):
        order = self.order(paid=False, delivery=Order.DELIVERY_UNKNOWN)
        self.expect_saving(order)
        page = self.open(order, self.data(order, _register='1', tariff=136))
        self.assertContains(page, 'Заказ не оплачен')
        self.assertContains(page, 'value="136" data-price="460" checked')
        self.assertContains(page, 'value="62" data-price="1000"')  # another may still be chosen
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.shipments.count(), order.boxes.count()), (Order.DELIVERY_UNKNOWN, 0, 0))
        self.register.assert_not_called()

    def test_a_tariff_that_cdek_no_longer_has(self):
        order = self.order()
        self.expect_saving(order)
        page = self.open(order, self.data(order, _save='1', tariff=234))
        self.assertContains(page, 'СДЭК больше не предлагает этот тариф, выберите другой')
        self.assertContains(page, 'value="136" data-price="460"')
        self.assertFalse(order.shipments.exists())

    def test_wrong_fields(self):
        order = self.order()
        page = self.open(order, self.data(order, _quote='1', point=''))
        self.assertContains(page, 'Исправьте ошибки ниже')
        self.assertContains(page, 'Выберите пункт выдачи')
        page = self.open(order, self.data(order, _quote='1', mode='door', city=''))
        self.assertContains(page, 'Выберите город')

    def test_cash_on_delivery_where_it_is_not_taken(self):
        order = self.order(payment=Order.PAYMENT_COD, paid=False)
        no_cash = {**office(), 'allowed_cod': False}
        self.expect_token()
        self.expect_point(no_cash)
        page = self.open(order, self.data(order, _save='1'))
        self.assertContains(page, 'не принимают наложенный платёж')
        self.assertFalse(order.shipments.exists())
        # the limit of the city only warns
        self.expect_point(office())
        self.expect_sender()
        self.expect_quotes(tariff(136, 250, 3), priced=[(136, 451)])
        self.expect_city(payment_limit=5000)
        self.assertContains(self.open(order, self.data(order, _quote='1')), 'не больше 5000 руб.')

    def test_a_failure_of_cdek_is_told(self):
        order = self.order()
        self.expect_token()
        self.cdek.expect(SPEC, POINTS, 'GET', b'Bad gateway', query={'code': ['KLG1'], 'country_code': ['RU']}, status=502)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertContains(self.open(order, self.data(order, _quote='1')), 'СДЭК не отвечает')

    def test_an_order_that_another_edits(self):
        other = ShopUser.objects.create(phone='+79990000001', name='Другой', is_staff=True)
        order = self.order(owner=other, lock_token=uuid4(), locked_until=timezone.now() + timedelta(minutes=5))
        self.expect_token()
        self.expect_point(office())
        self.assertContains(self.open(order, self.data(order, _save='1')), 'Заказ редактирует')
        self.assertFalse(order.shipments.exists())

    def test_a_registered_shipment_is_only_cancelled(self):
        order = self.order(delivery_tracking_number=NUMBER, alert=f'{registration.ALERT}: {registration.UNANSWERED}\nПозвонить')
        shipment = self.draft(order, state=Shipment.STATE_REGISTERED, uuid=FIRST, cdek_number=NUMBER, status='CREATED')
        self.assertContains(self.open(order), 'Отменить в СДЭК')
        self.assertNotContains(self.open(order, self.data(order, _save='1')), 'Рассчитать')
        self.expect_token()
        self.cdek.expect(SPEC, ORDER, 'DELETE', accepted(kind='DELETE'), path_params={'uuid': FIRST}, status=202)
        with mock.patch.object(tasks.attach_shipment, 'delay', side_effect=tasks.attach_shipment.run):
            self.assertContains(self.open(order, {'_cancel': '1'}), 'dismissPopupAndReload')
        shipment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual((shipment.state, order.delivery_tracking_number, order.alert), (Shipment.STATE_CANCELLING, '', 'Позвонить'))
        self.follow.assert_called_once_with((shipment.pk,), countdown=tasks.FOLLOWED_AFTER[0])

        # the next one starts from it
        Shipment.objects.filter(pk=shipment.pk).update(state=Shipment.STATE_CANCELLED)
        cache.clear()
        self.expect_opening((136, 451), (62, 1000))
        self.assertContains(self.open(order), 'value="136" data-price="460" checked')

    def test_an_order_opened_by_another_while_cdek_deletes_it(self):
        other = ShopUser.objects.create(phone='+79990000001', name='Другой', is_staff=True)
        order = self.order(delivery_tracking_number=NUMBER)
        shipment = self.draft(order, state=Shipment.STATE_REGISTERED, uuid=FIRST, cdek_number=NUMBER, status='CREATED')
        token = uuid4()

        def delete(*args):
            Order.objects.filter(pk=order.pk).update(owner=other, lock_token=token, locked_until=timezone.now() + timedelta(minutes=5))
        with mock.patch.object(order_cdek, 'ask_cdek', side_effect=delete) as ask:
            self.assertContains(self.open(order, {'_cancel': '1'}), 'dismissPopupAndReload')
            shipment.refresh_from_db()
            order.refresh_from_db()
            self.assertEqual((shipment.state, order.delivery_tracking_number, order.lock_token), (Shipment.STATE_CANCELLING, NUMBER, token))
            self.follow.assert_called_once()  # which takes the number off once the order is free
            # and one that another has open already isn't asked about
            Shipment.objects.filter(pk=shipment.pk).update(state=Shipment.STATE_REGISTERED)
            self.assertContains(self.open(order, {'_cancel': '1'}), 'Заказ редактирует')
            ask.assert_called_once()

    def test_a_refused_cancellation(self):
        token = uuid4()
        order = self.order(delivery_tracking_number=NUMBER, owner=self.staff, lock_token=token, locked_until=timezone.now() + timedelta(minutes=5))
        shipment = self.draft(order, state=Shipment.STATE_REGISTERED, uuid=FIRST, cdek_number=NUMBER, status='CREATED')
        self.expect_token()
        self.cdek.expect(SPEC, ORDER, 'DELETE', refusal('v2_order_forbidden', 'Заказ уже принят'), path_params={'uuid': FIRST}, status=400)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertContains(self.open(order, {'_cancel': '1'}), 'Заказ уже принят')
        order.refresh_from_db()
        self.assertEqual(order.lock_token, token)  # the page stays open and can be saved
        shipment.refresh_from_db()
        self.assertEqual(shipment.state, Shipment.STATE_REGISTERED)

    def test_what_cannot_be_cancelled(self):
        for fields in ({'status': 'RECEIVED_AT_SHIPMENT_WAREHOUSE'}, {'origin': Shipment.ORIGIN_ATTACHED}, {'state': Shipment.STATE_PENDING, 'uuid': None}):
            with self.subTest(fields):
                shipment = Shipment(**{'state': Shipment.STATE_REGISTERED, 'uuid': FIRST, 'origin': Shipment.ORIGIN_MANAGER, **fields})
                self.assertFalse(order_cdek.cancellable(shipment))
        self.assertFalse(order_cdek.cancellable(None))

    def test_orders_that_cdek_does_not_ship(self):
        order = self.order(seller=None)
        self.assertContains(self.open(order), order_cdek.NO_ACCOUNT)
        integration = Integration.objects.create(name='Маркет', uses_api=True, settings={}, source_site=order.site, target_site=order.site)
        with self.assertRaises(Http404):
            self.open(self.order(integration=integration))

    def test_searches(self):
        order = self.order(payment=Order.PAYMENT_COD, paid=False)
        self.expect_token()
        self.cdek.expect(SPEC, '/v2/location/suggest/cities', 'GET', [
            {'city_uuid': str(uuid4()), 'code': KALUGA, 'full_name': 'Калуга, Калужская обл., Россия', 'country_code': 'RU'},
        ], query={'name': ['Калу'], 'country_code': ['RU']})
        response = self.admin.cdek_cities(self.request(query={'q': 'Калу'}), order.pk)
        self.assertJSONEqual(response.content, {'results': [{'id': KALUGA, 'text': 'Калуга, Калужская обл., Россия'}]})

        self.cdek.expect(SPEC, POINTS, 'GET', [office(), {**office('KLG2'), 'allowed_cod': False}],
                         query={'city_code': [str(KALUGA)], 'type': ['PVZ'], 'is_handout': ['true'], 'country_code': ['RU']})
        for payment, codes in ((Order.PAYMENT_COD, ['KLG1']), (Order.PAYMENT_CARD, ['KLG1', 'KLG2'])):
            with self.subTest(payment):
                Order.objects.filter(pk=order.pk).update(payment=payment)
                response = self.admin.cdek_points(self.request(query={'city': KALUGA}), order.pk)
                self.assertEqual([point['id'] for point in json.loads(response.content)['results']], codes)
        self.assertJSONEqual(self.admin.cdek_points(self.request(query={'city': 'x'}), order.pk).content, {'results': []})


@override_settings(ROOT_URLCONF='tests.test_order_admin')
class PrintingTests(AdminTestCase):
    def expect_form(self, path, *states, uuids=(FIRST,), **options):
        self.enterContext(mock.patch.object(printing, 'PAUSE', 0))
        self.expect_token()
        self.cdek.expect(SPEC, path, 'POST', accepted(SECOND), body={'orders': [{'order_uuid': str(uuid)} for uuid in uuids], **options}, status=202)
        for state in states:
            entity = {'uuid': str(SECOND), 'orders': [{'order_uuid': str(FIRST)}], 'statuses': [
                {'code': state, 'name': state, 'date_time': moment(20)}]}
            self.cdek.expect(SPEC, path + '/{uuid}', 'GET', {'entity': entity, 'requests': [], 'related_entities': []}, path_params={'uuid': SECOND})
        if states[-1] == 'READY':
            self.cdek.expect(SPEC, path + '/{uuid}.pdf', 'GET', b'%PDF-1.4', path_params={'uuid': SECOND}, headers={'Accept': '*/*'})

    def registered(self, **fields):
        order = self.order()
        self.draft(order, **{'state': Shipment.STATE_REGISTERED, 'uuid': FIRST, 'cdek_number': NUMBER, **fields})
        return order

    def test_a_waybill_of_the_orders_page(self):
        order = self.registered()
        self.expect_form('/v2/print/orders', 'ACCEPTED', 'READY')
        response = self.admin.cdek_print(self.request(), order.pk, 'waybill')
        self.assertEqual((response.content, response['Content-Type']), (b'%PDF-1.4', 'application/pdf'))
        with self.assertRaises(Http404):
            self.admin.cdek_print(self.request(), order.pk, 'other')

    def test_labels_of_orders_in_the_list(self):
        other = UUID('72753031-0e4a-4c4d-a1b4-000000000003')
        first, second = self.registered(), self.registered(uuid=other)
        orders = Order.objects.filter(pk__in=[first.pk, second.pk]).order_by('pk')
        self.expect_form('/v2/print/barcodes', 'READY', uuids=(FIRST, other), format='A6')
        self.assertEqual(self.admin.cdek_labels_action(self.request({}), orders).content, b'%PDF-1.4')

    def test_what_cannot_be_printed(self):
        order = self.order()
        request = self.request({})
        self.assertIsNone(self.admin.cdek_waybills_action(request, Order.objects.filter(pk=order.pk)))
        self.assertEqual([str(message) for message in request._messages], [f'Не зарегистрированы в СДЭК: {order.pk}'])
        order = self.registered()
        self.expect_form('/v2/print/orders', 'INVALID')
        self.assertContains(self.admin.cdek_print(self.request(), order.pk, 'waybill').render(), 'не смог напечатать')
        with mock.patch('shop.admin.order_cdek.MAX_ORDERS', 1), self.assertNumQueries(1):
            request = self.request({})
            self.assertIsNone(self.admin.cdek_waybills_action(request, Order.objects.order_by('pk')))
        self.assertEqual([str(message) for message in request._messages], ['СДЭК печатает не больше 1 заказов за раз'])


class PointFieldTests(ShippingTestCase):
    """ The points where parcels are handed over, checked with CDEK """

    def account_form(self, **fields):
        data = {'seller': self.seller.pk, 'enabled': 'on', 'client_id': 'client-id', 'client_secret': 'client-secret', 'shipment_point': 'msk2 ', **fields}
        form_class = type('Form', (CdekAccountAdminForm,), {'Meta': type('Meta', (), {'model': CdekAccount, 'fields': list(data)})})
        return form_class(data, instance=self.account)

    def test_the_accounts_point(self):
        self.expect_token()
        self.expect_point(office('MSK2', city_code=MOSCOW), code='MSK2')
        form = self.account_form()
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['shipment_point'], 'MSK2')
        self.expect_point(code='MSK3')
        self.assertEqual(list(self.account_form(shipment_point='MSK3').errors), ['shipment_point'])

    def test_the_warehouses_point(self):
        form_class = type('Form', (SupplierAdminForm,), {'Meta': type('Meta', (), {'model': Supplier, 'fields': ['cdek_point']})})
        self.expect_token()
        self.expect_point(code='MSK3')
        self.assertFalse(form_class({'cdek_point': 'MSK3'}, instance=Supplier()).is_valid())
        self.assertTrue(form_class({'cdek_point': ''}, instance=Supplier(cdek_point='MSK2')).is_valid())
        # while CDEK doesn't answer, the code is taken
        self.cdek.expect(SPEC, POINTS, 'GET', b'Bad gateway', query={'code': ['MSK4'], 'country_code': ['RU']}, status=502)
        self.assertTrue(form_class({'cdek_point': 'MSK4'}, instance=Supplier()).is_valid())

    def test_the_text_of_a_destination_replaces_an_earlier_one(self):
        for text, expected in (('', 'СДЭК до двери, Тула'), ('СДЭК, постамат KLG5: Калуга\nПозвонить', 'СДЭК до двери, Тула\nПозвонить')):
            with self.subTest(text):
                self.assertEqual(places.with_delivery_info(text, 'СДЭК до двери, Тула'), expected)
