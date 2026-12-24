"""
The cash on delivery that CDEK pays out: the registries read into CdekPayout, the orders they pay, the managers' alerts,
CDEK's receipts and the admin's list. urlopen is mocked as in test_cdek.py. See settings.py on how to run.
"""
import importlib
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.contrib.admin.models import LogEntry
from django.contrib.admin.sites import site as admin_site
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from django_celery_beat.models import PeriodicTask

from integrations.cdek import client, payouts, tasks
from shop import order_lock
from shop.models import CdekPayout, HealthCheck, Order, PosTerminal, Shipment, ShopUser
from shop.tasks.workflow import update_order

from .test_cdek import NUMBER, OTHER_KEYS, SECOND, SPEC, CdekTestCase, status

REGISTRIES = '/v2/registries'
CHECK = '/v2/check'
OTHER_NUMBER = '1106000002'
REGISTRY = 7012345
OPERATION = 'integrations.cdek.tasks.sync_payouts'


def line(number=NUMBER, paid=4820, **fields):
    """ A registry's line about an order, of which CDEK keeps its fee """
    return {'cdek_number': number, 'payment_sum': paid, 'transfer_sum': paid - 144.6, 'total_sum_without_agent': paid,
            'agent_commission_sum': 144.6, 'basis_type': 'ORDER', **fields}


def registry(*lines, **fields):
    return {'registry_number': REGISTRY, 'payment_date': '2026-12-22', 'sum': 4675.4, 'payment_order_number': '8891',
            'date_created': '2026-12-21T09:00:00+0000', 'orders': list(lines), **fields}


def receipt(kind='CASH_RECEIPT_IN', day=20, mark=3141592653, sums=(4000, 820)):
    return {'order_uuid': str(uuid4()), 'cdek_number': int(NUMBER), 'date': f'2026-12-{day}T12:30:00+0000',
            'fiscal_storage_number': '7380440700000001', 'document_number': '1234', 'fiscal_sign': mark, 'type': kind,
            'payment_info': [{'sum': paid, 'type': 'CARD'} for paid in sums], 'shift_no': 12}


class PayoutTestCase(CdekTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def order(self, **fields):
        return super().order(**{'payment': Order.PAYMENT_COD, 'delivery_price': 4820, 'status': Order.STATUS_DONE, **fields})

    def payout(self, order=None, **fields):
        return CdekPayout.objects.create(**{
            'account': self.account, 'order': order, 'cdek_number': NUMBER, 'registry_number': REGISTRY,
            'payment_date': self.today, 'payment_sum': 4820, 'transfer_sum': 4675, **fields})


@patch.object(tasks, 'PAYOUT_DAYS', 1)
class ReadTests(PayoutTestCase):
    """ tasks.sync_payouts(): the registries of the latest days, and the orders of their lines """

    def setUp(self):
        super().setUp()
        self.record = self.enterContext(patch.object(tasks.record_payout, 'delay'))

    def expect_registries(self, *registries, day=None, **fields):
        reply = {'registries': list(registries)} if registries else {}  # as CDEK answers for a day without any
        self.cdek.expect(SPEC, REGISTRIES, 'GET', reply, query={'date': [(day or self.today).isoformat()]}, **fields)

    def test_a_line_becomes_a_payout_of_the_order_with_its_shipment(self):
        order = self.order(delivery_tracking_number='')
        self.shipment(order)
        self.expect_token()
        self.expect_registries(registry(line()))
        self.assertEqual(tasks.sync_payouts.run(), 1)
        payout = CdekPayout.objects.get()
        self.assertEqual(
            (payout.account, payout.order, payout.cdek_number, payout.registry_number, payout.payment_date, payout.payment_order_number,
             payout.payment_sum, payout.transfer_sum, payout.applied),
            (self.account, order, NUMBER, REGISTRY, date(2026, 12, 22), '8891', Decimal('4820.00'), Decimal('4675.40'), None))
        self.record.assert_called_once_with(payout.pk)
        self.assertEqual(HealthCheck.objects.get(operation=OPERATION).failures, 0)

    def test_reads_each_of_the_latest_days_and_keeps_a_payout_once(self):
        self.order()
        self.expect_token()
        with patch.object(tasks, 'PAYOUT_DAYS', 3):
            for run in range(2):
                self.expect_registries()
                self.expect_registries(registry(line()), day=self.today - timedelta(days=1))
                self.expect_registries(day=self.today - timedelta(days=2))
                tasks.sync_payouts.run()
        payout = CdekPayout.objects.get()
        self.assertEqual(self.record.call_count, 2)  # it isn't applied yet
        CdekPayout.objects.update(applied=timezone.now())
        self.expect_registries(registry(line()))
        self.assertEqual(tasks.sync_payouts.run(), 0)
        self.assertEqual(CdekPayout.objects.get().pk, payout.pk)

    def test_an_order_without_a_shipment_is_found_by_its_tracking_code(self):
        order = self.order(delivery=Order.DELIVERY_TRANSPORT)
        self.payout()
        self.assertEqual(tasks.queue_payouts(), 1)
        self.assertEqual(CdekPayout.objects.get().order, order)

    def test_the_payout_of_no_order_waits_for_one(self):
        other = self.other_account()
        for order in (
            {'seller': other.seller},  # paid out to another seller
            {'delivery': Order.DELIVERY_POST},
            {'delivery_tracking_number': OTHER_NUMBER},
        ):
            self.order(**order)
        self.shipment(self.order(delivery_tracking_number=''), state=Shipment.STATE_CANCELLED)
        self.shipment(self.order(delivery_tracking_number=''), account=other, uuid=SECOND)
        payout = self.payout()
        self.assertEqual(tasks.queue_payouts(), 0)
        self.record.assert_not_called()
        late = self.order()  # its number is typed after the payout
        self.assertEqual(tasks.queue_payouts(), 1)
        payout.refresh_from_db()
        self.assertEqual(payout.order, late)

    def test_the_order_of_a_number_that_several_have(self):
        prepaid = self.order(payment=Order.PAYMENT_CARD, paid=True)
        payout = self.payout()
        self.assertEqual(payouts.payout_order(payout), prepaid.pk)
        shipment = self.shipment(prepaid)
        paid_on_delivery = self.order()  # sent in the same parcel
        self.assertEqual(payouts.payout_order(payout), paid_on_delivery.pk)
        mistaken = self.order()
        self.assertIsNone(payouts.payout_order(payout))
        Shipment.objects.filter(pk=shipment.pk).update(order=mistaken)  # CDEK's order is known to be of this one
        self.assertEqual(payouts.payout_order(payout), mistaken.pk)

    def test_an_old_payout_waits_no_more(self):
        self.order()
        self.payout(payment_date=self.today - tasks.PAYOUT_WAITS - timedelta(days=1))
        self.assertEqual(tasks.queue_payouts(), 0)

    def test_the_lines_of_a_registry(self):
        paid = registry(
            line(paid=3000.1), line(OTHER_NUMBER, 0), line(paid=1819.9),
            line('SAS-1', 100, basis_type='SAS'),  # the services of CDEK's warehouse
        )
        del paid['payment_date'], paid['payment_order_number']
        found = payouts.registry_payouts(self.account, paid, date(2026, 12, 21))
        self.assertEqual([(payout.cdek_number, payout.payment_sum, payout.payment_date, payout.payment_order_number) for payout in found],
                         [(NUMBER, Decimal('4820.00'), date(2026, 12, 21), ''), (OTHER_NUMBER, Decimal('0.00'), date(2026, 12, 21), '')])

    def test_what_cdek_refuses_holds_up_nothing_else(self):
        self.order()
        other = self.other_account()  # whose keys CDEK refuses, for all of its days
        self.expect_token()
        with patch.object(tasks, 'PAYOUT_DAYS', 2):
            self.cdek.expect(SPEC, REGISTRIES, 'GET', {'errors': [{'code': 'v2_internal_error', 'message': 'Неверная дата'}]},
                             query={'date': [self.today.isoformat()]}, status=400)
            self.expect_registries(registry(line()), day=self.today - timedelta(days=1))
            self.expect_token(keys=OTHER_KEYS, status=401)
            with self.assertLogs('cdek', 'WARNING'), self.assertRaisesMessage(client.CdekError, 'Неверная дата'):
                tasks.sync_payouts.run()
        self.assertEqual(self.record.call_count, 1)
        self.assertFalse(other.payouts.exists())
        self.assertEqual(HealthCheck.objects.get(operation=OPERATION).failures, 1)

    def test_a_reply_that_makes_no_sense_is_the_exchanges_failure(self):
        for reply in ([], ['x'], {'registries': [{'registry_number': 1, 'orders': [{'cdek_number': NUMBER}]}]}, {'registries': ['x']},
                      {'registries': [registry(line(payment_sum='много'))]}, {'errors': [{'code': 'x', 'message': 'Сбой'}]}):
            with self.subTest(reply=reply), patch.object(payouts, 'request', return_value=reply), self.assertRaises(client.CdekError):
                payouts.read_payouts(self.account, self.today)
        self.assertFalse(CdekPayout.objects.exists())


class RecordTests(PayoutTestCase):
    """ tasks.record_payout(): what a payout changes in its order """

    def setUp(self):
        super().setUp()
        self.fetch = self.enterContext(patch.object(tasks.fetch_receipt, 'delay_on_commit'))

    def record(self, order, **fields):
        payout = self.payout(order, **fields)
        tasks.record_payout.run(payout.pk)
        order.refresh_from_db()
        payout.refresh_from_db()
        self.assertIsNotNone(payout.applied)
        return payout

    def test_the_order_is_paid_by_what_the_customer_paid(self):
        order = self.order()
        payout = self.record(order)
        self.assertEqual((order.paid, order.alert, order.status), (True, '', Order.STATUS_FINISHED))
        self.assertEqual(LogEntry.objects.get(object_id=str(order.pk)).user.phone, '000')
        self.fetch.assert_called_once_with(payout.pk)
        self.assertIsNone(tasks.record_payout.run(payout.pk))  # once
        self.fetch.assert_called_once()

    def test_finishes_an_order_in_work_and_leaves_the_others_to_staff(self):
        for status_before, status_after in (
            (Order.STATUS_SENT, Order.STATUS_FINISHED), (Order.STATUS_DELIVERED_STORE, Order.STATUS_FINISHED),
            (Order.STATUS_FINISHED, Order.STATUS_FINISHED), (Order.STATUS_RETURNING, Order.STATUS_RETURNING),
            (Order.STATUS_UNCLAIMED, Order.STATUS_UNCLAIMED), (Order.STATUS_PROBLEM, Order.STATUS_PROBLEM),
        ):
            with self.subTest(status=status_before):
                order = self.order(status=status_before)
                self.record(order, registry_number=status_before)
                self.assertEqual((order.paid, order.status), (True, status_after))

    def test_a_difference_under_a_rouble_is_rounding(self):
        order = self.order(delivery_price=Decimal('4819.60'))
        self.record(order)
        self.assertEqual((order.paid, order.alert), (True, ''))

    def test_another_sum_is_the_managers_to_decide(self):
        order = self.order(alert='Перезвонить')
        self.record(order, payment_sum=Decimal('4500.50'))
        self.assertEqual((order.paid, order.status), (False, Order.STATUS_DONE))
        self.assertEqual(order.alert, 'СДЭК: покупатель заплатил 4500.5 ₽, а заказ стоит 4820 ₽\nПерезвонить')
        self.fetch.assert_not_called()
        # the rest comes with another registry
        self.record(order, registry_number=REGISTRY + 1, payment_sum=Decimal('319.50'))
        self.assertTrue(order.paid)

    def test_an_order_marked_paid_by_hand_stays_so(self):
        order = self.order(paid=True, status=Order.STATUS_FINISHED)
        payout = self.record(order)
        self.assertEqual((order.paid, order.alert), (True, ''))
        self.assertFalse(LogEntry.objects.exists())
        self.fetch.assert_called_once_with(payout.pk)
        short = self.order(paid=True, delivery_tracking_number=OTHER_NUMBER)
        self.record(short, cdek_number=OTHER_NUMBER, payment_sum=4000)
        self.assertEqual((short.paid, short.alert), (True, 'СДЭК: покупатель заплатил 4000 ₽, а заказ стоит 4820 ₽'))

    def test_an_order_paid_online_too_gets_an_alert(self):
        order = self.order(payment=Order.PAYMENT_CARD, paid=True)
        self.record(order)
        self.assertEqual(order.alert, payouts.PAID_TWICE_ALERT)
        self.fetch.assert_not_called()

    def test_money_for_a_canceled_order(self):
        order = self.order(status=Order.STATUS_CANCELED)
        self.record(order)
        self.assertEqual((order.paid, order.status, order.alert), (True, Order.STATUS_CANCELED, payouts.CANCELED_ALERT))

    def test_a_line_without_money_changes_nothing(self):
        order = self.order(status=Order.STATUS_UNCLAIMED)
        self.record(order, payment_sum=0, transfer_sum=0)
        self.assertEqual((order.paid, order.alert), (False, ''))
        self.assertFalse(LogEntry.objects.exists())

    def test_waits_while_a_page_holds_the_order(self):
        order = self.order()
        payout = self.payout(order)
        manager = ShopUser.objects.create(phone='+79160000001', is_staff=True)
        token = order_lock.new_token()
        order_lock.acquire(order.pk, manager, token)
        with patch.object(tasks.record_payout, 'retry', side_effect=RuntimeError('retried')) as retry, self.assertRaisesMessage(RuntimeError, 'retried'):
            tasks.record_payout.run(payout.pk)
        retry.assert_called_once_with(countdown=600)
        order.refresh_from_db()
        payout.refresh_from_db()
        self.assertEqual((order.paid, payout.applied), (False, None))
        order_lock.release(order.pk, token)
        tasks.record_payout.run(payout.pk)
        order.refresh_from_db()
        self.assertTrue(order.paid)

    def test_a_payout_without_an_order_or_deleted_is_left(self):
        self.assertIsNone(tasks.record_payout.run(self.payout().pk))
        self.assertIsNone(tasks.record_payout.run(0))


class ReceiptTests(PayoutTestCase):
    """ tasks.fetch_receipt(): the receipt that CDEK gave the customer """

    def setUp(self):
        super().setUp()
        self.update = self.enterContext(patch.object(update_order, 'delay', side_effect=lambda pk, data: update_order.run(pk, data)))
        self.paid = self.order(paid=True, meta={'source': 'site'})
        self.pending = self.payout(self.paid)

    def fetch(self, reply, status=200):
        self.expect_token()
        self.cdek.expect(SPEC, CHECK, 'GET', reply, query={'cdek_number': [NUMBER]}, status=status)
        return tasks.fetch_receipt.run(self.pending.pk)

    def test_the_latest_receipt_is_kept_without_a_link(self):
        refund = receipt('CASH_RECEIPT_REFUND', day=22, mark=3)
        PosTerminal.objects.create(id='online', seller=self.seller, fiscal_operator=PosTerminal.OPERATOR_1OFD)
        self.assertEqual(self.fetch({'check_info': [receipt(day=19, mark=1), receipt(), refund]}), '1234')
        self.paid.refresh_from_db()
        self.assertEqual(self.paid.meta, {'source': 'site', 'fiscalInfo': {
            'issuer': 'cdek', 'fnNumber': '7380440700000001', 'date': '2026-12-20T12:30:00+0000', 'checkType': 'CASH_RECEIPT_IN',
            'fnDocMark': 3141592653, 'sum': '4820.00', 'fnDocNumber': '1234'}})
        # it isn't at the operator of the seller's terminals
        self.assertIsNone(PosTerminal.order_receipt_url(self.paid))
        self.assertIsNotNone(PosTerminal.order_receipt_url(self.paid, {**self.paid.meta['fiscalInfo'], 'issuer': None}))
        self.assertIsNone(tasks.fetch_receipt.run(self.pending.pk))  # it has one
        self.update.assert_called_once()

    def test_no_receipt(self):
        self.assertIsNone(self.fetch({}))
        unknown = {'errors': [{'code': 'v2_order_not_found', 'message': 'Order not found by cdek_number'}]}
        with self.assertLogs('cdek', 'WARNING'):
            self.cdek.expect(SPEC, CHECK, 'GET', unknown, query={'cdek_number': [NUMBER]}, status=400)
            self.assertIsNone(tasks.fetch_receipt.run(self.pending.pk))
        self.update.assert_not_called()
        self.assertEqual(HealthCheck.objects.get(operation='integrations.cdek.tasks.fetch_receipt').failures, 0)

    def test_only_for_an_order_paid_on_delivery(self):
        for fields in ({'paid': False}, {'payment': Order.PAYMENT_CARD}, {'meta': {'fiscalInfo': {'sum': 1}}}):
            with self.subTest(fields=fields):
                Order.objects.filter(pk=self.paid.pk).update(**{'paid': True, 'payment': Order.PAYMENT_COD, 'meta': None, **fields})
                self.assertIsNone(tasks.fetch_receipt.run(self.pending.pk))


class FlowTests(PayoutTestCase):
    def test_the_registry_pays_the_order_not_the_handover(self):
        """ DELIVERED leaves the order unpaid, the registry pays it, and the receipt follows """
        order = self.order(status=Order.STATUS_DELIVERED)
        shipment = self.shipment(order, status='ACCEPTED_AT_PICK_UP_POINT')
        with patch('integrations.cdek.tasks.request') as asked:
            asked.return_value = {'entity': {'uuid': str(shipment.uuid), 'cdek_number': NUMBER, 'statuses': [status('DELIVERED', 20)]}}
            tasks.sync_shipment.run(shipment.pk)
        order.refresh_from_db()
        self.assertEqual((order.status, order.paid), (Order.STATUS_DONE, False))
        self.expect_token()
        self.cdek.expect(SPEC, REGISTRIES, 'GET', {'registries': [registry(line())]}, query={'date': [self.today.isoformat()]})
        self.cdek.expect(SPEC, CHECK, 'GET', {'check_info': [receipt()]}, query={'cdek_number': [NUMBER]})
        with (patch.object(tasks, 'PAYOUT_DAYS', 1), patch.object(tasks.record_payout, 'delay', side_effect=tasks.record_payout.run),
              patch.object(tasks.fetch_receipt, 'delay', side_effect=tasks.fetch_receipt.run),
              patch.object(update_order, 'delay', side_effect=lambda pk, data: update_order.run(pk, data)),
              self.captureOnCommitCallbacks(execute=True)):
            tasks.sync_payouts.run()
        order.refresh_from_db()
        self.assertEqual((order.paid, order.status, order.meta['fiscalInfo']['fnDocNumber']), (True, Order.STATUS_FINISHED, '1234'))


@override_settings(ROOT_URLCONF='tests.test_order_admin')  # the admin's URLs
class AdminTests(PayoutTestCase):
    def setUp(self):
        super().setUp()
        self.staff = ShopUser.objects.create(phone='+79160000000', is_staff=True, is_superuser=True)
        self.staff.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        self.model_admin = admin_site._registry[CdekPayout]

    def changelist(self, **query):
        request = RequestFactory().get('/admin/shop/cdekpayout/', query)
        request.user = self.staff
        return self.model_admin.changelist_view(request)

    def test_lists_the_payouts_with_their_orders_read_only(self):
        order = self.order(paid=True)
        self.payout(order)
        self.payout(cdek_number=OTHER_NUMBER)
        content = self.changelist().render().content.decode()
        self.assertIn(f'/admin/shop/order/{order.pk}/change/', content)
        self.assertIn(OTHER_NUMBER, content)
        [unmatched] = self.changelist(order__isempty='1').context_data['cl'].queryset
        self.assertEqual(unmatched.cdek_number, OTHER_NUMBER)
        for term in (NUMBER, order.pk):
            self.assertEqual([payout.order for payout in self.changelist(q=term).context_data['cl'].queryset], [order])
        request = RequestFactory().get('/')
        request.user = self.staff
        for allowed in (self.model_admin.has_add_permission, self.model_admin.has_change_permission, self.model_admin.has_delete_permission):
            self.assertFalse(allowed(request))
        self.assertTrue(self.model_admin.has_view_permission(request))
        self.assertEqual(self.model_admin.change_view(request, str(order.cdek_payouts.get().pk)).render().status_code, 200)


class ScheduleMigrationTests(TestCase):
    def test_schedules_the_reading_once_and_takes_it_back(self):
        migration = importlib.import_module('shop.migrations.0315_cdek_payouts')
        scheduled = PeriodicTask.objects.filter(task=migration.TASK)
        self.assertEqual(scheduled.count(), 1)  # by the migration
        self.assertEqual(migration.TASK, tasks.sync_payouts.name)
        migration.unschedule(apps, None)
        self.assertFalse(scheduled.exists())
        migration.schedule(apps, None)
        migration.schedule(apps, None)
        [task] = scheduled
        self.assertEqual((task.interval.every, task.interval.period), (6, 'hours'))
