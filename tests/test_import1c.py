"""
The 1C import's stock (shop/tasks/stocks.py): an export that would take the catalog out of stock fails its run,
products that leave the export lose their stock, and rows that would break COPY don't; and the download, which
fetches an export unless it is imported already, and keeps the Disk token out of error records.
"""
import hashlib
import io
import json
import os
import socket
import tempfile
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from django.contrib.sites.models import Site
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from django.views.debug import ExceptionReporter

from shop import health
from shop.admin.forms import OneSImportForm
from shop.models import HealthCheck, ImportRun, PriceWatch, Product, ProductSet, ShopUser, Stock, Supplier
from shop.tasks import stocks
from shop.tasks.admin import notify_staff
from shop.tasks.user_interaction import check_price_watches, send_message

from .fixtures import add_product, mock_constance

FILE = 'stock.csv'
HEADER = '27.11.2026 10:00:00\n\n//Список складов\nСклад;001\n//Остатки\n'
# With a warehouse the shop doesn't know, whose error comes before the rows'
WITH_UNKNOWN = '27.11.2026 10:00:00\n\n//Список складов\nСклад;001\nДругой;999\n//Остатки\n'


class ImportStockTests(TransactionTestCase):
    """ The stock table is replaced in a transaction of its own, so these tests commit """
    # Content types and the current Site from migrations: a flush that recreates them would clash with the restore of
    # a later TransactionTestCase that has serialized_rollback
    serialized_rollback = True

    def setUp(self):
        mock_constance(self)
        self.supplier = Supplier.objects.create(code='S', code1c='001', name='Склад', order=1)
        self.product = add_product(1, article='a1')
        Stock.objects.create(product=self.product, supplier=self.supplier, quantity=3)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(override_settings(SHOP_IMPORT_DIRECTORY=self.directory.name))
        self.posted = self.enterContext(mock.patch.object(notify_staff, 'delay'))
        self.counted = self.enterContext(mock.patch.object(stocks.count_stocks, 'delay'))
        self.mailed = self.enterContext(mock.patch('shop.tasks.stocks.send_mail'))
        # Constance's cache, which CI doesn't have; given, so that mock doesn't look into the lazy original
        self.enterContext(mock.patch('shop.tasks.stocks.config', new=mock.Mock(sw_email_from='robot@shop.test')))
        self.enterContext(mock.patch('shop.tasks.stocks.get_default_site'))
        self.enterContext(mock.patch('shop.tasks.stocks.publish_status'))

    def path(self, name):
        return os.path.join(self.directory.name, name)

    def run_import(self, text, manual=False, file=FILE):
        with open(self.path(file), 'w') as f:
            f.write(text)
        stocks.import1c.run(file, manual=manual)
        return ImportRun.objects.first()

    def posts(self):
        return [call.args[0] for call in self.posted.call_args_list]

    def stock(self):
        return sorted(Stock.objects.values_list('product_id', 'quantity', 'correction', 'reason'))

    def assertFailed(self, run, error):
        self.assertEqual((run.stage, run.error.partition('\n')[0]), (ImportRun.FAILED, error))
        self.assertEqual(self.stock(), [(1, 3, 0, '')])
        self.assertEqual(HealthCheck.objects.get(operation=health.IMPORT).failures, 1)

    def test_replaces_the_stock(self):
        run = self.run_import(HEADER + 'a1;0;0;0;0;0;0;5\n')
        self.assertEqual((run.stage, run.updated), (ImportRun.DONE, 1))
        self.assertEqual(self.stock(), [(1, 5, 0, '')])
        self.assertEqual(self.posts()[-1].splitlines()[0], 'Импорт 1С завершён')
        self.assertEqual(self.mailed.call_args.args[0], f'Импорт 1С из {FILE}')
        self.assertFalse(os.path.exists(self.path(FILE)))
        with open(self.path('stock_last.csv')) as f:
            self.assertIn('a1;', f.read())

    def test_a_lower_price_is_told_to_those_who_watch_it(self):
        site = Site.objects.get_current()
        self.product.sites.add(site)
        Product.objects.update(enabled=True)
        Supplier.objects.update(count_in_stock=Supplier.COUNT_STOCK)
        user = ShopUser.objects.create(phone='+79161234567', phone_verified=True)
        PriceWatch.objects.create(user=user, site=site, product=self.product, cost=1000, expires=timezone.now() + timedelta(days=1))
        self.assertEqual(self.run_import(HEADER + 'a1;0;0;0;0;900;643;5\n').stage, ImportRun.DONE)
        with mock.patch.object(send_message, 'delay_on_commit') as sms:
            check_price_watches()
        self.assertEqual([call.args[0] for call in sms.call_args_list], [user.phone])
        self.assertIn('до 900 руб.: Товар 1.', sms.call_args.args[1])

    def test_an_export_without_the_shops_products_leaves_the_stock(self):
        self.assertFailed(self.run_import(WITH_UNKNOWN + 'чужой;0;0;0;0;0;0;5\n'), 'В выгрузке нет ни одного товара магазина')

    def test_a_failed_run_is_told_as_failed(self):
        self.run_import(HEADER + 'чужой;0;0;0;0;0;0;5\n')
        start, result, abort = self.posts()
        self.assertEqual(result.splitlines()[0], 'Импорт 1С не удался, остатки не заменены')
        self.assertEqual(abort, f'Импорт 1С из {FILE} прерван: В выгрузке нет ни одного товара магазина')
        subject, text = self.mailed.call_args.args[:2]
        self.assertEqual(subject, f'Импорт 1С из {FILE} не удался')
        self.assertTrue(text.startswith('Импорт не удался, остатки не заменены'))

    def test_an_empty_or_cut_export_is_of_the_wrong_format(self):
        for text in ('', '27.11.2026 10:00:00\n'):
            with self.subTest(text=text):
                ImportRun.objects.all().delete()
                HealthCheck.objects.all().delete()
                self.assertFailed(self.run_import(text), 'Неправильный формат файла импорта (ожидался список складов)')

    def test_an_export_that_starts_with_a_bom(self):
        with open(self.path(FILE), 'w', encoding='utf-8') as f:
            f.write('\ufeff' + HEADER + 'a1;0;0;0;0;0;0;5\n')
        self.assertEqual(stocks.import1c.run(FILE), '27.11.2026 10:00:00')
        self.assertEqual(self.stock(), [(1, 5, 0, '')])

    def test_an_export_without_a_known_supplier_leaves_the_stock_and_the_prices(self):
        run = self.run_import('27.11.2026 10:00:00\n\n//Список складов\nДругой;999\n//Остатки\na1;0;0;0;0;1500;643;5\n')
        self.assertFailed(run, 'Нет ни одного известного поставщика')
        self.assertEqual(Product.objects.get(pk=1).cur_price, 1000)

    def test_a_shrunken_export_fails_unless_staff_start_its_import(self):
        add_product(2, article='a2')  # left the export
        ImportRun.objects.create(file=FILE, stage=ImportRun.DONE, updated=2)
        self.assertFailed(self.run_import(WITH_UNKNOWN + 'a1;0;0;0;0;0;0;5\n'),
                          'Товаров магазина в выгрузке 1, а в последнем удачном импорте 2: похоже, выгрузка неполная. '
                          'Если она верна, запустите её импорт в админке')
        run = self.run_import(HEADER + 'a1;0;0;0;0;0;0;5\n', manual=True)
        self.assertEqual(run.stage, ImportRun.DONE)
        self.assertEqual(self.stock(), [(1, 5, 0, '')])

    def test_an_export_of_the_share_left_is_imported(self):
        rows = ''.join(f'{add_product(pk, article=f"a{pk}").article};0;0;0;0;0;0;1\n' for pk in (2, 3, 4))
        ImportRun.objects.create(file=FILE, stage=ImportRun.DONE, updated=5)  # 4 products are MIN_SHARE of it
        self.assertEqual(self.run_import(HEADER + 'a1;0;0;0;0;0;0;5\n' + rows).stage, ImportRun.DONE)

    def test_a_product_that_left_the_export_loses_its_stock_and_is_counted_again_with_its_sets(self):
        left = add_product(2, article='a2')
        Stock.objects.create(product=left, supplier=self.supplier, quantity=4)
        ProductSet.objects.create(declaration=add_product(3), constituent=left)
        self.assertEqual(self.run_import(HEADER + 'a1;0;0;0;0;0;0;5\n').stage, ImportRun.DONE)
        self.assertEqual(self.stock(), [(1, 5, 0, '')])
        self.assertEqual(dict(Product.objects.values_list('pk', 'num')), {1: -1, 2: -1, 3: -1})
        # and the storefronts render again the pages whose stock showed before: those of all three
        self.assertEqual(sorted(self.counted.call_args.args[0]), [(1, 5), (2, 5), (3, 5)])

    def test_correction_reasons_pass_unchanged(self):
        """ Tabs, line breaks and backslashes in a reason would break COPY, and with it every import """
        reason = 'брак\tвозврат\\N\r\nпересорт\\'
        Stock.objects.filter(product=self.product).update(correction=-1, reason=reason)
        Stock.objects.create(product=add_product(2, article='a2'), supplier=self.supplier, quantity=4, correction=2,
                             reason=reason)  # left the export, keeping its correction
        self.assertEqual(self.run_import(HEADER + 'a1;0;0;0;0;0;0;5\n').stage, ImportRun.DONE)
        self.assertEqual(self.stock(), [(1, 5, -1, reason), (2, 0, 2, reason)])

    def test_a_repeated_stock_keeps_the_first(self):
        """ Its row would go into the stock table twice, which COPY refuses """
        Supplier.objects.create(code='T', code1c='002', name='Другой склад', order=2)
        run = self.run_import('27.11.2026 10:00:00\n\n//Список складов\nСклад;001\nДругой склад;002\nСклад снова;001\n'
                              '//Остатки\na1;0;0;0;0;0;0;0;7;5\na1;0;0;0;0;0;0;4;0;0\n')
        self.assertEqual((run.stage, run.errors), (ImportRun.DONE, 2))
        # The first stock of each supplier: in the repeated supplier's column, then in the repeated article's row
        self.assertEqual(sorted(Stock.objects.values_list('supplier__code1c', 'quantity')), [('001', 5), ('002', 7)])
        errors = self.mailed.call_args.args[1]
        self.assertIn('Поставщик с кодом 001 указан в выгрузке повторно: Склад снова', errors)
        self.assertIn('a1: остаток у поставщика S указан в выгрузке повторно, повтор пропущен', errors)

    def test_repeats_that_dont_collide_are_imported(self):
        """ As they were before repeats were checked: only stocks are written, not the zeros """
        Supplier.objects.create(code='T', code1c='002', name='Другой склад', order=2)
        run = self.run_import('27.11.2026 10:00:00\n\n//Список складов\nСклад;001\nДругой склад;002\n//Остатки\n'
                              'a1;0;0;0;0;0;0;5;0\na1;0;0;0;0;0;0;0;7\n')
        self.assertEqual((run.stage, run.errors, run.updated), (ImportRun.DONE, 0, 2))
        self.assertEqual(sorted(Stock.objects.values_list('supplier__code1c', 'quantity')), [('001', 5), ('002', 7)])

    def test_the_result_is_plain_text(self):
        self.run_import('27.11.2026 10:00:00\n\n//Список складов\nСклад;001\nООО "Ромашка" & Co;999\n//Остатки\n'
                        'a1;0;0;0;0;0;0;5\n')
        for text in (self.mailed.call_args.args[1], self.posts()[-1]):
            self.assertIn('Неизвестный поставщик с кодом 999: ООО "Ромашка" & Co', text)

    def test_a_file_that_cant_be_read_is_kept_as_tried(self):
        """ So that the download fetches it once more at most, see imported_already() """
        with open(self.path(FILE), 'wb') as f:
            f.write(HEADER.encode('cp1251'))
        with self.assertRaises(UnicodeDecodeError):
            stocks.import1c.run(FILE)
        self.assertFalse(os.path.exists(self.path(FILE)))
        with open(self.path('stock_last.csv'), 'rb') as f:
            self.assertEqual(f.read(), HEADER.encode('cp1251'))
        self.assertEqual(self.stock(), [(1, 3, 0, '')])

    def test_staff_import_a_kept_copy_where_it_is(self):
        with open(self.path('stock_penult.csv'), 'w') as f:
            f.write(HEADER + 'a1;0;0;0;0;0;0;2\n')
        run = self.run_import(HEADER + 'a1;0;0;0;0;0;0;5\n', manual=True, file='stock_last.csv')
        self.assertEqual((run.file, run.stage), ('stock_last.csv', ImportRun.DONE))
        self.assertEqual(sorted(os.listdir(self.directory.name)), ['stock_last.csv', 'stock_penult.csv'])
        with open(self.path('stock_penult.csv')) as f:
            self.assertIn('a1;0;0;0;0;0;0;2', f.read())


class DownloadTests(TestCase):
    EXPORT = '27.11.2026 10:00:00\n'.encode()
    LINK = 'https://downloader.disk.yandex.ru/disk/signed-link'

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(override_settings(SHOP_IMPORT_DIRECTORY=self.directory.name))
        self.enterContext(mock.patch('shop.tasks.stocks.config', new=mock.Mock(sw_bonuses_ydisk_token='token')))
        self.import1c = self.enterContext(mock.patch('shop.tasks.stocks.import1c'))
        self.urlopen = self.enterContext(mock.patch('shop.tasks.stocks.urlopen', side_effect=self.answer))

    def answer(self, request, timeout=None):
        self.assertEqual(timeout, stocks.DISK_TIMEOUT)
        self.assertEqual(request.get_header('Authorization'), 'OAuth token')  # the download too, as Disk documents
        if request.full_url == self.LINK:
            return io.BytesIO(self.EXPORT)
        return io.BytesIO(json.dumps({'file': self.LINK, 'md5': hashlib.md5(self.EXPORT).hexdigest(),
                                      'modified': '2026-11-27T07:05:00+00:00'}).encode())

    def keep(self, kind, content, downloaded=timedelta(days=1)):
        """ A copy kept by the import, downloaded this long ago """
        path = os.path.join(self.directory.name, stocks.kept_copy(stocks.EXPORT_FILE, kind))
        with open(path, 'wb') as f:
            f.write(content)
        time = (timezone.now() - downloaded).timestamp()
        os.utime(path, (time, time))

    def update(self):
        task = SimpleNamespace(request=SimpleNamespace(delivery_info={'routing_key': stocks.IMPORT_QUEUE}))
        with self.assertLogs('shop', 'INFO') as logs:
            result = stocks._update_1c_stocks(task)
        self.assertNotIn(self.LINK, '\n'.join(logs.output))
        return result

    def assertDownloaded(self):
        self.assertEqual(self.urlopen.call_count, 2)
        with open(os.path.join(self.directory.name, stocks.EXPORT_FILE), 'rb') as f:
            self.assertEqual(f.read(), self.EXPORT)
        self.import1c.s.assert_called_once_with(stocks.EXPORT_FILE)
        self.import1c.s.return_value.apply_async.assert_called_once_with(queue=stocks.IMPORT_QUEUE)

    def assertSkipped(self):
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertFalse(os.path.exists(os.path.join(self.directory.name, stocks.EXPORT_FILE)))
        self.import1c.s.assert_not_called()

    def test_fetches_the_first_export(self):
        self.assertEqual(self.update(), '2026-11-27T07:05:00+00:00')
        self.assertDownloaded()

    def test_fetches_a_new_export(self):
        self.keep('last', b'26.11.2026 10:00:00\n')
        self.runs((stocks.EXPORT_FILE, ImportRun.DONE))
        self.update()
        self.assertDownloaded()

    def runs(self, *runs):
        """ Runs of these files and stages, the last one latest """
        now = timezone.now()
        for age, (file, stage) in enumerate(reversed(runs)):
            ImportRun.objects.create(file=file, stage=stage, started_at=now - timedelta(hours=age))

    def test_skips_the_export_imported_last(self):
        self.keep('last', self.EXPORT)
        self.runs((stocks.EXPORT_FILE, ImportRun.DONE), (stocks.kept_copy(stocks.EXPORT_FILE, 'penult'), ImportRun.FAILED))
        self.assertIsNone(self.update())
        self.assertSkipped()

    def test_skips_the_export_that_staff_imported_after_it_failed(self):
        self.keep('last', self.EXPORT)
        self.runs((stocks.EXPORT_FILE, ImportRun.FAILED), (stocks.kept_copy(stocks.EXPORT_FILE, 'last'), ImportRun.DONE))
        self.assertIsNone(self.update())
        self.assertSkipped()

    def test_skips_the_export_imported_before_a_run_that_found_no_file(self):
        """ Such as one queued twice, whose second run finds the file taken by the first """
        self.keep('last', self.EXPORT)
        self.keep('penult', b'26.11.2026 10:00:00\n')
        self.runs((stocks.EXPORT_FILE, ImportRun.DONE), (stocks.EXPORT_FILE, ImportRun.FAILED))
        self.assertIsNone(self.update())
        self.assertSkipped()

    def test_an_import_of_the_export_before_is_not_of_it(self):
        """ Staff imported the export before this one, kept as _penult, after this one failed """
        self.keep('last', self.EXPORT)
        self.keep('penult', b'26.11.2026 10:00:00\n')
        self.runs((stocks.EXPORT_FILE, ImportRun.FAILED), (stocks.kept_copy(stocks.EXPORT_FILE, 'penult'), ImportRun.DONE))
        self.update()
        self.assertDownloaded()

    def test_an_import_before_the_download_is_not_of_it(self):
        self.keep('last', self.EXPORT, downloaded=timedelta(minutes=30))
        self.keep('penult', b'26.11.2026 10:00:00\n')
        self.runs((stocks.EXPORT_FILE, ImportRun.DONE), (stocks.EXPORT_FILE, ImportRun.FAILED))  # an hour ago, and now
        self.update()
        self.assertDownloaded()

    def test_a_retry_leaves_no_limit_to_later_retries(self):
        """ Celery keeps the max_retries of a retry on the task, where the worker's later autoretries take it up """
        task = stocks.update_1c_stocks._get_current_object()
        with mock.patch('shop.tasks.stocks.health.record_failure'), self.assertRaises(Exception):
            stocks._retry(task, 'Яндекс.Диск: HTTP 500', countdown=600, max_retries=12)
        self.assertNotIn('override_max_retries', vars(task))

    def test_error_records_show_neither_the_token_nor_the_link(self):
        """ Nor do the frames of http.client under it, which hold the request with its headers """
        with socket.socket() as closed:  # bound but not listening: a connection to it is refused
            closed.bind(('127.0.0.1', 0))
            port = closed.getsockname()[1]

            def refuse(request, timeout=None):
                if request.full_url != self.LINK:
                    return self.answer(request, timeout)
                return build_opener(ProxyHandler({})).open(  # straight, whatever proxy the environment names
                    Request(f'http://127.0.0.1:{port}/disk/signed-link', headers=dict(request.header_items())), timeout=timeout)

            self.urlopen.side_effect = refuse
            task = SimpleNamespace(request=SimpleNamespace(delivery_info={'routing_key': stocks.IMPORT_QUEUE}))
            try:  # not assertRaises, which clears the frames' variables
                stocks._update_1c_stocks(task)
            except URLError as e:
                error = e
        frames = ExceptionReporter(None, type(error), error, error.__traceback__).get_traceback_frames()
        self.assertIn('_send_output', [frame.get('function') for frame in frames])
        shown = repr([frame.get('vars') for frame in frames])
        self.assertNotIn('OAuth token', shown)
        self.assertNotIn('signed-link', shown)

    def test_tries_a_failed_export_once_more(self):
        self.keep('last', self.EXPORT)
        self.keep('penult', b'26.11.2026 10:00:00\n')
        self.runs((stocks.EXPORT_FILE, ImportRun.FAILED))
        self.update()
        self.assertDownloaded()

    def test_gives_up_on_an_export_that_failed_twice(self):
        self.keep('last', self.EXPORT)
        self.keep('penult', self.EXPORT)
        self.runs((stocks.EXPORT_FILE, ImportRun.FAILED))
        self.assertIsNone(self.update())
        self.assertSkipped()


class AdminImportTests(SimpleTestCase):
    def test_staff_start_an_import_that_may_shrink_the_stock(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(SHOP_IMPORT_DIRECTORY=directory), \
                mock.patch('shop.admin.forms.import1c') as import1c, mock.patch('shop.admin.forms.Site'):
            with open(os.path.join(directory, FILE), 'w') as f:
                f.write(HEADER)
            form = OneSImportForm(data={'file': FILE})
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
        import1c.delay.assert_called_once_with(FILE, manual=True)

    def test_files_that_cant_be_read_are_listed_without_a_date(self):
        """ The import keeps a file it failed on as <name>_last, then _penult """
        with tempfile.TemporaryDirectory() as directory, override_settings(SHOP_IMPORT_DIRECTORY=directory):
            for name, content in (('stock_last.csv', HEADER.encode('cp1251')), ('stock_penult.csv', b''),
                                  (FILE, ('\ufeff' + HEADER).encode())):
                with open(os.path.join(directory, name), 'wb') as f:
                    f.write(content)
            choices = dict(OneSImportForm().fields['file'].choices)
        self.assertEqual(choices, {'stock_last.csv': 'stock_last.csv', 'stock_penult.csv': 'stock_penult.csv',
                                   FILE: f'{FILE} (27.11.2026 10:00:00)'})
