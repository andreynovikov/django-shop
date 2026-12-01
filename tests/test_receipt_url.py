"""
The link to an order's receipt at the fiscal data operator (PosTerminal.order_receipt_url()), and the shared contract of
order.meta['fiscalInfo'] that its sources, YooKassa and the couriers' ModulPOS terminals, fill. See settings.py on how
to run.
"""
import io
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from unittest import mock

from django.contrib import admin
from django.contrib.sites.models import Site
from django.test import RequestFactory, TestCase

from shop.models import Contractor, Courier, Order, PosTerminal, ShopUser
from shop.models.contractor import FISCAL_KEYS
from shop.tasks.integrations import delete_modulpos_order
from integrations.yookassa.tasks import fiscal_info

from .test_modulpos import RECEIPT, Base as ModulPOSBase, cashdocs
from .test_yookassa import FISCAL_INFO, receipts

YOOKASSA = {**FISCAL_INFO, 'sum': 701}
OFD = 'https://consumer.1-ofd.ru/ticket?s={sum}&fn={fnNumber}&i={fnDocNumber}&fp={fnDocMark}&n=1'
TAXCOM = 'https://receipt.taxcom.ru/v01/show?fp={fnDocMark}&s={sum}'


class Base(TestCase):
    def setUp(self):
        self.seller = Contractor.objects.create(code='seller', name='ООО Продавец')
        # Constance refuses the local-memory cache of the tests
        self.enterContext(mock.patch('shop.models.order.config', new=SimpleNamespace(sw_default_seller=self.seller.pk)))
        self.user = ShopUser.objects.create(phone='+79161234567')
        # the terminal of the courier's is another contractor's, so it is none of the seller's
        terminal = PosTerminal.objects.create(id='courier', seller=Contractor.objects.create(code='courier', name='ИП Курьер'))
        self.courier = Courier.objects.create(name='Курьер', pos_terminal=terminal)

    def order(self, fiscal=YOOKASSA, paid=True, **fields):
        order = Order.objects.create(user=self.user, site=Site.objects.get_current(), seller=self.seller, **fields)
        Order.objects.filter(pk=order.pk).update(paid=paid, meta={'fiscalInfo': fiscal} if fiscal else None)
        return Order.objects.get(pk=order.pk)


class ReceiptUrlTests(Base):
    def url(self, order, fiscal=None):
        return PosTerminal.order_receipt_url(order, fiscal)

    def test_operators(self):
        terminal = PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)
        order = self.order()
        self.assertEqual(self.url(order), OFD.format(**YOOKASSA))
        terminal.fiscal_operator = PosTerminal.OPERATOR_TAXCOM
        terminal.save()
        self.assertEqual(self.url(self.order()), TAXCOM.format(**YOOKASSA))

    def test_seller_terminal_with_an_operator_lowest_id(self):
        PosTerminal.objects.create(id='a', seller=self.seller)
        PosTerminal.objects.create(id='c', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)
        PosTerminal.objects.create(id='b', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_TAXCOM)
        self.assertEqual(self.url(self.order()), TAXCOM.format(**YOOKASSA))

    def test_modulpos_receipt_is_at_the_couriers_terminal_operator(self):
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)
        PosTerminal.objects.filter(id='courier').update(fiscal_operator=PosTerminal.OPERATOR_TAXCOM)
        self.assertEqual(self.url(self.order(RECEIPT, courier=self.courier)), TAXCOM.format(**RECEIPT))
        # YooKassa's receipt of an order a courier delivered is the seller's
        self.assertEqual(self.url(self.order(courier=self.courier)), OFD.format(**YOOKASSA))
        # a courier's terminal without an operator leaves it to the seller's
        PosTerminal.objects.filter(id='courier').update(fiscal_operator=None)
        self.assertEqual(self.url(self.order(RECEIPT, courier=self.courier)), OFD.format(**RECEIPT))

    def test_given_fiscal_data(self):
        """ The API's receipt lookup passes the data it found before the order keeps it """
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)
        self.assertEqual(self.url(self.order(fiscal=None), YOOKASSA), OFD.format(**YOOKASSA))

    def test_without_operators_the_order_number_decides(self):
        # TODO: remove with the fallback in PosTerminal.order_receipt_url()
        order = self.order()
        for order_id, expected in ((152983, OFD), (152982, TAXCOM)):
            with self.subTest(order_id=order_id):
                order.id = order_id
                self.assertEqual(self.url(order), expected.format(**YOOKASSA))

    def test_no_receipt(self):
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)
        missing = {key: value for key, value in YOOKASSA.items() if key != 'fnDocMark'}
        for name, order in (
            ('unpaid', self.order(paid=False)),
            ('no fiscal data', self.order(fiscal=None)),
            ('not registered yet', self.order({**YOOKASSA, 'registration': 'pending'})),
            ('a key missing', self.order(missing)),
            ('a key empty', self.order({**YOOKASSA, 'fnDocMark': ''})),
        ):
            with self.subTest(name):
                self.assertIsNone(self.url(order))


class FiscalContractTests(ModulPOSBase):
    """
    What each source keeps in order.meta['fiscalInfo'] makes a receipt link: every key of FISCAL_KEYS with a numeric
    sum, and the registration status only YooKassa's has, which tells a receipt of a courier's terminal apart
    """

    def modulpos(self):
        order = self.order()
        self.urlopen.side_effect = [cashdocs(sold=True), io.BytesIO()]
        delete_modulpos_order.run(order.pk)
        [fiscal] = [call.args[1]['meta']['fiscalInfo'] for call in self.update.delay.call_args_list
                    if 'meta' in call.args[1]]
        return fiscal

    def assertContract(self, fiscal):
        self.assertLessEqual(set(FISCAL_KEYS), set(fiscal))
        for key in FISCAL_KEYS:
            self.assertNotIn(fiscal[key], (None, ''), key)
        try:
            Decimal(str(fiscal['sum']))
        except InvalidOperation:
            self.fail(f'sum {fiscal["sum"]!r} is not a number')
        for operator, _ in PosTerminal.OPERATOR_CHOICES:
            self.assertIsNotNone(PosTerminal.operator_receipt_url(operator, fiscal), operator)

    def test_yookassa(self):
        fiscal = fiscal_info(receipts().items[0])
        self.assertContract(fiscal)
        self.assertIn('registration', fiscal)

    def test_older_yookassa_data_with_a_string_sum(self):
        self.assertContract({**YOOKASSA, 'sum': '701'})

    def test_modulpos(self):
        fiscal = self.modulpos()
        self.assertEqual(fiscal, RECEIPT)
        self.assertContract(fiscal)
        self.assertNotIn('registration', fiscal)


class AdminTests(Base):
    """ The payment column of the admin's order list links to the receipt """

    def column(self, order):
        model_admin = admin.site._registry[Order]
        request = RequestFactory().get('/admin/shop/order/')
        request.user = ShopUser.objects.create(phone='+79160000000', is_staff=True, is_superuser=True)
        # as the list reads it, with the related objects it selects
        queryset = model_admin.get_queryset(request).select_related(*model_admin.list_select_related)
        order = queryset.get(pk=order.pk)  # with its items and the seller's terminals prefetched
        with self.assertNumQueries(0):
            return model_admin.combined_payment(order)

    def test_receipt_icon(self):
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_TAXCOM)
        url = TAXCOM.format(**YOOKASSA).replace('&', '&amp;')
        self.assertIn(f'<a href="{url}" target="_blank"', self.column(self.order()))

    def test_check_mark_without_a_receipt(self):
        html = self.column(self.order({**YOOKASSA, 'registration': 'pending'}))
        self.assertIn('ti-check', html)
        self.assertNotIn('ti-receipt', html)
