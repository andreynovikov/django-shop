"""
What staff do with orders in the admin: the form and its lock, supplier spreadsheets, delivery, acts, 1C export,
combining orders and discounts. The views are called directly, see settings.py on how to run.
"""
import datetime
import io
import json
from datetime import timedelta
from urllib.parse import urlencode
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree

import openpyxl

from django.contrib.admin import ModelAdmin, helpers
from django.contrib.auth.models import Group, Permission
from django.contrib.admin.sites import site as admin_site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.signals import post_save
from django.http import Http404, QueryDict
from django.template import Context, Template
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path, resolve, reverse
from django.utils import timezone
from django.utils.html import escape

from shop.admin.order_supply import order_products
from shop.admin.views import goto_order, product_stock_view
from shop.models import Act, ActOrder, Box, CdekAccount, Contractor, Courier, Integration, Manager, Order, OrderItem, Product, ShopUser, \
    Stock, Store, Supplier
from sewingworld.models import SiteProfile

from .clients import count_queries
from .fixtures import add_city, add_product

# The admin is served by a process of its own (ADMIN=True), its views and templates need its URLs
urlpatterns = [path('admin/', admin_site.urls)]

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def sheets(response):
    """ Rows of each sheet of a spreadsheet """
    workbook = openpyxl.load_workbook(io.BytesIO(response.content))
    return {sheet.title: [row for row in sheet.iter_rows(values_only=True)] for sheet in workbook}


class FakeFormset(list):
    """ Inline forms of a formset, as save_related() goes through them """
    def __init__(self, model, forms):
        super().__init__(forms)
        self.empty_form = SimpleNamespace(instance=model())

    def save(self):
        pass


@override_settings(ROOT_URLCONF=__name__)
class Base(TestCase):
    def setUp(self):
        self.site = Site.objects.get_current()
        self.seller = Contractor.objects.create(code='seller', name='ООО Продавец')
        for target, new in (
            # Constance refuses the local-memory cache of the tests
            ('shop.models.order.config', SimpleNamespace(sw_default_seller=self.seller.pk)),
            ('shop.order_lock.config', SimpleNamespace(sw_order_lock_lease=180, sw_order_lock_idle=1800)),
        ):
            patcher = mock.patch(target, new=new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        self.user = ShopUser.objects.create(phone='+79161234567', name='Покупатель')
        self.admin = admin_site._registry[Order]
        self.machine = add_product(1, article='A1', title='Janome', max_discount=15,
                                   prom_weight=5, length=50, width=40, height=30)
        self.needles = add_product(2, article='A2', title='Иглы', max_discount=10,
                                   prom_weight=0.1, length=10, width=5, height=1)
        self.thread = add_product(3, article='A3', title='Нитки')

    def request(self, data=None, query=None, user=None):
        """ POST of the data, or GET with the query, by the superuser unless another user is given """
        request = RequestFactory().post('/', data) if data is not None else RequestFactory().get('/', query)
        request.user = user or self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request._dont_enforce_csrf_checks = True  # as the test client does
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def messages(self, request):
        return [str(message) for message in request._messages]

    def order(self, *items, **fields):
        """ An order with (product, quantity) items """
        fields.setdefault('user', self.user)
        fields.setdefault('site', self.site)
        fields.setdefault('seller', self.seller)
        order = Order.objects.create(**fields)
        for product, quantity in items:
            order.items.create(product=product, product_price=1000, quantity=quantity)
        return order

    def selected(self, *orders, **data):
        """ Request of an action on the orders in the list """
        return self.request({helpers.ACTION_CHECKBOX_NAME: [order.pk for order in orders], **data})

    def queryset(self, *orders):
        return Order.objects.filter(pk__in=[order.pk for order in orders])


class SupplyTests(Base):
    def setUp(self):
        super().setUp()
        self.own = Supplier.objects.create(code='Ур', code1c='own', name='Свой склад', order=1, show_in_order=True)
        self.supplier = Supplier.objects.create(code='С3', code1c='s3', name='Поставщик', order=2, show_in_order=True)
        self.aux = Supplier.objects.create(code='Доп', code1c='aux', name='Другой поставщик', order=3)
        for product, supplier, quantity, correction in (
            (self.machine, self.own, 2, -1),
            (self.machine, self.supplier, 1, 0),
            (self.machine, self.aux, 5, 0),
            (self.needles, self.own, 10, 0),
            (self.thread, self.own, 0, 0),
            (self.thread, self.supplier, 2, 0),
        ):
            Stock.objects.create(product=product, supplier=supplier, quantity=quantity, correction=correction)
        self.orders = [self.order((self.machine, 2), (self.needles, 4)), self.order((self.machine, 1), (self.thread, 5))]

    def stock(self, **data):
        request = self.selected(*self.orders, show_stock='1', supplier=self.supplier.pk, **data)
        return request, self.admin.order_stock_action(request, self.queryset(*self.orders))

    def test_own_warehouse_first_then_suppliers(self):
        _, response = self.stock(aux_supplier=self.aux.pk)
        self.assertEqual(response['Content-Type'], XLSX)
        self.assertIn("filename*=UTF-8''%D0%A13-", response['Content-Disposition'])
        self.assertEqual(sheets(response), {
            'Поставщик': [('A1', 1), ('A3', 2)],
            'Другой поставщик': [('A1', 1)],
            'Свой склад': [('A1', 1), ('A2', 4)],
            'Нет на складах': [('A3', 3)],
        })

    def test_without_auxiliary_supplier(self):
        _, response = self.stock()
        self.assertEqual(sheets(response), {
            'Поставщик': [('A1', 1), ('A3', 2)],
            'Свой склад': [('A1', 1), ('A2', 4)],
            'Нет на складах': [('A1', 1), ('A3', 3)],
        })

    def test_nothing_missing(self):
        Stock.objects.filter(product=self.thread, supplier=self.supplier).update(quantity=5)
        _, response = self.stock(aux_supplier=self.aux.pk)
        self.assertNotIn('Нет на складах', sheets(response))

    def test_orders_without_products(self):
        empty = self.order()
        request = self.selected(empty, show_stock='1', supplier=self.supplier.pk)
        self.assertIsNone(self.admin.order_stock_action(request, self.queryset(empty)))
        self.assertEqual(self.messages(request), ['Нет товаров для отгрузки у этого поставщика'])

    def test_supplier_that_is_not_there(self):
        for data in ({'supplier': ''}, {'supplier': 'С3'}, {'supplier': '0'}, {'aux_supplier': 'x'}):
            with self.subTest(data=data):
                request = self.selected(*self.orders, show_stock='1', **{'supplier': self.supplier.pk, **data})
                response = self.admin.order_stock_action(request, self.queryset(*self.orders))
                self.assertEqual(list(response.context_data['form'].errors), list(data))

    def test_supplier_form(self):
        request = self.selected(*self.orders)
        response = self.admin.order_stock_action(request, self.queryset(*self.orders))
        self.assertEqual(response.context_data['form'].initial, {'supplier': self.supplier.pk})

    def test_products_spreadsheet(self):
        request = self.selected(*self.orders)
        response = self.admin.order_products_action(request, self.queryset(*self.orders))
        self.assertEqual(response['Content-Type'], XLSX)
        self.assertEqual(sorted(sheets(response)['Products']), [('A1', 3), ('A2', 4), ('A3', 5)])

    def test_product_list_with_stock(self):
        query = {'orders': '%s,%s,x' % tuple(order.pk for order in self.orders), 'o': '2'}
        response = self.admin.order_product_list(self.request(query=query))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertLess(html.index('Janome'), html.index('Иглы'))  # by article
        self.assertIn('Ур:&nbsp;2<br/>С3:&nbsp;1<br/>', html)  # stock without corrections
        self.assertIn('Ур:&nbsp;<span style="color: var(--error-fg)">0</span><br/>С3:&nbsp;2<br/>', html)
        self.assertIn(f'href="?orders={query["orders"][:-2]}&amp;o=1"', html)  # the sort links keep the orders

    def changelist(self, query, **data):
        """ The list of orders with the query string, posted the data as the action chosen in it """
        request = self.request(data)
        request.GET = QueryDict(query)
        return request, self.admin.changelist_view(request)

    def test_select_all_takes_the_orders_the_filters_find(self):
        """ The actions take the list's filters, rather than the ids of the orders the page has checked """
        other = self.order((self.needles, 7))
        query = f'status=all&id__in={self.orders[0].pk},{self.orders[1].pk}'
        selection = {helpers.ACTION_CHECKBOX_NAME: [self.orders[0].pk], 'select_across': '1', 'index': '0'}
        _, response = self.changelist(query, action='order_products_action', **selection)
        self.assertEqual(sorted(sheets(response)['Products']), [('A1', 3), ('A2', 4), ('A3', 5)])
        # the supplier's dialog posts back the selection, not the ids
        _, response = self.changelist(query, action='order_stock_action', **selection)
        html = response.render().content.decode()
        self.assertIn('<input type="hidden" name="select_across" value="1" />', html)
        self.assertNotIn(f'value="{self.orders[1].pk}"', html)
        _, response = self.changelist(query, action='order_stock_action', select_across='1', show_stock='1', supplier=self.supplier.pk,
                                      **{helpers.ACTION_CHECKBOX_NAME: '0'})
        self.assertEqual(sheets(response)['Свой склад'], [('A1', 1), ('A2', 4)])
        # the product list gets the filters, its sort links keep them
        _, response = self.changelist(query, action='order_product_list_action', **selection)
        path, passed = response['Location'].split('?')
        self.assertEqual((path, QueryDict(QueryDict(passed)['filters'])), ('products/', QueryDict(query)))
        html = self.admin.order_product_list(self.request(query={'filters': query})).content.decode()
        self.assertIn('Иглы', html)
        self.assertNotIn(f'№{other.pk}<', html)
        self.assertIn(f'href="?{escape(urlencode({"filters": query}))}&amp;o=1"', html)

    def test_product_list_of_wrong_filters_is_empty(self):
        html = self.admin.order_product_list(self.request(query={'filters': 'status=all&nonsense=1'})).content.decode()
        self.assertNotIn('Janome', html)

    def test_nothing_checked_lists_the_products_of_the_orders_the_list_shows(self):
        done = self.order((self.needles, 7), status=Order.STATUS_DONE)
        for query in ('', f'status=all&id__in={done.pk}'):
            with self.subTest(query=query):
                _, response = self.changelist(query, action='order_product_list_action', index='0', select_across='0')
                path, passed = response['Location'].split('?')
                self.assertEqual((path, QueryDict(passed)['filters']), ('products/', query))
        # by default the active orders, as the list shows them
        for query in ({'filters': ''}, {}):
            with self.subTest(query=query):
                html = self.admin.order_product_list(self.request(query=query)).content.decode()
                self.assertIn(f'№{self.orders[0].pk}<', html)
                self.assertNotIn(f'№{done.pk}<', html)

    def test_order_0_is_no_order(self):
        html = self.admin.order_product_list(self.request(query={'orders': '0'})).content.decode()
        self.assertNotIn('Janome', html)

    def test_stock_of_all_the_products_in_one_query(self):
        with self.assertNumQueries(2):  # the items, then their stock
            products = order_products(Order.objects.values('pk'), None)
        self.assertEqual(len({product['product_id'] for product in products}), 3)

    def test_product_list_escapes_what_staff_typed(self):
        self.machine.comment_packer = '<b>хрупкое</b>'
        self.machine.save()
        self.own.code = '<i>Ур</i>'
        self.own.save()
        html = self.admin.order_product_list(self.request(query={'orders': str(self.orders[0].pk)})).content.decode()
        self.assertIn('&lt;b&gt;хрупкое&lt;/b&gt;', html)
        self.assertIn('&lt;i&gt;Ур&lt;/i&gt;:&nbsp;2<br/>', html)
        self.assertNotIn('<b>хрупкое', html)
        html = self.admin.document(self.request(query={}), self.orders[0].pk, 'productlist').content.decode()
        self.assertIn('&lt;b&gt;хрупкое&lt;/b&gt;', html)


class FilterTests(Base):
    def test_values_that_are_not_numbers_are_a_wrong_query(self):
        for query in ({'status': 'abc'}, {'delivery': 'x'}, {'delivery': '-x'}, {'owner': 'me'}):
            with self.subTest(query=query):
                response = self.admin.changelist_view(self.request(query=query))
                self.assertEqual((response.status_code, response.url), (302, '/?e=1'))
                # the product list of the orders listed with such filters has none
                response = self.admin.order_product_list(self.request(query={'filters': urlencode(query)}))
                self.assertEqual(response.status_code, 200)


class ShippingTests(Base):
    def test_act_sends_collected_orders(self):
        orders = [self.order(status=Order.STATUS_COLLECTED) for _ in range(2)]
        response = self.admin.order_act_action(self.selected(*orders), self.queryset(*orders))
        act = Act.objects.get()
        self.assertEqual(response.url, reverse('admin:shop_act_change', args=[act.pk]))
        self.assertEqual(sorted(act.orders.values_list('pk', flat=True)), sorted(order.pk for order in orders))
        self.assertEqual(set(Order.objects.values_list('status', flat=True)), {Order.STATUS_SENT})

    def test_act_is_all_or_nothing(self):
        orders = [self.order(status=Order.STATUS_COLLECTED) for _ in range(2)]
        save = Order.save

        def fail_second(order, *args, **kwargs):
            if order.pk == orders[1].pk and order.status == Order.STATUS_SENT:
                raise RuntimeError('lock timeout')
            return save(order, *args, **kwargs)

        with mock.patch.object(Order, 'save', fail_second), self.assertRaises(RuntimeError):
            self.admin.order_act_action(self.selected(*orders), self.queryset(*orders))
        self.assertFalse(Act.objects.exists())
        self.assertEqual(set(Order.objects.values_list('status', flat=True)), {Order.STATUS_COLLECTED})
        self.admin.order_act_action(self.selected(*orders), self.queryset(*orders))  # a second try finds nothing in its way
        self.assertEqual(Act.objects.get().orders.count(), 2)

    def test_act_of_orders_not_collected(self):
        orders = [self.order(status=Order.STATUS_COLLECTED), self.order(status=Order.STATUS_ACCEPTED)]
        request = self.selected(*orders)
        self.assertIsNone(self.admin.order_act_action(request, self.queryset(*orders)))
        self.assertEqual(self.messages(request), ['Нельзя выписать акт по несобранным заказам: %s' % orders[1].pk])
        self.assertFalse(Act.objects.exists())

    def test_act_of_orders_in_another_act(self):
        order = self.order(status=Order.STATUS_COLLECTED)
        ActOrder.objects.create(act=Act.objects.create(), order=order)
        request = self.selected(order)
        self.assertIsNone(self.admin.order_act_action(request, self.queryset(order)))
        self.assertEqual(self.messages(request), ['Некоторые заказы уже описаны в других актах: %s' % order.pk])
        self.assertEqual(Act.objects.count(), 1)

    def test_1c_export_needs_contractors_warehouse_and_date(self):
        order = self.order()
        request = self.selected(order)
        self.assertIsNone(self.admin.order_1c_action(request, self.queryset(order)))
        self.assertEqual(self.messages(request), [
            'В заказах не указан контрагент: %s' % order.pk,
            'В заказах не указан склад отгрузки: %s' % order.pk,
            'В заказах не указана дата проводки: %s' % order.pk,
        ])

    def test_1c_export(self):
        warehouse = Supplier.objects.create(code='Ур', code1c='own', name='Свой склад', order=1)
        order = self.order((self.machine, 1), buyer=self.seller, wirehouse=warehouse, wiring_date=datetime.date.today())
        response = self.admin.order_1c_action(self.selected(order), self.queryset(order))
        self.assertEqual(response['Content-Disposition'], 'attachment; filename=1C-%s.xml' % datetime.date.today().isoformat())

    def test_1c_export_lines_add_up_to_the_items(self):
        """
        A set's part whose price doesn't divide evenly by its quantity goes to 1C as two lines, the receipt's positions,
        which add up to its price; other items go as one line, as before
        """
        warehouse = Supplier.objects.create(code='Ур', code1c='own', name='Свой склад', order=1)
        order = self.order((self.machine, 2), buyer=self.seller, wirehouse=warehouse, wiring_date=datetime.date.today(),
                           delivery_price=300)
        order.items.create(product=self.thread, product_price=333, quantity=3, total=1000)
        response = self.admin.order_1c_action(self.selected(order), self.queryset(order))
        lines = [(line.findtext('Товар'), line.findtext('Кол'), line.findtext('Цена'))
                 for line in ElementTree.fromstring(response.content).iter('Строка')]
        # a price is written as the template writes a Decimal, as item.cost was
        machine_cost = Template('{{ cost }}').render(Context({'cost': order.items.get(product=self.machine).cost}))
        self.assertEqual(lines, [('A1', '2', machine_cost), ('A3', '2', '333,33'), ('A3', '1', '333,34'), ('06976', '1', '300,00')])

    def save_boxes(self, order, packed, boxes):
        """
        Saves the order's form with items packed as (product, quantity, box), and boxes with sizes entered
        as (box, {field: value}). The forms have saved what was entered before save_related().
        """
        items = FakeFormset(OrderItem, [
            SimpleNamespace(cleaned_data={'product': product, 'box': box}, instance=SimpleNamespace(quantity=quantity))
            for product, quantity, box in packed
        ])
        for box, entered in boxes:
            if box.pk is not None:
                Box.objects.filter(pk=box.pk).update(**entered)
                box.refresh_from_db()
        box_forms = FakeFormset(Box, [SimpleNamespace(cleaned_data=entered, instance=box) for box, entered in boxes])
        form = SimpleNamespace(instance=order, save_m2m=lambda: None)
        self.admin.save_related(self.request({}), form, [items, box_forms], True)

    def marketplace_order(self):
        integration = Integration.objects.create(name='Маркет', code='market', source_site=self.site,
                                                 target_site=self.site, uses_api=True)
        return self.order(integration=integration)

    def test_boxes_get_weight_and_sizes_of_their_items(self):
        order = self.marketplace_order()
        single, mixed, weighed = (Box.objects.create(order=order) for _ in range(3))
        new = Box(order=order)  # added in the form, not saved
        nothing = {'weight': 0, 'length': 0, 'width': 0, 'height': 0}
        self.save_boxes(order, [
            (self.machine, 1, single),
            (self.needles, 2, mixed), (self.machine, 1, mixed),
            (self.needles, 1, weighed),
        ], [
            (single, nothing),
            (mixed, {**nothing, 'length': 60}),
            (weighed, {**nothing, 'weight': 7}),
            (new, nothing),
        ])
        sizes = {box.pk: (box.weight, box.length, box.width, box.height) for box in Box.objects.all()}
        self.assertEqual(sizes, {
            single.pk: (5, 50, 40, 30),  # of its only item
            mixed.pk: (5.2, 60, 0, 0),  # weight only, the items are of different sizes
            weighed.pk: (7, 10, 5, 1),  # entered weight stays
        })

    def test_boxes_only_for_marketplaces(self):
        for order in (self.order(), self.order(delivery=Order.DELIVERY_YANDEX)):
            box = Box.objects.create(order=order)
            self.save_boxes(order, [(self.machine, 1, box)], [(box, {'weight': 0, 'length': 0, 'width': 0, 'height': 0})])
            box.refresh_from_db()
            self.assertEqual(box.weight, 0)

    @mock.patch('integrations.ym.tasks.get_labels_data')
    def test_ym_labels(self, labels):
        labels.return_value = {'orderId': 777, 'parcelBoxLabels': [{
            'fulfilmentId': 'F1', 'place': '1/1', 'weight': 2, 'deliveryServiceId': 5, 'supplierName': 'Магазин',
            'deliveryServiceName': 'INDIVIDUAL_ENTREPRENEURSHIP Иванов',
        }]}
        order = self.order()
        box = Box.objects.create(order=order)
        response = self.admin.ym_labels(self.request(), str(order.pk))
        self.assertNotIn('error', response.context_data)
        [label] = response.context_data['orders']
        self.assertEqual((label['order'], label['market_order']), (order, labels.return_value))
        [shipment] = label['shipments']
        self.assertEqual({key: shipment[key] for key in ('id', 'code', 'place', 'weight', 'delivery_service_name', 'delivery_service_id', 'supplier_name')}, {
            'id': 'F1', 'code': box.code, 'place': '1/1', 'weight': 2, 'delivery_service_name': 'ИП Иванов',
            'delivery_service_id': 5, 'supplier_name': 'Магазин',
        })
        for svg in (label['barcode'], label['market_barcode'], shipment['barcode']):
            self.assertTrue(svg.startswith('<svg'), svg[:40])
        self.assertNotEqual(label['barcode'], label['market_barcode'])

    @mock.patch('integrations.ym.tasks.get_labels_data', side_effect=Exception('Нет заказа'))
    def test_ym_labels_error(self, labels):
        response = self.admin.ym_labels(self.request(), str(self.order().pk))
        self.assertEqual((response.context_data['error'], response.context_data['orders']), ('Нет заказа', []))


class EditingTests(Base):
    def test_combine_orders_of_a_buyer(self):
        order, other = self.order((self.machine, 1)), self.order((self.needles, 3))
        response = self.admin.combine_form(self.request({'order_number': other.pk}), str(order.pk))
        self.assertIn('opener.dismissPopupAndReload(window)', response.content.decode())
        self.assertEqual(sorted(order.items.values_list('product', 'quantity')), [(1, 1), (2, 3)])
        self.assertEqual(list(other.items.values_list('product', 'quantity')), [(2, 3)])

    def test_combined_items_leave_their_box(self):
        order, other = self.order((self.machine, 1)), self.order((self.needles, 3))
        box = Box.objects.create(order=other)
        other.items.update(box=box)
        self.admin.combine_form(self.request({'order_number': other.pk}), str(order.pk))
        self.assertEqual(list(order.items.values_list('box', flat=True)), [None, None])
        self.assertEqual(other.items.get().box, box)

    def test_combine_orders_of_different_buyers(self):
        order = self.order((self.machine, 1))
        other = self.order((self.needles, 3), user=ShopUser.objects.create(phone='+79160000000'))
        response = self.admin.combine_form(self.request({'order_number': other.pk}), str(order.pk))
        self.assertEqual(response.context_data['form'].errors['order_number'], ['Разные пользователи у заказов'])
        self.assertEqual(order.items.count(), 1)

    def discounts(self, order, **data):
        response = self.admin.discount_form(self.request(data), str(order.pk))
        self.assertIn('opener.dismissPopupAndReload(window)', response.content.decode())
        return sorted(order.items.values_list('product', 'pct_discount', 'val_discount'))

    def test_percent_discount_up_to_the_products_maximum(self):
        order = self.order((self.machine, 1), (self.needles, 1), (self.thread, 1))
        order.items.filter(product=self.thread).update(pct_discount=9)
        self.assertEqual(self.discounts(order, discount=8, unit='pct'), [(1, 8, 0), (2, 8, 0), (3, 9, 0)])
        self.assertEqual(self.discounts(order, discount=12, unit='pct'), [(1, 12, 0), (2, 10, 0), (3, 10, 0)])

    def test_discount_in_roubles(self):
        order = self.order((self.machine, 1), (self.needles, 1))
        order.items.filter(product=self.needles).update(val_discount=150)
        self.assertEqual(self.discounts(order, discount=100, unit='val'), [(1, 0, 100), (2, 0, 150)])

    def test_discount_takes_nothing_off_a_gift(self):
        order = self.order((self.machine, 1), (self.needles, 1))
        order.items.filter(product=self.needles).update(pct_discount=100)
        # one bigger than the gift's price would make it cost less than nothing
        self.assertEqual(self.discounts(order, discount=5000, unit='val'), [(1, 0, 5000), (2, 100, 0)])
        self.assertEqual(self.discounts(order, discount=5, unit='pct'), [(1, 5, 5000), (2, 100, 0)])


class ItemRowTests(Base):
    """ The rows of the order's items in its form """
    def save_rows(self, order, *rows):
        request = self.request()
        [inline] = [inline for inline in self.admin.get_inline_instances(request, order) if inline.model is OrderItem]
        formset_class = inline.get_formset(request, order)
        prefix = formset_class.get_default_prefix()
        data = {f'{prefix}-TOTAL_FORMS': len(rows), f'{prefix}-INITIAL_FORMS': 0}
        for index, row in enumerate(rows):
            row = {'pct_discount': 0, 'val_discount': 0, 'quantity': 1, 'total': 0, **row}
            data.update({f'{prefix}-{index}-{name}': value for name, value in row.items()})
        formset = formset_class(data, instance=order, prefix=prefix)
        self.assertTrue(formset.is_valid(), formset.errors)
        formset.save()

    def test_item_added_without_a_price_gets_the_products_price(self):
        order = self.order()
        self.save_rows(order, {'product': self.machine.pk, 'product_price': 0}, {'product': self.needles.pk, 'product_price': 50})
        self.assertEqual([item.product_price for item in order.items.all()], [self.machine.price, 50])


class FormPageTests(Base):
    """ Pages with a form: of the custom views, which the order page opens in popups, and of the actions in the list """

    def test_popup(self):
        order = self.order(name='Иван Петров')
        response = self.admin.discount_form(self.request(query={'_popup': '1'}), str(order.pk))
        context = response.context_data
        self.assertEqual((context['is_popup'], context['title'], context['action_title']), ('1', 'Укажите скидку', 'Применить'))
        self.assertEqual((context['cl'], context['opts']), (self.admin, Order._meta))
        self.assertFalse(context['form'].is_bound)
        self.assertIsNone(context['messages'])  # nothing left by other pages
        self.assertIn('Укажите скидку', response.render().content.decode())

    def test_failure_is_an_error_of_the_form(self):
        order = self.order()
        response = self.admin.combine_form(self.request({'order_number': 999999, '_popup': '1'}), str(order.pk))
        self.assertEqual(response.context_data['form'].errors['__all__'], ['Order matching query does not exist.'])
        self.assertEqual(response.context_data['is_popup'], '1')

    def test_invalid_form(self):
        order = self.order()
        response = self.admin.discount_form(self.request({'discount': 'много', 'unit': 'pct'}), str(order.pk))
        self.assertIn('discount', response.context_data['form'].errors)

    @mock.patch('shop.admin.order.send_message')
    def test_sms_leaves_an_empty_form(self, send):
        response = self.admin.send_sms_form(self.request({'message': 'Заказ готов', '_popup': '1'}), '+79161234567')
        send.delay.assert_called_once_with('+79161234567', 'Заказ готов')
        context = response.context_data
        self.assertEqual(context['messages'], ['Сообщение отправлено, закройте окно'])
        self.assertFalse(context['form'].is_bound)
        self.assertEqual((context['title'], context['is_popup']), ('Укажите текст сообщения для +79161234567', '1'))
        self.assertIn('Сообщение отправлено, закройте окно', response.render().content.decode())

    def test_action_forms(self):
        Supplier.objects.create(code='С3', code1c='s3', name='Поставщик', order=2)
        orders = [self.order(), self.order()]
        for action, name, title in (
            ('order_stock_action', 'show_stock', 'Выберите поставщика'),
        ):
            with self.subTest(action):
                response = getattr(self.admin, action)(self.selected(*orders), self.queryset(*orders))
                context = response.context_data
                self.assertEqual((context['action'], context['action_name'], context['title'], context['is_popup']), (action, name, title, 0))
                self.assertEqual(list(context['queryset']), orders)
                html = response.render().content.decode()
                for order in orders:
                    self.assertIn('<input type="hidden" name="_selected_action" value="%s" />' % order.pk, html)
        self.assertNotIn('messages', self.admin.order_stock_action(self.selected(*orders), self.queryset(*orders)).context_data)


class ListTests(Base):
    """ The list of orders """

    def setUp(self):
        super().setUp()
        SiteProfile.objects.update_or_create(site=self.site, defaults={'order_prefix': 'SW'})
        self.manager = Manager.objects.create(name='Менеджер', color='#ba2121')
        self.courier = Courier.objects.create(name='Курьер')
        self.integration = Integration.objects.create(name='Маркет', code='market', source_site=self.site,
                                                      target_site=self.site, uses_api=True)

    def changelist(self):
        return self.admin.changelist_view(self.request(query={})).render()

    def add_orders(self, count):
        for _ in range(count):
            self.order((self.machine, 1), (self.needles, 2), manager=self.manager, owner=self.staff, courier=self.courier)
            self.order((self.thread, 3), integration=self.integration)

    def test_queries_do_not_grow_with_the_orders(self):
        self.add_orders(1)
        few = count_queries(self.changelist)
        self.add_orders(3)
        self.assertContains(self.changelist(), 'class="action-select"', count=8)
        self.assertEqual(count_queries(self.changelist), few)

    def test_title_takes_the_integration_prefix_before_the_site_prefix(self):
        other = Integration.objects.create(name='Другая', code='other', source_site=self.site, target_site=self.site,
                                           order_prefix='ДР')
        own = self.order(integration=other)
        plain = self.order(integration=self.integration)  # no prefix of its own
        direct = self.order(delivery=Order.DELIVERY_EXPRESS)
        self.assertEqual(own.title, f'ДР-{own.pk}')
        self.assertEqual(plain.title, f'SW-{plain.pk}')
        self.assertEqual(direct.title, f'SW-{direct.pk}/Э')
        SiteProfile.objects.filter(site=self.site).update(order_prefix='')
        self.assertEqual(Order.objects.get(pk=plain.pk).title, str(plain.pk))
        html = self.changelist().content.decode()
        self.assertIn(f'>ДР-{own.pk}</b>', html)
        self.assertIn(f'>{plain.pk}</b>', html)

    def test_express_orders_are_marked_until_complete_or_canceled(self):
        taxi = Integration.objects.create(name='Такси', code='taxi', source_site=self.site, target_site=self.site,
                                          uses_api=True, settings={'is_taxi': True})
        marked = [self.order(delivery=Order.DELIVERY_EXPRESS), self.order(integration=taxi),
                  self.order(delivery=Order.DELIVERY_EXPRESS, status=Order.STATUS_SENT)]
        unmarked = [self.order(), self.order(delivery=Order.DELIVERY_EXPRESS, status=Order.STATUS_DONE),
                    self.order(delivery=Order.DELIVERY_EXPRESS, status=Order.STATUS_FINISHED),
                    self.order(integration=taxi, status=Order.STATUS_CANCELED)]
        # The list shows the orders in work by default
        html = self.admin.changelist_view(self.request(query={'status': 'all'})).render().content.decode()
        self.assertEqual(html.count('class="is-express"'), len(marked))
        for order in marked:
            self.assertIn(f'class="is-express"><b>{order.title}</b>', html)
        for order in unmarked:
            self.assertIn(f'<span style="white-space:nowrap"><b>{order.title}</b>', html)

    def test_comments_show_the_integrations_number_and_the_tracking_number(self):
        self.order(integration=self.integration, integration_number='789', delivery_tracking_number='TRACK1')
        self.order(delivery_tracking_number='TRACK2')
        html = self.changelist().content.decode()
        self.assertIn('<span class="sw-c" style="--c: #2121ba">№789</span> <span class="sw-c" style="--c: #21baba">TRACK1</span>', html)
        self.assertIn('<span class="sw-c" style="--c: #21baba">TRACK2</span>', html)

    def test_customer_data_is_escaped(self):
        self.order(name='<script>alert(1)</script>', delivery_info='"Доставка" <b>')
        html = self.changelist().content.decode()
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertIn('&quot;Доставка&quot; &lt;b&gt;', html)
        self.assertNotIn('<script>alert(1)', html)


class SearchTests(Base):
    """ The list's search, which looks in each relation apart and finds what Django's own search of search_fields does """

    def setUp(self):
        super().setUp()
        other = ShopUser.objects.create(phone='+79161112233', name='Анна Смирнова', email='anna@example.com', postcode='190000')
        self.by_name = self.order(name='Иван Петров', city='Москва')
        self.by_user = self.order(user=other, city='Санкт-Петербург')
        self.by_serial = self.order((self.machine, 1), (self.needles, 1))
        self.by_serial.items.update(serial_number='SN-12345')  # both items, the order is found once
        self.done = self.order(name='Иван Сидоров', status=Order.STATUS_DONE)

    def found(self, term, **query):
        changelist = self.admin.get_changelist_instance(self.request(query={'q': term, **query}))
        return sorted(changelist.queryset.values_list('pk', flat=True))

    def test_orders_are_found_by_their_fields_their_users_and_their_items(self):
        self.assertEqual(self.found('Смирнова'), [self.by_user.pk])
        self.assertEqual(self.found('sn-123'), [self.by_serial.pk])
        # every word, each in any relation
        self.assertEqual(self.found('Петербург ANNA@'), [self.by_user.pk])
        self.assertEqual(self.found('Петербург Иван'), [])
        self.assertEqual(self.found('"Иван Петров"'), [self.by_name.pk])

    def test_the_lists_filters_apply(self):
        self.assertEqual(self.found('Иван'), [self.by_name.pk])  # the orders in work by default
        self.assertEqual(self.found('Иван', status='all'), sorted([self.by_name.pk, self.done.pk]))
        self.assertEqual(self.found('Иван', status=Order.STATUS_DONE), [self.done.pk])

    def test_the_same_orders_as_djangos_search(self):
        terms = ['Иван', 'Иван Москва', 'Смирнова', 'anna@', '1900', 'SN-123 Janome', '"Иван Петров"', 'Петербург Анна',
                 str(self.by_name.pk), '+7916', 'нет такого', '%', '_', "'Иван'"]
        for query in ({}, {'status': 'all'}):
            for term in terms:
                with self.subTest(term=term, query=query):
                    with mock.patch.object(type(self.admin), 'get_search_results', ModelAdmin.get_search_results):
                        expected = self.found(term, **query)
                    self.assertEqual(self.found(term, **query), expected)


class PermissionTests(Base):
    """ Actions and custom views need the permissions on orders that what they do needs, not just staff """

    def staff_with(self, *permissions):
        user = ShopUser.objects.create(phone='+7999000%04d' % ShopUser.objects.count(), is_staff=True)
        user.user_permissions.set(Permission.objects.filter(content_type__app_label='shop', codename__in=permissions))
        return ShopUser.objects.get(pk=user.pk)  # without the cache of permissions

    def actions(self, user):
        """ The order admin's own actions the user gets, without those that apps like massadmin add to every admin """
        return set(self.admin.get_actions(self.request(query={}, user=user))) & set(self.admin.actions)

    def test_actions_of_those_who_only_view(self):
        self.assertEqual(self.actions(self.staff_with('view_order')), {
            'order_product_list_action', 'order_1c_action', 'order_stock_action',
            'order_products_action', 'order_ym_action', 'ym_labels', 'cdek_waybills_action', 'cdek_labels_action'})
        self.assertEqual(self.actions(self.staff_with('change_order')), set(self.admin.actions))
        self.assertEqual(self.actions(self.staff_with()), set())

    def test_views_that_change_an_order(self):
        order = self.order((self.machine, 1))
        viewer = self.staff_with('view_order')
        with self.assertRaises(PermissionDenied):
            self.admin.discount_form(self.request({'discount': 5, 'unit': 'pct'}, user=viewer), order.pk)
        with self.assertRaises(PermissionDenied):
            self.admin.combine_form(self.request({'order_number': self.order().pk}, user=viewer), order.pk)
        with self.assertRaises(PermissionDenied):
            self.admin.cdek_form(self.request({'_save': '1'}, user=viewer), order.pk)
        self.assertEqual(order.items.get().pct_discount, 0)
        self.assertEqual(self.admin.unlock(self.request({'_lock_token': 'x'}, user=viewer), order.pk).status_code, 204)
        with self.assertRaises(PermissionDenied):
            self.admin.take_over(self.request({}, user=viewer), order.pk)
        with self.assertRaises(PermissionDenied):
            self.admin.document(self.request(query={}, user=self.staff_with()), order.pk, 'bill')

    def test_staff_of_some_sites_get_only_their_orders(self):
        order = self.order((self.machine, 1))
        spb = self.staff_with('view_order', 'change_order', 'change_order_spb')
        with self.assertRaises(Http404):
            self.admin.document(self.request(query={}, user=spb), order.pk, 'bill')
        with self.assertRaises(Http404):
            self.admin.discount_form(self.request({'discount': 5, 'unit': 'pct'}, user=spb), order.pk)

    def test_staff_of_some_sites_list_the_products_and_alerts_of_their_orders(self):
        spb_site = Site.objects.create(pk=6, domain='spb.test', name='СПб')
        theirs = self.order((self.needles, 1), site=spb_site, alert='Позвонить')
        other = self.order((self.machine, 1), alert='Чужой')
        spb = self.staff_with('view_order', 'change_order', 'change_order_spb')
        html = self.admin.order_product_list(self.request(query={'orders': f'{theirs.pk},{other.pk}'}, user=spb)).content.decode()
        self.assertIn('Иглы', html)
        self.assertIn('<span style="color: var(--error-fg)">отсутствует</span>', html)  # no stock anywhere
        self.assertNotIn('Janome', html)
        with mock.patch('shop.admin.order.OrderAdmin.get_list_display', return_value=['id']):  # the alerts only
            html = self.admin.changelist_view(self.request(query={}, user=spb)).render().content.decode()
        self.assertIn(reverse('admin:shop_order_change', args=[theirs.pk]), html)
        self.assertNotIn('Чужой', html)

    def test_going_to_an_order_shows_its_page(self):
        for number, location in (
            (' 12 ', reverse('admin:shop_order_change', args=[12])),
            ('12a', reverse('admin:index')),
            ('', reverse('admin:index')),
        ):
            with self.subTest(number=number):
                request = self.request(query={'order': number})
                request.META['HTTP_REFERER'] = 'https://elsewhere.test/'
                self.assertEqual(goto_order(request)['Location'], location)
        # a missing order and one of another site look the same
        spb = self.staff_with('view_order', 'change_order', 'change_order_spb')
        for order_id in (str(self.order().pk), '999999'):
            with self.subTest(order_id=order_id):
                request = self.request(query={}, user=spb)
                response = self.admin.change_view(request, order_id)
                self.assertEqual((response.status_code, response['Location']), (302, reverse('admin:index')))

    @mock.patch('django.contrib.admin.ModelAdmin.change_view')  # the form itself needs constance from the cache
    def test_opening_without_change_permission_does_not_lock(self, change_view):
        order = self.order()
        self.admin.change_view(self.request(query={}, user=self.staff_with('view_order')), str(order.pk))
        order.refresh_from_db()
        self.assertIsNone(order.owner)
        self.admin.change_view(self.request(query={}), str(order.pk))
        order.refresh_from_db()
        self.assertEqual(order.owner, self.staff)


class UrlTests(Base):
    """ The URLs of the custom views, which templates and widgets reverse with positional arguments """

    def test_urls(self):
        for name, args, kwargs in (
            ('shop_order_document', [5, 'bill'], {'id': 5, 'template': 'bill'}),
            ('shop_order_product_list', [], {}),
            ('print-warranty-card', [5, 7], {'order_id': 5, 'item_id': 7}),
            ('shop_order_combine', [5], {'id': 5}),
            ('shop_order_discount', [5], {'id': 5}),
            ('shop_order_ym_labels', [5], {'arg': 5}),
            ('shop_order_cdek', [5], {'id': 5}),
            ('shop_order_cdek_cities', [5], {'id': 5}),
            ('shop_order_cdek_points', [5], {'id': 5}),
            ('shop_order_cdek_print', [5, 'waybill'], {'id': 5, 'form': 'waybill'}),
            ('shop_order_lock', [5], {'id': 5}),
            ('shop_order_unlock', [5], {'id': 5}),
            ('shop_order_take_over', [5], {'id': 5}),
            ('shop_order_send_sms', ['+79161234567'], {'phone': '+79161234567'}),
            ('shop_act_print', [5], {'id': 5}),
            ('shop_product_stock', [5], {'id': 5}),
            ('shop_product_clone', [5], {'id': 5}),
            ('shop_product_stock_correction', [], {}),
            ('shop_product_import_1c', [], {}),
            ('shop_product_import_1c_status', [], {}),
        ):
            with self.subTest(name):
                url = reverse('admin:' + name, args=args)
                self.assertEqual(resolve(url).kwargs, kwargs)

    def test_document_names_are_words(self):
        with self.assertRaises(Exception):
            reverse('admin:shop_order_document', args=[5, '../bill'])


class FormData(HTMLParser):
    """ What a browser posts of a form as the page shows it, {name: [values]} """
    def __init__(self, form_id):
        super().__init__()
        self.form_id = form_id
        self.data = {}
        self.in_form = False
        self.select = None
        self.textarea = None

    def add(self, name, value):
        self.data.setdefault(name, []).append(value)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.in_form = attrs.get('id') == self.form_id
        if not self.in_form or 'disabled' in attrs:
            return
        if tag == 'input' and attrs.get('name'):
            kind = attrs.get('type', 'text')
            if kind in ('submit', 'button', 'image', 'file'):
                return
            if kind in ('checkbox', 'radio'):
                if 'checked' in attrs:
                    self.add(attrs['name'], attrs.get('value', 'on'))
                return
            self.add(attrs['name'], attrs.get('value', ''))
        elif tag == 'select':
            self.select = {'name': attrs.get('name'), 'first': None, 'chosen': False}
        elif tag == 'option' and self.select is not None:
            if self.select['first'] is None:
                self.select['first'] = attrs.get('value', '')
            if 'selected' in attrs:
                self.add(self.select['name'], attrs.get('value', ''))
                self.select['chosen'] = True
        elif tag == 'textarea':
            self.textarea = {'name': attrs.get('name'), 'text': []}

    def handle_endtag(self, tag):
        if tag == 'form':
            self.in_form = False
        elif tag == 'select' and self.select is not None:
            if self.in_form and not self.select['chosen'] and self.select['first'] is not None:
                self.add(self.select['name'], self.select['first'])
            self.select = None
        elif tag == 'textarea' and self.textarea is not None:
            text = ''.join(self.textarea['text'])
            self.add(self.textarea['name'], text[1:] if text.startswith('\n') else text)  # as browsers drop it
            self.textarea = None

    def handle_data(self, data):
        if self.textarea is not None:
            self.textarea['text'].append(data)


class LockTests(Base):
    """
    The lock of the order's page (shop/order_lock.py), and saves that write only what the staff member changed on it.
    A page is rendered and its form posted back as a browser would.
    """

    def setUp(self):
        super().setUp()
        SiteProfile.objects.update_or_create(site=self.site, defaults={'order_prefix': 'SW'})  # the list's titles
        Contractor.objects.filter(pk=self.seller.pk).update(is_seller=True)  # else the form can't show it
        self.other = ShopUser.objects.create(phone='+79990000001', name='Борис', is_staff=True, is_superuser=True)
        self.publish = mock.patch('sewingworld.notifications.publish').start()
        self.addCleanup(mock.patch.stopall)
        self.order_ = self.order((self.machine, 1), (self.needles, 2), manager_comment='Позвонить')

    def open(self, user=None):
        """ The order's page as the user's browser gets it, and what its form posts """
        response = self.admin.change_view(self.request(query={}, user=user), str(self.order_.pk)).render()
        form = FormData('order_form')
        form.feed(response.content.decode())
        return response, form.data

    def post(self, data, button='_continue', user=None, **changes):
        data = {**data, button: 'yes', **{name: [value] for name, value in changes.items()}}
        return self.admin.change_view(self.request(data, user=user), str(self.order_.pk))

    def saves(self):
        """ The orders saved while the block runs """
        saved = []

        def receiver(sender, instance, **kwargs):
            saved.append(instance.pk)
        post_save.connect(receiver, sender=Order, weak=False, dispatch_uid='lock_tests')
        self.addCleanup(post_save.disconnect, sender=Order, dispatch_uid='lock_tests')
        return saved

    def lock_config(self, response):
        start = response.content.decode().index('<script id="order-lock-config" type="application/json">')
        text = response.content.decode()[start:].split('>', 1)[1].split('</script>', 1)[0]
        return json.loads(text)

    def test_opening_takes_the_lock_without_saving_the_order(self):
        saved = self.saves()
        response, data = self.open()
        self.order_.refresh_from_db()
        self.assertEqual(self.order_.lock_holder, self.staff)
        self.assertEqual(data['_lock_token'], [str(self.order_.lock_token)])
        self.assertEqual(self.lock_config(response)['token'], str(self.order_.lock_token))
        self.assertIn('initial-manager_comment', data)
        self.assertEqual(saved, [])

    def test_page_of_another_staff_member_waits(self):
        self.open()
        response, data = self.open(user=self.other)
        html = response.content.decode()
        self.assertIn('Заказ редактирует: ', html)
        self.assertIn('id="order-take-over"', html)
        self.assertNotIn('order-lock-config', html)
        self.assertNotIn('_lock_token', data)
        self.order_.refresh_from_db()
        self.assertEqual(self.order_.owner, self.staff)

    def test_untouched_page_overwrites_nothing(self):
        _, data = self.open()
        # an integration writes the order and an item while the page is open
        Order.objects.filter(pk=self.order_.pk).update(delivery_info='Трек 123', status=Order.STATUS_ACCEPTED)
        OrderItem.objects.filter(order=self.order_, product=self.needles).update(product_price=777)
        saved = self.saves()
        self.assertEqual(self.post(data).status_code, 302)
        self.order_.refresh_from_db()
        self.assertEqual((self.order_.delivery_info, self.order_.status), ('Трек 123', Order.STATUS_ACCEPTED))
        self.assertEqual(self.order_.items.get(product=self.needles).product_price, 777)
        self.assertEqual(saved, [])
        self.assertEqual(self.order_.owner, self.staff)  # the main button keeps the lock

    def test_recipient_for_cdek(self):
        response, data = self.open()
        self.assertIn('Имя получателя', response.content.decode())
        self.assertEqual((data['recipient_name'], data['recipient_phone']), ([''], ['']))
        for typed in ('8 (916) 000-00-02', '+7 916 000 00 02', '9160000002'):
            with self.subTest(typed):
                Order.objects.filter(pk=self.order_.pk).update(recipient_name='', recipient_phone='')
                self.assertEqual(self.post(data, recipient_name='Анна', recipient_phone=typed).status_code, 302)
                self.order_.refresh_from_db()
                self.assertEqual((self.order_.recipient_name, self.order_.recipient_phone), ('Анна', '+79160000002'))
        refused = self.post(data, recipient_phone='+357 99 123456').render().content.decode()
        self.assertIn('Укажите российский номер', refused)

    def test_only_what_was_changed_is_written(self):
        _, data = self.open()
        Order.objects.filter(pk=self.order_.pk).update(delivery_info='Трек 123')
        OrderItem.objects.filter(order=self.order_, product=self.needles).update(product_price=777)
        needles = next(name[:-len('-product')] for name, value in data.items()
                       if name.endswith('-product') and value == [str(self.needles.pk)])
        self.assertEqual(self.post(data, manager_comment='Перезвонить', **{needles + '-quantity': '5'}).status_code, 302)
        self.order_.refresh_from_db()
        self.assertEqual((self.order_.manager_comment, self.order_.delivery_info), ('Перезвонить', 'Трек 123'))
        item = self.order_.items.get(product=self.needles)
        self.assertEqual((item.quantity, item.product_price), (5, 777))

    def test_save_and_release(self):
        _, data = self.open()
        self.assertEqual(self.post(data, button='_save').status_code, 302)
        self.order_.refresh_from_db()
        self.assertEqual((self.order_.owner, self.order_.lock_token, self.order_.locked_until), (None, None, None))

    def test_page_that_lost_the_lock_does_not_save(self):
        _, data = self.open()
        old_token = data['_lock_token'][0]
        with self.captureOnCommitCallbacks(execute=True):
            response = self.admin.take_over(self.request({}, user=self.other), self.order_.pk)
        self.assertEqual(response.url, reverse('admin:shop_order_change', args=[self.order_.pk]))
        stream, notice = self.publish.call_args.args
        self.assertEqual(stream, f'sw:admin:order:{self.order_.pk}')
        self.assertEqual((notice['type'], notice['token']), ('lock-lost', old_token))
        self.assertIn('Борис', notice['message'])
        self.open(user=self.other)  # the page of the one who unlocked it opens with the lock

        response = self.post(data, manager_comment='Перезвонить')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Заказ редактирует Борис', response.render().content.decode())
        self.order_.refresh_from_db()
        self.assertEqual(self.order_.manager_comment, 'Позвонить')
        self.assertEqual(self.order_.owner, self.other)

    def test_heartbeat(self):
        _, data = self.open()
        token = data['_lock_token'][0]
        Order.objects.filter(pk=self.order_.pk).update(locked_until=timezone.now() - timedelta(seconds=1))
        response = self.admin.lock(self.request({'_lock_token': token}), self.order_.pk)
        self.assertEqual(json.loads(response.content), {'held': True})
        self.order_.refresh_from_db()
        self.assertGreater(self.order_.locked_until, timezone.now() + timedelta(seconds=170))
        response = self.admin.lock(self.request({'_lock_token': token}, user=self.other), self.order_.pk)
        self.assertEqual(json.loads(response.content), {'held': False, 'message': f'Заказ редактирует {self.staff}.'})

    def test_leaving_the_page_releases_only_its_own_lock(self):
        _, data = self.open()
        self.assertEqual(self.admin.unlock(self.request({'_lock_token': 'not a token'}), self.order_.pk).status_code, 204)
        self.admin.unlock(self.request({'_lock_token': '6a2f41a3-c54d-4d58-9a7b-7bd06c7f1a1e'}), self.order_.pk)
        self.order_.refresh_from_db()
        self.assertEqual(self.order_.owner, self.staff)
        self.admin.unlock(self.request({'_lock_token': data['_lock_token'][0]}), self.order_.pk)
        self.order_.refresh_from_db()
        self.assertIsNone(self.order_.owner)

    def test_lock_views_take_post_only(self):
        for view in (self.admin.lock, self.admin.unlock, self.admin.take_over):
            with self.subTest(view.__name__):
                self.assertEqual(view(self.request(query={}), self.order_.pk).status_code, 405)

    def test_list_shows_locks_in_force(self):
        self.open()
        other = self.order(owner=self.other, locked_until=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(other.lock_holder)
        html = self.admin.changelist_view(self.request(query={})).render().content.decode()
        self.assertEqual(html.count('ti-lock'), 1)


class CdekBoxTests(Base):
    """ The boxes on the page of an order that we register with CDEK (integrations/cdek/packages.py) """
    FILLED = {'weight': '6.5', 'length': '60', 'width': '40', 'height': '35'}
    EMPTY = dict.fromkeys(FILLED, '0')

    def setUp(self):
        super().setUp()
        Contractor.objects.filter(pk=self.seller.pk).update(is_seller=True)  # else the form can't show it
        self.account = CdekAccount.objects.create(seller=self.seller, enabled=True, client_id='id', client_secret='secret', shipment_point='MSK660')
        mock.patch('sewingworld.notifications.publish').start()
        self.register = mock.patch('integrations.cdek.tasks.register_collected.delay').start()
        self.addCleanup(mock.patch.stopall)

    def cdek_order(self, *items, **fields):
        return self.order(*items or [(self.machine, 1)], **{'delivery': Order.DELIVERY_CDEK, 'status': Order.STATUS_ACCEPTED, **fields})

    def box(self, order, **measures):
        return Box.objects.create(order=order, **{'weight': 5, 'length': 50, 'width': 40, 'height': 30, **measures})

    def open(self, order):
        """ The page and what its form posts """
        html = self.admin.change_view(self.request(query={}), str(order.pk)).render().content.decode()
        form = FormData('order_form')
        form.feed(html)
        return html, form.data

    def save(self, order, *added, **changes):
        """ Saves the page with the boxes added; returns the errors of its items and boxes, none once it is saved """
        _, data = self.open(order)
        count = order.boxes.count()
        for index, measures in enumerate(added, count):
            data.update({f'boxes-{index}-{name}': [value] for name, value in {'id': '', 'order': str(order.pk), **measures}.items()})
        data.update({'boxes-TOTAL_FORMS': [str(count + len(added))], '_continue': ['yes'], **{name: [str(value)] for name, value in changes.items()}})
        with self.captureOnCommitCallbacks(execute=True):
            response = self.admin.change_view(self.request(data), str(order.pk))
        if response.status_code == 302:
            return []
        return [error for inline in response.context_data['inline_admin_formsets'] for row in inline.formset.errors
                for errors in row.values() for error in errors]

    def test_only_orders_that_we_register_have_them(self):
        market = Integration.objects.create(name='Озон', code='ozon', source_site=self.site, target_site=self.site, uses_api=True, settings={}, admin_user_fields=[])
        for fields, shown in (({}, True), ({'delivery': Order.DELIVERY_COURIER}, False), ({'integration': market}, False)):
            with self.subTest(fields):
                html, data = self.open(self.cdek_order(**fields))
                self.assertEqual(('boxes-TOTAL_FORMS' in data, 'items-0-box' in data, '5 кг 50&times;40&times;30 см' in html), (shown,) * 3)
        CdekAccount.objects.update(enabled=False)
        self.assertNotIn('boxes-TOTAL_FORMS', self.open(self.cdek_order())[1])

    def test_an_item_goes_only_in_a_box_of_its_order(self):
        order = self.cdek_order()
        box, other = self.box(order), self.box(self.cdek_order())
        html, _ = self.open(order)
        self.assertEqual(html.count(f'>{box}</option>'), 2)  # of the item, and of the row for a new one
        self.assertNotIn(other.code, html)

    def test_a_single_box_gets_the_items_and_their_measures(self):
        order = self.cdek_order()
        self.assertEqual(self.save(order, self.EMPTY), [])
        box = order.boxes.get()
        self.assertEqual((box.weight, box.length, box.width, box.height, order.items.get().box), (5, 50, 40, 30, box))
        self.register.assert_not_called()

    def test_a_collected_order_needs_its_boxes(self):
        collected = {'status': Order.STATUS_COLLECTED}
        self.assertEqual(self.save(self.cdek_order(), **collected), ['Не выбрана коробка'])
        self.assertEqual(self.save(self.cdek_order(), self.EMPTY, **collected),
                         ['Отсутствует вес', 'Отсутствует длина', 'Отсутствует ширина', 'Отсутствует высота'])
        order = self.cdek_order((self.machine, 1), (self.thread, 2))
        self.assertEqual(self.save(order, self.FILLED, self.FILLED, **collected), ['Не выбрана коробка'] * 2)
        self.assertFalse(order.boxes.exists())
        self.assertEqual(self.save(order, self.FILLED, **collected), [])  # which holds both
        self.assertEqual(set(order.items.values_list('box', flat=True)), {order.boxes.get().pk})
        self.register.assert_called_with(order.pk)

    def test_a_box_being_deleted_does_not_count(self):
        order = self.cdek_order()
        self.box(order)
        self.assertEqual(self.save(order, status=Order.STATUS_COLLECTED, **{'boxes-0-DELETE': 'on'}), ['Не выбрана коробка'])

    def test_orders_that_staff_register_or_send_otherwise_need_none(self):
        with mock.patch('integrations.cdek.tasks.attach_shipment.delay'):
            for changes in ({'delivery_tracking_number': '1106394999'}, {'delivery': Order.DELIVERY_COURIER}):
                with self.subTest(changes):
                    self.assertEqual(self.save(self.cdek_order(), status=Order.STATUS_COLLECTED, **changes), [])

    def test_a_collected_order_that_waited_for_its_boxes_is_registered(self):
        order = self.cdek_order(status=Order.STATUS_COLLECTED)
        self.box(order)
        order.items.update(box=order.boxes.get())
        self.assertEqual(self.save(order, manager_comment='Позвонить'), [])
        self.register.assert_not_called()
        self.assertEqual(self.save(order, **{'boxes-0-weight': '7'}), [])
        self.register.assert_called_once_with(order.pk)

    def test_a_copy_of_the_order_has_no_boxes(self):
        order = self.cdek_order()
        order.items.update(box=self.box(order))
        _, data = self.open(order)
        self.assertEqual(self.admin.change_view(self.request({**data, '_saveasnew': 'yes'}), str(order.pk)).status_code, 302)
        copy = Order.objects.exclude(pk=order.pk).get()
        self.assertEqual((copy.boxes.count(), copy.items.get().box), (0, None))
        self.assertEqual(order.items.get().box, order.boxes.get())


class IntegrationNumberTests(Base):
    """ The integration's number of an order in its form: locked for an integration with an API, until unlocked """

    def setUp(self):
        super().setUp()
        Contractor.objects.filter(pk=self.seller.pk).update(is_seller=True)  # else the form can't show it
        mock.patch('sewingworld.notifications.publish').start()
        self.addCleanup(mock.patch.stopall)
        self.market = Integration.objects.create(name='Маркет', code='market', source_site=self.site,
                                                 target_site=self.site, uses_api=True, admin_user_fields=['name'])

    def open(self, order):
        """ The order's page, the inputs of its numbers and what its form posts """
        html = self.admin.change_view(self.request(query={}), str(order.pk)).render().content.decode()
        form = FormData('order_form')
        form.feed(html)
        inputs = {name: html[html.index(f'name="{name}"'):].split('>', 2)[:2]
                  for name in ('integration_number', 'delivery_tracking_number') if f'name="{name}"' in html}
        return html, inputs, form.data

    def test_number_of_an_integration_with_an_api_is_locked(self):
        order = self.order(integration=self.market, integration_number='789', delivery_tracking_number='TRACK1')
        html, inputs, data = self.open(order)
        number, button = inputs['integration_number']
        self.assertIn('readonly', number)
        self.assertIn('class="button locked-text-input-unlock"', button)
        tracking, after = inputs['delivery_tracking_number']
        self.assertNotIn('readonly', tracking)
        self.assertNotIn('locked-text-input-unlock', after)
        self.assertIn('js/locked-text-input.js', html)

        # a read-only input is posted as it is
        self.assertEqual(data['integration_number'], ['789'])
        response = self.admin.change_view(self.request({**data, '_continue': 'yes', 'integration_number': ['790']}), str(order.pk))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual((order.integration_number, order.delivery_tracking_number), ('790', 'TRACK1'))

    def test_a_number_the_integration_has_is_refused(self):
        other = Integration.objects.create(name='Другая', code='other', source_site=self.site, target_site=self.site)
        for integration in (self.market, other):  # the form of the other has no integration field
            with self.subTest(integration=integration.code):
                taken = self.order(integration=integration, integration_number='789')
                order = self.order(integration=integration, integration_number='790')
                _, _, data = self.open(order)
                response = self.admin.change_view(self.request({**data, '_continue': 'yes', 'integration_number': ['789']}), str(order.pk))
                self.assertEqual(response.status_code, 200)
                errors = response.context_data['adminform'].form.errors
                self.assertEqual(errors, {'integration_number': [f'Этот номер в интеграции {integration.name} уже у заказа {taken.pk}.']})
                order.refresh_from_db()
                self.assertEqual(order.integration_number, '790')
                taken.delete()

        # a number of another integration is free
        self.order(integration=other, integration_number='789')
        order = self.order(integration=self.market, integration_number='791')
        _, _, data = self.open(order)
        response = self.admin.change_view(self.request({**data, '_continue': 'yes', 'integration_number': ['789']}), str(order.pk))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.integration_number, '789')

    def test_empty_number_or_one_of_an_integration_without_an_api_is_not_locked(self):
        other = Integration.objects.create(name='Другая', code='other', source_site=self.site, target_site=self.site)
        for order in (self.order(integration=self.market), self.order(integration=other, integration_number='789')):
            with self.subTest(integration=order.integration.code):
                html, inputs, _ = self.open(order)
                number, after = inputs['integration_number']
                self.assertNotIn('readonly', number)
                self.assertNotIn('locked-text-input-unlock', html)

    def test_tracking_number_is_in_the_delivery_row_and_the_integrations_number_in_a_row_of_its_own(self):
        def rows(order):
            [(_, main), *_] = self.admin.get_fieldsets(self.request(query={}), order)
            return main['fields']

        direct = rows(self.order())
        self.assertEqual(direct[1], ['delivery', 'delivery_price', 'delivery_tracking_number', 'courier'])
        self.assertNotIn([], direct)
        self.assertEqual(rows(self.order(integration=self.market))[1], ['delivery', 'delivery_price', 'delivery_tracking_number'])
        self.assertIn(['integration_number'], rows(self.order(integration=self.market)))
        self.assertIn(['integration_number', 'delivery_barcode'],
                      rows(self.order(integration=self.market, meta={'barcode': 'BARCODE'})))

    def test_orders_without_an_integration_have_only_the_tracking_number(self):
        _, inputs, _ = self.open(self.order(delivery_tracking_number='TRACK1'))
        self.assertEqual(list(inputs), ['delivery_tracking_number'])


class DeliveryChoiceTests(Base):
    """ The ways of delivery in an order's form: a service that is no more is there only for the orders that went by it """
    open = IntegrationNumberTests.open

    def setUp(self):
        super().setUp()
        Contractor.objects.filter(pk=self.seller.pk).update(is_seller=True)  # else the form can't show it
        mock.patch('sewingworld.notifications.publish').start()
        self.addCleanup(mock.patch.stopall)

    def offered(self, order):
        """ The gone services that the order's page offers """
        form = self.admin.change_view(self.request(query={}), str(order.pk)).context_data['adminform'].form
        choices = [value for value, _ in form.fields['delivery'].widget.choices]
        self.assertEqual(len(choices), len(set(choices)))
        self.assertLessEqual({Order.DELIVERY_UNKNOWN, Order.DELIVERY_CDEK, Order.DELIVERY_POST}, set(choices))
        return {value for value in choices if value in Order.DELIVERY_GONE}

    def save(self, order, **fields):
        _, _, data = self.open(order)
        response = self.admin.change_view(self.request({**data, '_continue': 'yes', **fields}), str(order.pk))
        order.refresh_from_db()
        return response

    def test_gone_services_are_not_offered(self):
        order = self.order(delivery=Order.DELIVERY_COURIER)
        self.assertEqual(self.offered(order), set())
        for gone in Order.DELIVERY_GONE:
            response = self.save(order, delivery=[str(gone)])
            self.assertIn('delivery', response.context_data['adminform'].form.errors)
            self.assertEqual(order.delivery, Order.DELIVERY_COURIER)

    def test_an_old_order_keeps_its_service(self):
        for gone in Order.DELIVERY_GONE:
            with self.subTest(gone):
                order = self.order(delivery=gone)
                self.assertEqual(self.offered(order), {gone})
                self.assertEqual(self.save(order, manager_comment=['Проверен']).status_code, 302)
                self.assertEqual((order.delivery, order.manager_comment), (gone, 'Проверен'))


class StaffIntegrationTests(Base):
    """
    Orders of an integration whose orders staff add (Integration.manual_orders), such as goods sent to a marketplace's
    warehouse: the list's menu of new orders, and the integration in place of the site, which follows it
    """

    def setUp(self):
        super().setUp()
        Contractor.objects.filter(pk=self.seller.pk).update(is_seller=True)  # else the form can't show it
        self.buyer = Contractor.objects.create(code='buyer', name='ООО Площадка')
        mock.patch('sewingworld.notifications.publish').start()
        self.addCleanup(mock.patch.stopall)
        self.ozon_site = Site.objects.create(domain='ozon-fbo', name='Ozon FBO')
        self.service = ShopUser.objects.create(phone='0002', name='Ozon')  # the marketplace's service user
        self.ozon = Integration.objects.create(name='Ozon FBO', code='ozon_fbo', source_site=self.ozon_site, target_site=self.site,
                                               enabled=True, manual_orders=True, uses_fbo=True, seller=self.seller, buyer=self.buyer,
                                               user=self.service)
        self.wb_site = Site.objects.create(domain='wb-fbo', name='WB FBO')
        self.wb = Integration.objects.create(name='WB FBO', code='wb_fbo', source_site=self.wb_site, target_site=self.site,
                                             enabled=True, manual_orders=True, uses_fbo=True)
        # none of these takes staff's orders
        Integration.objects.create(name='Выключена', code='off', source_site=self.site, target_site=self.site, manual_orders=True)
        Integration.objects.create(name='Фид', code='feed', source_site=self.site, target_site=self.site, enabled=True)
        Integration.objects.create(name='Маркет', code='market', source_site=self.site, target_site=self.site, enabled=True,
                                   uses_api=True)
        self.add_url = reverse('admin:shop_order_add')

    def menu(self, user=None):
        """ The list's new orders, [(link, title)], None without the menu, and whether it has the plain add button """
        html = self.admin.changelist_view(self.request(query={}, user=user)).render().content.decode()
        plain = f'href="{self.add_url}" class="addlink">' in html
        if 'id="newordermenu"' not in html:
            return None, plain
        menu = html[html.index('id="newordermenu"'):].split('</ul>', 1)[0]
        return [tuple(item.split('</a>', 1)[0].split('">', 1)) for item in menu.split('<li><a href="')[1:]], plain

    def page(self, response):
        """ The form of an order's page and what the page posts """
        html = response.render().content.decode()
        data = FormData('order_form')
        data.feed(html)
        return response.context_data['adminform'].form, data.data

    def test_list_offers_a_plain_order_or_one_of_each_integration_taking_them(self):
        self.assertEqual(self.menu(), ([
            (self.add_url, 'Обычный заказ'),
            (f'{self.add_url}?integration={self.ozon.pk}', 'Ozon FBO'),
            (f'{self.add_url}?integration={self.wb.pk}', 'WB FBO'),
        ], True))  # the button falls back to the plain order without the menu's script
        Integration.objects.filter(manual_orders=True).update(enabled=False)
        self.assertEqual(self.menu(), (None, True))
        viewer = ShopUser.objects.create(phone='+79990000009', is_staff=True)
        viewer.user_permissions.set(Permission.objects.filter(content_type__app_label='shop', codename='view_order'))
        Integration.objects.filter(manual_orders=True).update(enabled=True)
        self.assertEqual(self.menu(ShopUser.objects.get(pk=viewer.pk)), (None, False))

    def test_new_order_of_an_integration(self):
        form, data = self.page(self.admin.add_view(self.request(query={'integration': self.ozon.pk})))
        self.assertNotIn('site', form.fields)
        self.assertEqual(list(form.fields['integration'].queryset), [self.ozon, self.wb])
        self.assertEqual((data['integration'], data['user'], data['seller'], data['buyer']),
                         ([str(self.ozon.pk)], [str(self.service.pk)], [str(self.seller.pk)], [str(self.buyer.pk)]))
        self.assertIn('integration_number', form.fields)  # such as the number of the supply

        # posted to the plain add page, as a list with filters does: the form tells
        response = self.admin.add_view(self.request({**data, 'integration_number': ['SUP-1'], '_save': ['yes']}))
        self.assertEqual(response.status_code, 302, getattr(response, 'context_data', None) and response.context_data['adminform'].form.errors)
        order = Order.objects.get(integration=self.ozon)
        self.assertEqual((order.site, order.seller, order.buyer, order.integration_number, order.user),
                         (self.ozon_site, self.seller, self.buyer, 'SUP-1', self.service))

    def test_plain_new_order_has_its_site_and_no_integration(self):
        for query in ({}, {'integration_number': '1'}):
            with self.subTest(query=query):
                form, _ = self.page(self.admin.add_view(self.request(query=query)))
                self.assertIn('site', form.fields)
                self.assertNotIn('integration', form.fields)

    def test_the_site_follows_the_integration_that_only_a_superuser_changes(self):
        order = self.order((self.machine, 1), integration=self.ozon, site=self.ozon_site)
        form, data = self.page(self.admin.change_view(self.request(query={}), str(order.pk)))
        self.assertNotIn('site', form.fields)
        self.assertEqual(list(form.fields['integration'].queryset), [self.ozon, self.wb])
        response = self.admin.change_view(self.request({**data, '_continue': 'yes', 'integration': [str(self.wb.pk)]}), str(order.pk))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual((order.integration, order.site), (self.wb, self.wb_site))

        manager = ShopUser.objects.create(phone='+79990000008', is_staff=True)
        manager.user_permissions.set(Permission.objects.filter(content_type__app_label='shop', codename__in=['view_order', 'change_order']))
        readonly = self.admin.get_readonly_fields(self.request(query={}, user=ShopUser.objects.get(pk=manager.pk)), order)
        self.assertTrue({'site', 'integration'} <= set(readonly))

    def test_a_disabled_integration_stays_with_its_orders(self):
        order = self.order((self.machine, 1), integration=self.ozon, site=self.ozon_site)
        Integration.objects.filter(pk=self.ozon.pk).update(enabled=False)
        form, data = self.page(self.admin.change_view(self.request(query={}), str(order.pk)))
        self.assertEqual(list(form.fields['integration'].queryset), [self.ozon, self.wb])
        response = self.admin.change_view(self.request({**data, '_continue': 'yes', 'manager_comment': ['Отгружено']}), str(order.pk))
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual((order.integration, order.site, order.manager_comment), (self.ozon, self.ozon_site, 'Отгружено'))

    def test_saved_as_new_it_keeps_the_integration_and_the_items(self):
        for fields in ({'integration': self.ozon, 'site': self.ozon_site}, {}):
            with self.subTest(integration=bool(fields)):
                order = self.order((self.machine, 2), (self.needles, 1), **fields)
                _, data = self.page(self.admin.change_view(self.request(query={}), str(order.pk)))
                response = self.admin.change_view(self.request({**data, '_saveasnew': 'yes'}), str(order.pk))
                self.assertEqual(response.status_code, 302)
                copy = Order.objects.order_by('-pk').first()
                self.assertNotEqual(copy, order)
                self.assertEqual((copy.integration, copy.site), (fields.get('integration'), fields.get('site', self.site)))
                self.assertEqual(sorted(copy.items.values_list('product', 'quantity', 'product_price')),
                                 [(self.machine.pk, 2, 1000), (self.needles.pk, 1, 1000)])
                self.assertEqual(order.items.count(), 2)

    def test_an_integration_with_an_api_takes_no_staff_orders(self):
        both = Integration(name='Оба', code='both', source_site=self.site, target_site=self.site, uses_api=True, manual_orders=True)
        with self.assertRaisesMessage(ValidationError, 'Заказы интеграции, использующей API, персонал не вносит.'):
            both.validate_constraints()
        with transaction.atomic(), self.assertRaises(IntegrityError):
            both.save()


class ReservationTests(Base):
    """ Orders that store assistants reserve, see OrderViewSet.reserve(): they hold stock of their supplier alone """
    open = IntegrationNumberTests.open

    def setUp(self):
        super().setUp()
        self.own = Supplier.objects.create(code='Ур', code1c='own', name='Свой склад', order=1, show_in_order=True)
        self.shop = Supplier.objects.create(code='м1', code1c='m1', name='Склад магазина', order=2)
        Stock.objects.create(product=self.machine, supplier=self.own, quantity=2)
        Stock.objects.create(product=self.machine, supplier=self.shop, quantity=3)

    def reservation(self, supplier=None, quantity=1):
        return self.order((self.machine, quantity), status=Order.STATUS_RESERVED, reserve_supplier=supplier or self.shop)

    def test_reservation_shows_the_stock_of_its_supplier(self):
        reservation = self.reservation(quantity=2)
        self.order((self.machine, 1))  # holds stock in general, not at the store
        html = product_stock_view(self.machine, reservation)
        self.assertIn('м1:&nbsp;3<a href="/admin/shop/order/?id__in=%d&amp;status=all" class="sw-c" style="--c: magenta" '
                      'title="резерв">&minus;2</a><br/>' % reservation.pk, html)
        self.assertNotIn('Ур:', html)
        self.assertNotIn('Зак:', html)

    def test_reservation_without_stock_at_its_supplier(self):
        Stock.objects.filter(supplier=self.shop).delete()
        self.assertIn('отсутствует', product_stock_view(self.machine, self.reservation()))

    def test_other_orders_show_the_reservations_of_their_suppliers(self):
        first, second = self.reservation(self.own), self.reservation(self.own, quantity=2)
        self.reservation()  # of a supplier not shown in orders
        order = self.order((self.machine, 1))
        html = product_stock_view(self.machine, order)
        self.assertIn('Ур:&nbsp;2<a href="/admin/shop/order/?id__in=%d,%d&amp;status=all" class="sw-c" style="--c: magenta" '
                      'title="резерв">&minus;3</a><br/>' % (first.pk, second.pk), html)
        self.assertNotIn('м1:', html)
        self.assertNotIn('Зак:', html)  # reservations are not orders in progress

    def test_supplier_of_the_reservation_in_its_form(self):
        def fields(order):
            return [field for name, options in self.admin.get_fieldsets(self.request(query={}), order)
                    for row in options['fields'] for field in ([row] if isinstance(row, str) else row)]

        self.assertIn('reserve_supplier', fields(self.reservation()))
        self.assertNotIn('reserve_supplier', fields(self.order()))
        self.assertIn('reserve_supplier', self.admin.massadmin_exclude)  # not all the orders edited may be reserved

    def test_staff_move_a_reservation_to_another_supplier(self):
        Contractor.objects.filter(pk=self.seller.pk).update(is_seller=True)  # else the form can't show it
        Supplier.objects.filter(pk=self.own.pk).update(count_in_stock=Supplier.COUNT_STOCK)
        reservation = self.reservation(quantity=2)
        self.assertEqual(Product.objects.get(pk=self.machine.pk).instock, 2)
        *_, data = self.open(reservation)
        self.assertEqual(data['reserve_supplier'], [str(self.shop.pk)])  # an input, also for a supplier not shown in lists

        def save(**changes):
            with mock.patch('sewingworld.notifications.publish'):
                response = self.admin.change_view(self.request({**data, '_continue': 'yes', **changes}), str(reservation.pk))
            self.assertEqual(response.status_code, 302, getattr(response, 'context_data', None) and response.context_data['adminform'].form.errors)
            reservation.refresh_from_db()
            return Product.objects.get(pk=self.machine.pk)

        product = save(reserve_supplier=[str(self.own.pk)])
        self.assertEqual((reservation.reserve_supplier, reservation.status), (self.own, Order.STATUS_RESERVED))
        self.assertEqual((product.num, product.instock), (-1, 0))  # counted again: it holds what the site sells
        self.assertEqual(Order.reserved_quantities([self.machine.pk]), {(self.machine.pk, self.own.pk): 2})

    def test_list_shows_reservations_in_work(self):
        reservation = self.reservation()
        self.order(status=Order.STATUS_DONE)
        cl = self.admin.changelist_view(self.request(query={})).context_data['cl']
        self.assertEqual([order.pk for order in cl.result_list], [reservation.pk])
        self.assertIn('--c: magenta', self.admin.colored_status(reservation))

    def test_moving_or_clearing_a_reservation_counts_the_stock_again(self):
        reservation = self.reservation()

        def num_after(**changes):
            Product.objects.filter(pk=self.machine.pk).update(num=5)
            for field, value in changes.items():
                setattr(reservation, field, value)
            reservation.save()
            return Product.objects.get(pk=self.machine.pk).num

        self.assertEqual(num_after(manager_comment='Перезвонить'), 5)
        self.assertEqual(num_after(reserve_supplier=self.own), -1)  # moved to another supplier
        self.assertEqual(num_after(status=Order.STATUS_CANCELED), -1)
        self.assertEqual(num_after(reserve_supplier=self.shop), 5)  # holds nothing any more
        self.assertEqual(num_after(status=Order.STATUS_RESERVED), -1)  # reserved again

    @mock.patch('shop.signals.notify_manager_telegram')
    @mock.patch('shop.signals.notify_manager')
    def test_managers_hear_of_new_orders_and_reservations_once(self, mail, post):
        reservation = self.reservation()
        express = self.order(delivery=Order.DELIVERY_EXPRESS)
        order = self.order()  # by mail alone: only express orders and reservations are posted to Telegram
        self.assertEqual((mail.apply_async_on_commit.call_count, post.apply_async_on_commit.call_count), (3, 2))
        self.assertEqual([call.args[0] for call in post.apply_async_on_commit.call_args_list],
                         [(reservation.id,), (express.id,)])
        for status in (Order.STATUS_ACCEPTED, Order.STATUS_WAITING, Order.STATUS_RESERVED):
            for changed in (reservation, express, order):
                changed.status = status
                changed.save()
        self.assertEqual((mail.apply_async_on_commit.call_count, post.apply_async_on_commit.call_count), (3, 2))

    @mock.patch('shop.signals.notify_user_order_delivered_shop')
    def test_customer_hears_the_reservation_is_ready_to_pick_up_once(self, ready):
        [store] = Store.objects.bulk_create([Store(city=add_city(), site=self.site, supplier=self.shop, address='Ленина, 1', name='Магазин')])
        reservation = self.order((self.machine, 1), status=Order.STATUS_RESERVED, reserve_supplier=self.shop, store=store)
        self.reservation()  # without a store, as no reservation is made
        ready.delay_on_commit.assert_called_once_with(reservation.id)
        for status in (Order.STATUS_ACCEPTED, Order.STATUS_RESERVED):
            reservation.status = status
            reservation.save()
        ready.delay_on_commit.assert_called_once_with(reservation.id)


@override_settings(ROOT_URLCONF=__name__)
class StoreAssistantTests(TestCase):
    """ The assistants of a store, chosen in its admin among the holders of the role """

    def test_choices_are_the_holders_of_the_role(self):
        role = Permission.objects.get(codename='store_assistant')
        direct = ShopUser.objects.create(phone='+79160000001', name='Мария')
        direct.user_permissions.add(role)
        group = Group.objects.create(name='Продавцы магазинов')
        group.permissions.add(role)
        member = ShopUser.objects.create(phone='+79160000002', name='Иван')
        member.groups.add(group)
        former = ShopUser.objects.create(phone='+79160000003', name='Пётр')  # lost the role, still at the store
        ShopUser.objects.create(phone='+79160000004', name='Покупатель')
        [store] = Store.objects.bulk_create([Store(city=add_city(), site=Site.objects.get_current(), address='Ленина, 1', name='Магазин')])
        store.assistants.add(former)
        admin = admin_site._registry[Store]
        field = Store._meta.get_field('assistants')

        request = RequestFactory().get('/')
        request.user = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        request.resolver_match = resolve(reverse('admin:shop_store_change', args=[store.pk]))
        self.assertEqual(list(admin.formfield_for_manytomany(field, request).queryset), [member, direct, former])
        request.resolver_match = resolve(reverse('admin:shop_store_add'))
        self.assertEqual(list(admin.formfield_for_manytomany(field, request).queryset), [member, direct])
        self.assertEqual(admin.formfield_for_foreignkey(Store._meta.get_field('supplier'), request).widget.__class__.__name__,
                         'AutocompleteSelect')
