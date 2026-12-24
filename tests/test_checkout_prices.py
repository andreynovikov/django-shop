"""
The price of CDEK's delivery at checkout (integrations/cdek/offers.py, sewingworld/api/checkout.py): which orders the
buyer sees it for, the cheapest and the fastest tariff by each way of payment, and what choosing one does to the order.
urlopen is mocked as in test_checkout.py. See settings.py on how to run.
"""
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.template.loader import render_to_string

from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from openapi_schema_validator import OAS30ReadValidator

from integrations.cdek import pricing
from integrations.cdek.offers import PRICED_BY_MANAGER, SPECIAL_PACKING
from sewingworld.api.checkout import CDEK_FAILED, CDEK_NEEDED, NOT_OFFERED, PAYMENT_NEEDED, PAYMENT_NOT_OFFERED, POINT_GONE, \
    TARIFF_GONE, TARIFF_NEEDED
from shop.models import CdekAccount, Contractor, DeliveryOption, Order, SalesAction, Shipment
from shop.tasks import user_interaction

from .fixtures import add_product
from .marketplace_api import validate_json
from .test_cdek_shipping import FAR, MOSCOW, ShippingTestCase, tariff
from .test_checkout import KALUGA, SPEC, Base, office

OFFICE = {'mode': 'office', 'city_code': KALUGA, 'point_code': 'KLG1'}
DOOR = {'mode': 'door', 'city_code': KALUGA}
CARD, COD = Order.PAYMENT_CARD, Order.PAYMENT_COD


class PricesTestCase(Base):
    expect_quotes = ShippingTestCase.expect_quotes

    def setUp(self):
        super().setUp()
        CdekAccount.objects.filter(pk=self.account.pk).update(shipment_point='MSK660')
        Contractor.objects.filter(pk=self.seller.pk).update(yookassa_id='1', yookassa_key='key', vat_rate=Contractor.VAT_RATE_22)
        self.machine = add_product(1, article='A1', title='Janome', prom_weight=5, length=50, width=40, height=Decimal('29.5'))

    def order(self, *items, **fields):
        """ An order of one machine unless other (product, quantity) items are given """
        order = super().order(**fields)
        for product, quantity in items or ((self.machine, 1),):
            order.items.create(product=product, product_price=10000, quantity=quantity)
        return order

    def free_delivery(self):
        action = SalesAction.objects.create(name='Бесплатная доставка', slug=pricing.FREE_DELIVERY, active=True, order=1)
        self.machine.sales_actions.add(action)

    def expect_points(self, *points):
        self.cdek.expect(SPEC, '/v2/deliverypoints', 'GET', list(points), query={
            'city_code': [str(KALUGA)], 'type': ['PVZ'], 'is_handout': ['true'], 'country_code': ['RU']})

    def expect_sender(self):
        self.expect_point('MSK660', office('MSK660', city_code=MOSCOW, city='Москва'))

    def expect_city_limit(self, limit):
        self.cdek.expect(SPEC, '/v2/location/cities', 'GET', [
            {'code': KALUGA, 'city': 'Калуга', 'city_uuid': '7e8f36c1-3bcb-41ea-9b8c-0f7a4c2b7a11', 'country': 'Россия', 'country_code': 'RU',
             'region': 'Калужская обл.', 'region_code': 40, 'payment_limit': limit},
        ], query={'code': [str(KALUGA)], 'country_codes': ['RU']})

    def expect_offers(self, *priced, points=None, limit=-1):
        """ The questions that the first prices to a pickup point of the city take, [(tariff, price with insurance)] """
        self.expect_token()
        self.expect_points(*(points or [office()]))
        self.expect_sender()
        self.expect_quotes(*(listed for listed, _ in priced), priced=[(listed['tariff_code'], price) for listed, price in priced])
        if limit is not None:
            self.expect_city_limit(limit)

    def ask(self, order, **place):
        return self.client.get(f'/api/v0/orders/{order.pk}/delivery/cdek/quotes/', place or OFFICE)

    def tariffs(self, order, **place):
        response = self.ask(order, **place)
        self.assertEqual((response.status_code, response.json().get('notice')), (200, ''), response.content)
        return [(found['tariff_code'], found['price_card'], found['price_cod'], found['period_min'], found['period_max'])
                for found in response.json()['tariffs']]

    def choose_cdek(self, order, place=OFFICE, **choice):
        return self.choose(order, delivery=Order.DELIVERY_CDEK, **place, **choice)


class QuotesTests(PricesTestCase):
    def test_the_cheapest_and_the_fastest(self):
        order = self.order()
        self.expect_offers((tariff(136, 500, 4), 600), (tariff(234, 300, 6), 451.2), (tariff(62, 700, 2), 1000.5), (tariff(483, 900, 2), 1400))
        for _ in range(2):  # the second from the cache
            self.assertEqual(self.tariffs(order), [(234, 460, 460, 5, 6), (62, 1010, 1010, 1, 2)])
        self.cdek.assert_consumed()

    def test_one_that_is_both(self):
        self.expect_offers((tariff(136, 300, 3), 451), (tariff(62, 700, 3), 900))
        self.assertEqual(self.tariffs(self.order()), [(136, 460, 460, 2, 3)])

    def test_the_faster_of_the_same_price(self):
        self.expect_offers((tariff(234, 300, 6), 451), (tariff(136, 305, 3), 459))
        self.assertEqual(self.tariffs(self.order()), [(136, 460, 460, 2, 3)])

    def test_free_delivery_goes_by_the_cheapest(self):
        self.free_delivery()
        self.expect_offers((tariff(234, 300, 6), 451), (tariff(62, 700, 2), 1000))
        self.assertEqual(self.tariffs(self.order()), [(234, 0, 0, 5, 6)])

    def test_free_delivery_to_a_far_region(self):
        self.free_delivery()
        far = office()
        far['location']['region_code'] = FAR
        self.expect_offers((tariff(234, 300, 6), 451), (tariff(62, 700, 2), 1000), points=[far])
        self.assertEqual(self.tariffs(self.order()), [(234, 0, 300, 5, 6)])

    def test_to_the_door(self):
        self.expect_token()
        self.expect_city_limit(-1)
        self.expect_sender()
        self.expect_quotes(tariff(137, 400, 3, mode=3), tariff(136, 300, 3), priced=[(137, 600), (136, 400)], delivery_point=None)
        self.assertEqual(self.tariffs(self.order(), **DOOR), [(137, 600, 600, 2, 3)])

    def test_payments_that_the_order_can_have(self):
        order = self.order()
        priced = (tariff(136, 300, 3), 451)
        no_cash = {**office(), 'allowed_cod': False}
        for shop, points, limit, prices in (
            ('1', [office()], -1, (460, 460)), ('1', [office()], 10460, (460, 460)), ('1', [office()], 10459, (460, None)),
            ('1', [office()], 0, (460, None)), ('1', [no_cash], None, (460, None)), ('', [office()], -1, (None, 460)),
        ):
            with self.subTest(shop=shop, cash=points[0]['allowed_cod'], limit=limit):
                cache.clear()
                Contractor.objects.filter(pk=self.seller.pk).update(yookassa_id=shop)
                self.expect_offers(priced, points=points, limit=limit)
                self.assertEqual(self.tariffs(order), [(136, *prices, 2, 3)])
        # neither
        cache.clear()
        self.expect_offers(priced, points=[no_cash], limit=None)
        self.assertEqual(self.ask(order).json(), {'tariffs': [], 'notice': PRICED_BY_MANAGER})

    def test_orders_that_a_manager_prices(self):
        thread = add_product(2, title='Нитки')  # neither weight nor size
        table = add_product(3, title='Стол', prom_weight=20, length=Decimal('70.5'), width=40, height=10)
        self.expect_token()
        self.expect_points(office())
        for items in (((self.machine, 2),), ((self.machine, 1), (thread, 1)), ((thread, 1),), ((table, 1),)):
            with self.subTest([(product.title, quantity) for product, quantity in items]):
                order = self.order(*items)
                self.assertEqual(self.ask(order).json(), {'tariffs': [], 'notice': SPECIAL_PACKING})
                self.assertEqual(self.notices_of_options(order), {3: '', 1: '', 12: SPECIAL_PACKING, 8: ''})
        # a side of 70 cm is not over it
        self.assertEqual(self.notices_of_options(self.order((add_product(4, prom_weight=1, length=70, width=70, height=70), 1))),
                         {3: '', 1: '', 12: '', 8: ''})
        # nor one that a manager has begun to pack
        order = self.order()
        order.boxes.create(weight=5, length=50, width=40, height=30)
        self.assertEqual(self.notices_of_options(order)[12], SPECIAL_PACKING)

    def notices_of_options(self, order):
        return {option['delivery']: option['notice'] for option in self.client.get(f'/api/v0/orders/{order.pk}/delivery/').json()}

    def test_no_price_from_cdek(self):
        self.expect_token()
        self.expect_points(office())
        self.expect_sender()
        self.expect_quotes(tariff(137, 300, 3, mode=3), priced=None)
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(self.ask(self.order()).json(), {'tariffs': [], 'notice': PRICED_BY_MANAGER})
        # nor a point to hand the parcel over at
        CdekAccount.objects.update(shipment_point='')
        with self.assertLogs('cdek', 'WARNING'):
            self.assertEqual(self.ask(self.order()).json(), {'tariffs': [], 'notice': PRICED_BY_MANAGER})

    def test_cdek_does_not_answer(self):
        self.expect_token()
        self.expect_points(office())
        self.expect_point('MSK660', status=502)
        with self.assertLogs('cdek', 'WARNING'):
            response = self.ask(self.order())
        self.assertEqual((response.status_code, response.json()), (503, {'detail': CDEK_FAILED}))

    def test_refusals_and_the_schema(self):
        with GENERATOR_STATS.silence():  # warnings about the reviews app
            schema = SchemaGenerator().get_schema(request=None, public=True)
        responses = schema['paths']['/api/v0/orders/{id}/delivery/cdek/quotes/']['get']['responses']
        order = self.order()
        self.expect_offers((tariff(136, 300, 3), 451))
        validate_json(schema, OAS30ReadValidator, responses['200'], self.ask(order).json())
        for place, errors in (({'mode': 'door'}, {'city_code': [CDEK_NEEDED]}), ({'mode': 'office', 'city_code': KALUGA}, {'point_code': [CDEK_NEEDED]}),
                              ({**OFFICE, 'point_code': 'KLG9'}, {'point_code': [POINT_GONE]})):
            with self.subTest(place):
                response = self.ask(order, **place)
                self.assertEqual((response.status_code, response.json()), (400, errors))
                validate_json(schema, OAS30ReadValidator, responses['400'], response.json())
        DeliveryOption.objects.filter(delivery=Order.DELIVERY_CDEK).update(enabled=False)
        response = self.ask(order)
        self.assertEqual((response.status_code, response.json()), (400, {'detail': NOT_OFFERED}))
        validate_json(schema, OAS30ReadValidator, responses['400'], response.json())
        self.assertEqual(self.ask(self.order(status=Order.STATUS_ACCEPTED)).status_code, 409)


class ChosenPriceTests(PricesTestCase):
    def priced(self, order, **choice):
        """ The answer to a choice of the tariff 136 whose prices the buyer was shown """
        self.expect_offers((tariff(136, 300, 4), 451), (tariff(62, 700, 2), 1000))
        self.assertEqual(self.ask(order).status_code, 200)
        self.expect_point('KLG1', office())
        return self.choose_cdek(order, **{'tariff_code': 136, 'payment': COD, **choice})

    def test_the_order_takes_the_price_and_the_payment(self):
        order = self.order()
        response = self.priced(order)
        self.assertEqual(response.status_code, 200, response.content)
        self.cdek.assert_consumed()  # the prices that the buyer has seen
        data = response.json()
        self.assertEqual((data['delivery_price'], data['total'], data['payment']), (460, 10460, COD))
        self.assertEqual((data['shipment']['tariff_code'], data['shipment']['period_min'], data['shipment']['period_max']), (136, 3, 4))
        order.refresh_from_db()
        shipment = order.shipments.get()
        self.assertEqual((order.delivery_price, order.payment, shipment.origin, shipment.state), (460, COD, Shipment.ORIGIN_BUYER, Shipment.STATE_DRAFT))
        self.assertEqual((shipment.tariff_name, shipment.quoted_cost, shipment.price_prepaid, shipment.price_cod),
                         ('Посылка склад-склад', 451, 460, 460))

        # another tariff and payment for the same place
        self.expect_point('KLG1', office())
        data = self.choose_cdek(order, tariff_code=62, payment=CARD).json()
        self.assertEqual((data['delivery_price'], data['payment'], data['payable'], data['shipment']['tariff_code']), (1000, CARD, False, 62))
        # the same place alone leaves them
        self.expect_point('KLG1', office())
        data = self.choose_cdek(order).json()
        self.assertEqual((data['delivery_price'], data['payment'], data['shipment']['tariff_code']), (1000, CARD, 62))

    def test_another_choice_voids_the_price(self):
        for name, choose in (
            ('point', lambda order: (self.expect_point('KLG2', office('KLG2')), self.choose_cdek(order, {**OFFICE, 'point_code': 'KLG2'}))[1]),
            ('courier', lambda order: self.choose(order, delivery=Order.DELIVERY_COURIER)),
        ):
            with self.subTest(name):
                cache.clear()
                order = self.order()
                self.assertEqual(self.priced(order).status_code, 200)
                data = choose(order).json()
                self.assertEqual((data['delivery_price'], data['total'], data['payment']), (0, 10000, Order.PAYMENT_UNKNOWN))
                self.assertFalse(order.shipments.filter(tariff_code__isnull=False).exists())

    def test_a_managers_payment_stays(self):
        order = self.order(delivery=Order.DELIVERY_CDEK, payment=Order.PAYMENT_TRANSFER, delivery_price=500)
        self.draft(order, origin=Shipment.ORIGIN_MANAGER, tariff_code=136, tariff_name='Посылка', price_prepaid=500, price_cod=500)
        data = self.choose(order, delivery=Order.DELIVERY_COURIER).json()
        self.assertEqual((data['delivery_price'], data['payment']), (0, Order.PAYMENT_TRANSFER))

    def test_a_managers_price_of_another_delivery_stays(self):
        order = self.order(delivery=Order.DELIVERY_COURIER, delivery_price=300)
        self.expect_token()
        self.expect_point('KLG1', office())
        self.assertEqual(self.choose_cdek(order).json()['delivery_price'], 300)

    def test_choices_that_are_not_offered(self):
        order = self.order()
        self.expect_offers((tariff(136, 300, 4), 451), (tariff(62, 700, 2), 1000), (tariff(234, 500, 3), 800), limit=0)
        self.assertEqual(self.ask(order).status_code, 200)
        for choice, errors in (
            ({'tariff_code': 136}, {'payment': [PAYMENT_NEEDED]}), ({'payment': CARD}, {'tariff_code': [TARIFF_NEEDED]}),
            ({'tariff_code': 234, 'payment': CARD}, {'tariff_code': [TARIFF_GONE]}),  # neither the cheapest nor the fastest
            ({'tariff_code': 136, 'payment': COD}, {'payment': [PAYMENT_NOT_OFFERED]}),
        ):
            with self.subTest(choice):
                self.expect_point('KLG1', office())
                response = self.choose_cdek(order, **choice)
                self.assertEqual((response.status_code, response.json()), (400, errors))
        response = self.choose_cdek(order, tariff_code=136, payment=Order.PAYMENT_CASH)
        self.assertEqual((response.status_code, list(response.json())), (400, ['payment']))
        order.refresh_from_db()
        self.assertEqual((order.delivery, order.delivery_price, order.payment), (Order.DELIVERY_UNKNOWN, 0, Order.PAYMENT_UNKNOWN))

    def test_an_order_that_a_manager_prices_takes_no_tariff(self):
        order = self.order((self.machine, 2))
        self.expect_token()
        self.expect_point('KLG1', office())
        response = self.choose_cdek(order, tariff_code=136, payment=CARD)
        self.assertEqual((response.status_code, response.json()), (400, {'tariff_code': [TARIFF_GONE]}))

    def test_the_mails(self):
        order = self.order(email='buyer@example.com')
        self.priced(order)
        order.refresh_from_db()
        for kind in ('txt', 'html'):
            with self.subTest(kind):
                self.assertIn('наложенный платёж', render_to_string(f'mail/shop/order_manager.{kind}', {'order': order}))
        with mock.patch.object(user_interaction, 'confirmed_email', return_value=order.email), \
                mock.patch.object(user_interaction, 'SiteProfile'):
            user_interaction.notify_user_order_new_mail.run(order.pk)
            self.assertIn('Доставка: 460 руб.\nИтого: 10460 руб.\nОплата при получении.', mail.outbox[0].body)
            self.assertNotIn('согласует', mail.outbox[0].body)
            Order.objects.filter(pk=order.pk).update(delivery_price=0, payment=CARD)
            user_interaction.notify_user_order_new_mail.run(order.pk)
            self.assertIn('Доставка: бесплатно', mail.outbox[1].body)
            self.assertIn('Оплата банковской картой', mail.outbox[1].body)
            order.shipments.update(tariff_code=None)
            user_interaction.notify_user_order_new_mail.run(order.pk)
            self.assertIn('согласует способ оплаты', mail.outbox[2].body)
