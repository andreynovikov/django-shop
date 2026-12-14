"""
Orders on the couriers' ModulPOS terminals: their removal (remove_modulpos_order(), delete_modulpos_order) and the
cleanup_modulpos_orders command for those left there. See settings.py on how to run.
"""
import base64
import io
import json
from decimal import Decimal
from unittest import mock
from urllib.error import HTTPError, URLError

from django.contrib.sites.models import Site
from django.core.management import call_command
from django.test import TestCase

from shop.models import Contractor, Courier, Order, PosTerminal, ShopUser
from shop.tasks.integrations import ModulPOSError, create_modulpos_order, delete_modulpos_order

from .fixtures import add_marketplace_sites, add_product

# The fiscal data of a cash document as ModulPOS gives it (the values are made up): order.meta['fiscalInfo'] keeps it as
# it is, see test_receipt_url.py for what receipt links need of it
RECEIPT = {
    'checkNumber': 12, 'checkType': 'SALE', 'date': '2026-11-30T12:00:00+03:00', 'fnDocMark': 3921617603,
    'fnDocNumber': 2018, 'fnNumber': '7380440903283577', 'kktNumber': '0001234567012345',
    'physicalAddress': 'Москва', 'qr': 't=20261130T1200&s=20500.00&fn=7380440903283577&i=2018&fp=3921617603&n=1',
    'shiftNumber': 34, 'sum': 20500.0,
}


def answer(data):
    return io.BytesIO(json.dumps(data).encode())


def cashdocs(sold=False):
    return answer({'data': [{'fiscalInfo': RECEIPT}] if sold else [], 'total_count': int(sold)})


def error(status, message):
    return HTTPError('https://service.modulpos.ru', status, 'Error', {}, answer({'message': message}))


class Base(TestCase):
    def setUp(self):
        seller = Contractor.objects.create(code='s', name='Продавец', modulkassa_login='login', modulkassa_password='secret')
        self.courier = Courier.objects.create(name='Курьер', pos_terminal=PosTerminal.objects.create(id='t1', seller=seller))
        self.user = ShopUser.objects.create(phone='+79161234567')
        self.update = self.enterContext(mock.patch('shop.tasks.integrations.update_order'))
        self.urlopen = self.enterContext(mock.patch('shop.tasks.integrations.urlopen'))

    def order(self, status=Order.STATUS_DONE, document='doc1', courier=True):
        order = Order.objects.create(user=self.user, site=Site.objects.get_current())
        Order.objects.filter(pk=order.pk).update(status=status, hidden_tracking_number=document,
                                                 courier=self.courier if courier else None)
        return order

    def requests(self):
        return [(call.args[0].get_method(), call.args[0].full_url) for call in self.urlopen.call_args_list]


class TaskTests(Base):
    def test_positions_add_up_to_the_order(self):
        """
        A line whose price doesn't divide evenly by its quantity, a set's part, becomes two positions a kopeck apart, and
        the delivery keeps its kopecks
        """
        add_marketplace_sites()
        order = self.order(status=Order.STATUS_COLLECTED, document='')
        Order.objects.filter(pk=order.pk).update(delivery_price=Decimal('345.50'))
        order.items.create(product=add_product(1, title='Машина'), product_price=600, quantity=2, val_discount=60)
        order.items.create(product=add_product(2, title='Нитки'), product_price=Decimal('333.33'), quantity=3, total=1000)
        self.urlopen.return_value = answer({'id': 'doc2'})
        self.assertEqual(create_modulpos_order.run(order.pk), 'doc2')
        positions = json.loads(self.urlopen.call_args.args[0].data)['inventPositions']
        self.assertEqual([(position['name'], position['quantity'], position['price']) for position in positions],
                         [('Машина', 2, '540.00'), ('Нитки', 2, '333.33'), ('Нитки', 1, '333.34'), ('Доставка', 1, '345.50')])

    def test_order_goes_to_the_terminal_with_the_sellers_credentials(self):
        order = self.order(status=Order.STATUS_COLLECTED, document='')
        self.urlopen.return_value = answer({'id': 'doc2'})
        self.assertEqual(create_modulpos_order.run(order.pk), 'doc2')
        self.assertEqual(self.requests(), [('POST', 'https://service.modulpos.ru/api/v2/retail-point/t1/order')])
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.get_header('Authorization'), 'Basic ' + base64.b64encode(b'login:secret').decode())
        self.assertGreater(self.urlopen.call_args.kwargs['timeout'], 0)
        self.update.delay.assert_called_once_with(order.pk, {'hidden_tracking_number': 'doc2'})

    def test_order_the_terminal_has_already_is_no_problem(self):
        order = self.order(status=Order.STATUS_COLLECTED, document='')
        self.urlopen.side_effect = [error(409, 'object-already-exists')]
        self.assertEqual(create_modulpos_order.run(order.pk), 'object-already-exists')
        self.update.delay.assert_called_once_with(order.pk, {}, append={'manager_comment': 'object-already-exists'})

    def test_order_the_terminal_refuses_is_a_problem_and_tried_again(self):
        order = self.order(status=Order.STATUS_COLLECTED, document='')
        for answered in (error(400, "Validation failed for object='orderDto'. Error count: 1"),
                         HTTPError('https://service.modulpos.ru', 502, 'Bad Gateway', {}, io.BytesIO(b'<html>'))):
            self.update.reset_mock()
            self.urlopen.side_effect = [answered]
            with self.subTest(status=answered.code), self.assertLogs('shop', 'ERROR'), self.assertRaises(ModulPOSError):
                create_modulpos_order.run(order.pk)  # called directly, the retry raises
            message = "Validation failed for object='orderDto'. Error count: 1" if answered.code == 400 else 'Неизвестная ошибка взаимодействия с МодульКасса'
            self.update.delay.assert_called_once_with(order.pk, {'status': Order.STATUS_PROBLEM}, append={'manager_comment': message})

    def test_sale_receipt_is_kept(self):
        order = self.order()
        self.urlopen.side_effect = [cashdocs(sold=True), io.BytesIO()]
        self.assertEqual(delete_modulpos_order.run(order.pk), 'doc1')
        self.assertEqual(self.requests(), [
            ('GET', 'https://service.modulpos.ru/api/v1/retail-point/t1/cashdocs?count=1&q=linkedDocId==doc1'),
            ('DELETE', 'https://service.modulpos.ru/api/v2/retail-point/t1/order/doc1'),
        ])
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.get_header('Authorization'), 'Basic ' + base64.b64encode(b'login:secret').decode())
        self.assertEqual(self.update.delay.call_args_list, [
            mock.call(order.pk, {'meta': {'fiscalInfo': RECEIPT}}),
            mock.call(order.pk, {'hidden_tracking_number': ''}),
        ])

    def test_order_the_terminal_lacks_is_forgotten(self):
        """ It is off the terminal already: no problem to make of it """
        order = self.order()
        self.urlopen.side_effect = [cashdocs(), error(404, 'order-not-found')]
        self.assertEqual(delete_modulpos_order.run(order.pk), 'doc1')
        self.update.delay.assert_called_once_with(order.pk, {'hidden_tracking_number': ''})

    def test_answer_that_is_not_json(self):
        order = self.order()
        self.urlopen.side_effect = [HTTPError('https://service.modulpos.ru', 502, 'Bad Gateway', {}, io.BytesIO(b'<html>'))]
        with self.assertRaises(ModulPOSError):
            delete_modulpos_order.run(order.pk)  # called directly, the retry raises
        self.update.delay.assert_called_once_with(order.pk, {'status': Order.STATUS_PROBLEM},
                                                  append={'manager_comment': 'Неизвестная ошибка взаимодействия с МодульКасса'})


class CleanupTests(Base):
    def setUp(self):
        super().setUp()
        self.left = [self.order(), self.order(status=Order.STATUS_CANCELED), self.order(status=Order.STATUS_PROBLEM)]
        self.order(status=Order.STATUS_SENT)  # still with the courier
        self.order(document='')  # taken off
        self.order(courier=False)

    def run_command(self, *args):
        out = io.StringIO()
        call_command('cleanup_modulpos_orders', *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_lists_without_contacting_modulpos(self):
        out = self.run_command()
        self.assertEqual([int(line.split()[0]) for line in out.splitlines()[:-1]], [order.pk for order in self.left])
        self.assertIn('3 orders', out)
        self.urlopen.assert_not_called()
        self.update.delay.assert_not_called()

    def test_apply(self):
        removed, gone, refused = self.left
        self.urlopen.side_effect = [cashdocs(sold=True), io.BytesIO(),
                                    cashdocs(), error(404, 'order-not-found'),
                                    cashdocs(), error(400, 'access-denied')]
        out = self.run_command('--apply')
        self.assertEqual(self.update.delay.call_args_list, [
            mock.call(removed.pk, {'meta': {'fiscalInfo': RECEIPT}}),
            mock.call(removed.pk, {'hidden_tracking_number': ''}),
            mock.call(gone.pk, {'hidden_tracking_number': ''}),
        ])  # the refused order is left as it is, not made a problem
        self.assertIn(f'{refused.pk} ', out)
        self.assertIn('ModulPOS answered 400 access-denied', out)
        self.assertIn('Taken off the terminals 1, no longer on them 1, failed 1', out)

    def test_stops_when_modulpos_is_unreachable(self):
        self.urlopen.side_effect = URLError('timed out')
        out = self.run_command('--apply')
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertIn('stopped', out)
        self.update.delay.assert_not_called()

    def test_some_orders_first(self):
        self.assertIn('1 orders', self.run_command('--limit', '1'))
        out = self.run_command(str(self.left[2].pk))
        self.assertIn('1 orders', out)
        self.assertTrue(out.startswith(f'{self.left[2].pk} '))
