"""
Posts to the staff channel in Telegram: the client, the new-order notice and the 1C import's notices; and Grafana's
alerts to the alerts channel. Nothing reaches Telegram, requests.post is mocked. See settings.py on how to run.
"""
import json
import os
import tempfile
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import requests
from celery import states
from celery.app.trace import trace_task
from kombu.exceptions import OperationalError

from django.contrib.sites.models import Site
from django.db import DatabaseError
from django.db.backends.utils import CursorWrapper
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from sewingworld.celery import app
from sewingworld.telegram import MAX_LENGTH, TelegramError, send_html, send_message
from shop import health
from shop.models import HealthCheck, ImportRun, Order, ShopUser, Stock, Supplier
from shop.tasks import stocks
from shop.tasks.admin import notify_alerts, notify_manager_telegram, notify_staff

from .fixtures import add_marketplace_sites, add_product, mock_constance

TOKEN = '123456:secret-token'


def answer(status=200, **json):
    response = mock.Mock(status_code=status)
    response.json.return_value = json
    return response


@override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_STAFF_CHAT='-1001')
class SendMessageTests(SimpleTestCase):
    def test_posts_the_text_to_the_staff_channel(self):
        with mock.patch('requests.post', return_value=answer(ok=True, result={'message_id': 7})) as post:
            self.assertEqual(send_message('Новый заказ'), {'message_id': 7})
        post.assert_called_once_with(
            f'https://api.telegram.org/bot{TOKEN}/sendMessage',
            json={'chat_id': '-1001', 'text': 'Новый заказ', 'link_preview_options': {'is_disabled': True}},
            timeout=30,
        )

    def test_long_text_is_cut_to_telegrams_length(self):
        with mock.patch('requests.post', return_value=answer(ok=True, result={})) as post:
            send_message('я' * (MAX_LENGTH + 10))
        text = post.call_args.kwargs['json']['text']
        self.assertEqual(len(text), MAX_LENGTH)
        self.assertTrue(text.endswith('…'))

    @override_settings(TELEGRAM_BOT_TOKEN='')
    def test_nothing_is_posted_without_a_token(self):
        with mock.patch('requests.post') as post:
            self.assertIsNone(send_message('Новый заказ'))
        post.assert_not_called()

    def test_refusal_raises_with_telegrams_description(self):
        with mock.patch('requests.post', return_value=answer(400, ok=False, description='Bad Request: chat not found')):
            with self.assertRaisesMessage(TelegramError, 'Bad Request: chat not found') as raised:
                send_message('Новый заказ')
        self.assertIsNone(raised.exception.retry_after)

    def test_rate_limit_tells_when_to_retry(self):
        limited = answer(429, ok=False, description='Too Many Requests', parameters={'retry_after': 15})
        with mock.patch('requests.post', return_value=limited):
            with self.assertRaises(TelegramError) as raised:
                send_message('Новый заказ')
        self.assertEqual(raised.exception.retry_after, 15)

    def test_connection_error_does_not_reveal_the_token(self):
        error = requests.ConnectionError(f'Max retries exceeded with url: /bot{TOKEN}/sendMessage')
        with mock.patch('requests.post', side_effect=error):
            with self.assertRaises(TelegramError) as raised:
                send_message('Новый заказ')
        self.assertNotIn(TOKEN, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)


@override_settings(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_STAFF_CHAT='-1001')
class SendHtmlTests(SimpleTestCase):
    def test_posts_as_html(self):
        with mock.patch('requests.post', return_value=answer(ok=True, result={})) as post:
            send_html('<b>Django down</b>', '-1002')
        self.assertEqual(post.call_args.kwargs['json']['parse_mode'], 'HTML')
        self.assertEqual(post.call_args.kwargs['json']['chat_id'], '-1002')

    def test_html_telegram_cannot_parse_goes_as_plain_text(self):
        refused = answer(400, ok=False, description="Bad Request: can't parse entities: Unsupported start tag")
        with mock.patch('requests.post', side_effect=[refused, answer(ok=True, result={})]) as post, \
                self.assertLogs('shop', 'WARNING'):
            send_html('<b>Memory</b> is filling up (< 10% left) &amp; <code>host</code>', '-1002')
        plain = post.call_args.kwargs['json']
        self.assertNotIn('parse_mode', plain)
        self.assertEqual(plain['text'], 'Memory is filling up (< 10% left) & host')

    def test_other_failures_raise(self):
        for refused in (answer(400, ok=False, description='Bad Request: chat not found'),
                        answer(502, ok=False, description="Bad Gateway: can't parse entities")):
            with self.subTest(refused.status_code), mock.patch('requests.post', return_value=refused) as post:
                with self.assertRaises(TelegramError):
                    send_html('<b>Django down</b>')
                post.assert_called_once()


class NotifyStaffTests(SimpleTestCase):
    def post(self, error, retries=0, expires=None):
        """ Runs notify_staff as its retries'th retry with the post failing, returns the countdown of the retry """
        notify_staff.push_request(retries=retries, expires=expires)
        self.addCleanup(notify_staff.pop_request)
        with mock.patch('shop.tasks.admin.send_message', side_effect=error), \
                mock.patch.object(notify_staff, 'retry', side_effect=RuntimeError) as retry:
            with self.assertRaises(RuntimeError):
                notify_staff.run('Импорт')
        return retry.call_args.kwargs

    def test_rate_limit_retries_as_late_as_telegram_asks(self):
        self.assertEqual(self.post(TelegramError('Too Many Requests', 15))['countdown'], 15)

    def test_failures_are_retried_with_growing_intervals_up_to_half_an_hour(self):
        error = TelegramError('Telegram: ConnectionError')
        self.assertEqual([self.post(error, retries)['countdown'] for retries in (0, 1, 2, 3, 4, 5, 6, 100)],
                         [60, 120, 240, 480, 960, 1800, 1800, 1800])

    def test_notices_expire_in_two_days_and_are_retried_without_a_count(self):
        for task in (notify_staff, notify_manager_telegram):
            with self.subTest(task.name), mock.patch.object(task.app, 'send_task') as send_task:
                task.delay(1)
                self.assertEqual(send_task.call_args.kwargs['expires'], 2 * 24 * 3600)
                self.assertIsNone(task.max_retries)

    def test_retry_keeps_the_expiry_of_the_notice(self):
        expires = timezone.now() + timedelta(hours=5)
        self.assertEqual(self.post(TelegramError('Bad Gateway'), 3, expires.isoformat())['expires'], expires)

    def test_notice_queued_without_an_expiry_gets_one_on_its_retry(self):
        expires = self.post(TelegramError('Bad Gateway'))['expires']
        self.assertAlmostEqual(expires, timezone.now() + timedelta(days=2), delta=timedelta(minutes=1))

    def test_outdated_notice_fails_instead_of_a_retry_after_its_expiry(self):
        expires = (timezone.now() + timedelta(minutes=10)).isoformat()
        for error in (TelegramError('Bad Gateway'), TelegramError('Too Many Requests', 900)):
            with self.subTest(error.retry_after):
                notify_staff.push_request(retries=5, expires=expires)
                self.addCleanup(notify_staff.pop_request)
                with mock.patch('shop.tasks.admin.send_message', side_effect=error), \
                        mock.patch.object(notify_staff, 'retry') as retry:
                    with self.assertRaises(TelegramError):
                        notify_staff.run('Импорт')
                retry.assert_not_called()
        self.assertEqual(self.post(TelegramError('Too Many Requests', 60), 5, expires)['countdown'], 60)


@override_settings(TELEGRAM_ALERTS_CHAT='-1002', GRAFANA_WEBHOOK_TOKEN='grafana-token')
class GrafanaWebhookTests(TestCase):
    URL = '/integrations/grafana/'
    PAYLOAD = {'status': 'firing', 'title': '[FIRING:1] HostOutOfDiskSpace',
               'message': '**Firing**\n\nValue: A=12\nLabels:\n - alertname = HostOutOfDiskSpace\n',
               'alerts': [{'status': 'firing', 'labels': {'alertname': 'HostOutOfDiskSpace'}}]}

    def post(self, payload=None, authorization='Bearer grafana-token', **kwargs):
        headers = {'HTTP_AUTHORIZATION': authorization} if authorization is not None else {}
        body = payload if isinstance(payload, str) else json.dumps(payload or self.PAYLOAD)
        return self.client.post(self.URL, body, content_type='application/json', **headers, **kwargs)

    def test_message_is_queued_for_the_alerts_channel(self):
        with mock.patch.object(notify_alerts, 'delay') as delay:
            self.assertEqual(self.post().status_code, 204)
        text, received = delay.call_args.args
        self.assertEqual(text, '**Firing**\n\nValue: A=12\nLabels:\n - alertname = HostOutOfDiskSpace')
        self.assertAlmostEqual(datetime.fromisoformat(received), timezone.now(), delta=timedelta(minutes=1))

    def test_title_or_the_payload_itself_without_a_message(self):
        with mock.patch.object(notify_alerts, 'delay') as delay:
            self.post({**self.PAYLOAD, 'message': ''})
            self.post({'custom': 'тревога'})
        self.assertEqual([call.args[0] for call in delay.call_args_list],
                         ['[FIRING:1] HostOutOfDiskSpace', '{\n "custom": "тревога"\n}'])

    def test_wrong_missing_or_unset_token_is_refused(self):
        with mock.patch.object(notify_alerts, 'delay') as delay:
            for authorization in ('Bearer other', 'grafana-token', '', None):
                with self.subTest(authorization):
                    self.assertEqual(self.post(authorization=authorization).status_code, 403)
            with override_settings(GRAFANA_WEBHOOK_TOKEN=''):
                self.assertEqual(self.post(authorization='Bearer ').status_code, 403)
        delay.assert_not_called()

    def test_only_post(self):
        self.assertEqual(self.client.get(self.URL, HTTP_AUTHORIZATION='Bearer grafana-token').status_code, 405)

    def test_not_json_is_a_bad_request(self):
        with mock.patch.object(notify_alerts, 'delay') as delay:
            self.assertEqual(self.post('{not json').status_code, 400)
        delay.assert_not_called()

    def test_grafana_tries_again_when_the_alert_cannot_be_queued(self):
        with mock.patch.object(notify_alerts, 'delay', side_effect=OperationalError('Connection refused')), \
                self.assertLogs('shop', 'ERROR'):
            self.assertEqual(self.post().status_code, 503)
        with override_settings(TELEGRAM_ALERTS_CHAT=''), mock.patch.object(notify_alerts, 'delay') as delay:
            self.assertEqual(self.post().status_code, 503)
        delay.assert_not_called()


@override_settings(TELEGRAM_ALERTS_CHAT='-1002')
class NotifyAlertsTests(SimpleTestCase):
    def run_task(self, received=None, error=None):
        notify_alerts.push_request(retries=0, expires=None)
        self.addCleanup(notify_alerts.pop_request)
        with mock.patch('shop.tasks.admin.send_html', side_effect=error) as send:
            notify_alerts.run('Firing', received)
        return send.call_args.args

    def test_posts_to_the_alerts_channel(self):
        self.assertEqual(self.run_task(timezone.now().isoformat()), ('Firing', '-1002'))
        self.assertEqual(self.run_task(), ('Firing', '-1002'))

    @override_settings(TELEGRAM_ALERTS_CHAT='', TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_STAFF_CHAT='-1001')
    def test_unset_channel_is_not_the_staff_one(self):
        with mock.patch('requests.post') as post, self.assertLogs('shop', 'INFO'):
            self.assertIsNone(notify_alerts.run('Firing'))
        post.assert_not_called()

    def test_late_alert_says_when_it_came(self):
        received = timezone.now() - timedelta(minutes=30)
        text = self.run_task(received.isoformat())[0]
        self.assertEqual(text, f'Получено от Grafana {timezone.localtime(received):%d.%m %H:%M}\n\nFiring')

    def test_alerts_expire_in_six_hours_and_retries_keep_it(self):
        with mock.patch.object(notify_alerts.app, 'send_task') as send_task:
            notify_alerts.delay('Firing')
        self.assertEqual(send_task.call_args.kwargs['expires'], 6 * 3600)
        self.assertIsNone(notify_alerts.max_retries)
        with mock.patch.object(notify_alerts, 'retry', side_effect=RuntimeError) as retry:
            with self.assertRaises(RuntimeError):
                self.run_task(error=TelegramError('Bad Gateway'))
        self.assertEqual(retry.call_args.kwargs['countdown'], 60)
        self.assertAlmostEqual(retry.call_args.kwargs['expires'], timezone.now() + timedelta(hours=6),
                               delta=timedelta(minutes=1))

    def test_alert_is_posted_while_the_database_is_down(self):
        # As a worker runs it, which records the other tasks' start in the database before their body, and reports
        # the failure to record its success as an error outside the body
        self.addCleanup(setattr, notify_alerts, '__trace__', None)
        with mock.patch.object(notify_alerts.backend, 'store_result', side_effect=DatabaseError('down')) as store, \
                mock.patch('shop.tasks.admin.send_html') as send, \
                mock.patch('celery.app.trace.logger'), self.assertWarns(RuntimeWarning):
            trace_task(notify_alerts, 'alert-id', ('Firing',), {}, {'delivery_info': {}, 'hostname': 'test'},
                       app=app, eager=False)
        self.assertEqual(send.call_args.args, ('Firing', '-1002'))
        self.assertNotIn(states.STARTED, [call.args[2] for call in store.call_args_list])


class OrderNoticeTests(TestCase):
    def setUp(self):
        add_marketplace_sites()  # saving a product put in an order looks them up
        self.user = ShopUser.objects.create(phone='+79161234567', email='buyer@shop.test')
        self.main_site = Site.objects.get_current()

    def order(self, site):
        order = Order.objects.create(user=self.user, site=site, name='Покупатель', phone='+79161234567',
                                     email='buyer@shop.test', delivery_price=300)
        order.items.create(product=add_product(1), product_price=1000, quantity=2)
        return order

    def text(self, order):
        with mock.patch('shop.tasks.admin.get_default_site', return_value=self.main_site), \
                mock.patch('shop.tasks.admin.send_message') as send:
            notify_manager_telegram.run(order.id)
        return send.call_args.args[0]

    def test_new_express_order_is_posted_after_the_commit_at_once(self):
        with mock.patch.object(notify_manager_telegram, 'apply_async') as apply_async, \
                mock.patch('shop.signals.notify_manager.apply_async'):
            with self.captureOnCommitCallbacks(execute=True):
                Order.objects.create(user=self.user, site=self.main_site)  # not express: by mail alone
                order = Order.objects.create(user=self.user, site=self.main_site, delivery=Order.DELIVERY_EXPRESS)
                apply_async.assert_not_called()
        apply_async.assert_called_once()
        self.assertEqual(apply_async.call_args.args[0], (order.id,))
        self.assertIsNone(apply_async.call_args.kwargs.get('countdown'))  # unlike the mail, it waits for no details

    def test_notice_is_short_without_the_customer(self):
        order = self.order(self.main_site)
        self.assertEqual(order.total, Decimal('2300'))
        self.assertEqual(self.text(order), f'Новый заказ №{order.id}\nСумма: 2300.00 руб.\n'
                                           f'https://admin.sewing-world.ru/admin/shop/order/{order.id}/change/')

    def test_other_site_is_named(self):
        site = Site.objects.create(domain='janome.club', name='Janome')
        text = self.text(self.order(site))
        self.assertIn('(janome.club)', text.splitlines()[0])
        for customer in ('Покупатель', '+79161234567', 'buyer@shop.test'):
            self.assertNotIn(customer, text)


class ImportNoticeTests(TestCase):
    def setUp(self):
        mock_constance(self)
        patcher = mock.patch.object(notify_staff, 'delay')
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)
        self.announced = self.enterContext(mock.patch('shop.tasks.stocks.publish_status'))

    def posts(self):
        return [call.args[0] for call in self.delay.call_args_list]

    def test_start_is_posted(self):
        with mock.patch('shop.tasks.stocks._import1c', return_value='27.11.2026 10:00:00') as import1c:
            self.assertEqual(stocks.import1c.run('stock.csv'), '27.11.2026 10:00:00')
        self.assertEqual(self.posts(), ['Импорт 1С из stock.csv начат'])
        self.assertEqual(import1c.call_args.args[1], ImportRun.objects.get())

    def test_failure_is_posted_and_fails_the_run(self):
        with mock.patch('shop.tasks.stocks._import1c', side_effect=ValueError('bad line')):
            with self.assertRaisesMessage(ValueError, 'bad line'):
                stocks.import1c.run('stock.csv')
        self.assertEqual(self.posts(), ['Импорт 1С из stock.csv начат',
                                        'Импорт 1С из stock.csv прерван: ValueError: bad line'])
        run = ImportRun.objects.get()
        self.assertEqual((run.stage, run.active, run.error), (ImportRun.FAILED, None, 'ValueError: bad line'))
        self.assertIsNone(ImportRun.running())
        self.assertEqual(HealthCheck.objects.get(operation=health.IMPORT).error, 'ValueError: bad line')
        self.assertEqual(self.announced.call_args.kwargs['stage'], ImportRun.FAILED)

    def test_nothing_runs_while_another_import_runs(self):
        ImportRun.objects.create(file='other.csv', active=True)
        with mock.patch('shop.tasks.stocks._import1c') as import1c:
            self.assertIsNone(stocks.import1c.run('stock.csv'))
        import1c.assert_not_called()
        self.assertEqual(self.posts(), [])

    def test_a_run_whose_worker_died_is_taken_over(self):
        dead = ImportRun.objects.create(file='stock.csv', active=True,
                                        started_at=timezone.now() - ImportRun.STALE - timedelta(minutes=1))
        self.assertIsNone(ImportRun.running())  # products can be saved again
        self.assertEqual(ImportRun.status()['stage'], ImportRun.FAILED)
        with mock.patch('shop.tasks.stocks._import1c', return_value=None):
            stocks.import1c.run('stock.csv')
        dead.refresh_from_db()
        self.assertEqual((dead.stage, dead.active), (ImportRun.FAILED, None))
        self.assertIn('обработчик Celery остановлен', dead.error)

    def worker_ready(self, *queues):
        consumer = SimpleNamespace(app=SimpleNamespace(amqp=SimpleNamespace(queues=SimpleNamespace(
            consume_from={queue: None for queue in queues}))))
        stocks.abandon_interrupted_import(sender=consumer)

    def test_the_import_worker_abandons_the_run_of_the_one_before_it(self):
        """ Its run, killed with its worker by a reboot, would hold back imports and products until STALE """
        dead = ImportRun.objects.create(file='stock.csv', active=True)
        self.worker_ready('default', 'celery')  # another node starts: the run may be going on
        self.assertEqual(ImportRun.running(), dead)
        self.worker_ready('import')
        dead.refresh_from_db()
        self.assertEqual((dead.stage, dead.active, dead.error), (ImportRun.FAILED, None, stocks.ABANDONED))
        self.assertIsNone(ImportRun.running())
        self.assertEqual(self.posts(), [f'Импорт 1С из stock.csv прерван: {stocks.ABANDONED}'])
        self.assertEqual(self.announced.call_args.kwargs['stage'], ImportRun.FAILED)
        self.worker_ready('import')  # nothing to abandon
        self.assertEqual(len(self.posts()), 1)

    def test_import_runs_on_the_import_worker(self):
        """ Also when the admin queues it, as the deploy lets only that worker finish its task """
        self.assertEqual(app.amqp.router.route({}, stocks.import1c.name)['queue'].name, stocks.IMPORT_QUEUE)
        self.assertGreaterEqual(ImportRun.STALE, ImportRun.TIME_LIMIT)
        self.assertLessEqual(ImportRun.STALE, timedelta(hours=1))


class ImportFileTests(TransactionTestCase):
    """ Imports of a small file: the stock table is replaced in a transaction of its own, which a failure rolls back """
    serialized_rollback = True  # the content types and the current Site from migrations, which a flush would recreate

    def setUp(self):
        mock_constance(self)
        add_marketplace_sites()
        self.supplier = Supplier.objects.create(code='S', code1c='001', name='Склад', order=1)
        self.stock = Stock.objects.create(product=add_product(1, article='a1'), supplier=self.supplier, quantity=3)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(override_settings(SHOP_IMPORT_DIRECTORY=self.directory.name))
        self.enterContext(mock.patch.object(notify_staff, 'delay'))
        self.enterContext(mock.patch.object(stocks.count_stocks, 'delay'))
        self.enterContext(mock.patch('shop.tasks.stocks.send_mail'))
        # Constance's cache, which CI doesn't have; given, so that mock doesn't look into the lazy original
        self.enterContext(mock.patch('shop.tasks.stocks.config', new=mock.Mock(sw_email_from='robot@shop.test')))
        self.enterContext(mock.patch('shop.tasks.stocks.get_default_site'))
        self.announced = self.enterContext(mock.patch('shop.tasks.stocks.publish_status'))

    def write(self, text):
        with open(os.path.join(self.directory.name, 'stock.csv'), 'w') as f:
            f.write(text)

    def stages(self):
        return [call.kwargs['stage'] for call in self.announced.call_args_list]

    def test_done(self):
        self.write('27.11.2026 10:00:00\n\n//Список складов\nСклад;001\n//Остатки\na1;0;0;0;0;0;0;5\n')
        self.assertEqual(stocks.import1c.run('stock.csv'), '27.11.2026 10:00:00')
        run = ImportRun.objects.get()
        self.assertEqual((run.stage, run.active, run.errors), (ImportRun.DONE, None, 0))
        self.assertEqual(timezone.localtime(run.file_date).strftime('%d.%m.%Y %H:%M'), '27.11.2026 10:00')
        self.assertEqual(self.stages(), [ImportRun.RUNNING, ImportRun.COPYING, ImportRun.RUNNING, ImportRun.DONE])
        self.assertEqual(ImportRun.status()['last'], '27.11.2026 10:00')
        self.assertEqual(HealthCheck.objects.get(operation=health.IMPORT).failures, 0)

    def test_a_file_that_leaves_the_stock_fails_the_run(self):
        self.write('27.11.2026 10:00:00\n\nсломанный файл\n')
        stocks.import1c.run('stock.csv')
        run = ImportRun.objects.get()
        self.assertEqual(run.stage, ImportRun.FAILED)
        self.assertIn('Неправильный формат файла импорта', run.error)
        self.assertEqual(HealthCheck.objects.get(operation=health.IMPORT).failures, 1)
        self.assertEqual(list(Stock.objects.values_list('pk', 'quantity')), [(self.stock.pk, 3)])

    def test_stock_survives_a_failed_copy(self):
        self.write('27.11.2026 10:00:00\n\n//Список складов\nСклад;001\n//Остатки\na1;0;0;0;0;0;0;5\n')
        # the cursor wrapper hands copy_from() to psycopg2's cursor, whose C type can't be patched
        with mock.patch.object(CursorWrapper, 'copy_from', create=True, side_effect=OSError('disk full')) as copy_from:
            with self.assertRaisesMessage(OSError, 'disk full'):
                stocks.import1c.run('stock.csv')
        copy_from.assert_called_once()
        self.assertEqual(list(Stock.objects.values_list('pk', 'quantity')), [(self.stock.pk, 3)])
        run = ImportRun.objects.get()
        self.assertEqual((run.stage, run.active, run.error), (ImportRun.FAILED, None, 'OSError: disk full'))
        # The admin pages heard of each step at once
        self.assertEqual(self.stages(), [ImportRun.RUNNING, ImportRun.COPYING, ImportRun.FAILED])
