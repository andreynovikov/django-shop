"""
Stock and prices from 1C: its export comes to Yandex Disk, update_1c_stocks() fetches it and import1c() reads it.
"""
import csv
import hashlib
import json
import logging
import os
import re
import tempfile

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
from urllib.parse import quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from django.core.exceptions import ObjectDoesNotExist, MultipleObjectsReturned
from django.core.mail import send_mail
from django.conf import settings
from django.db import connection, Error as DatabaseError
from django.db.models import Q
from django.template.loader import render_to_string
from django.views.decorators.debug import sensitive_variables

from celery import shared_task
from celery.signals import worker_ready

from constance import config

from sewingworld.notifications import publish_status

from shop import health
from shop.models import ImportRun, Supplier, Currency, Product, StaffNotification, Stock, Order

from .admin import notify_staff
from .common import get_default_site
from shop.revalidation import revalidate_stock

from .workflow import post_update_products


log = logging.getLogger('shop')

# The queue of the import's tasks, whose worker runs in a unit of its own that finishes its task when a deploy
# restarts it (celery_drain@.service of the Ansible role)
IMPORT_QUEUE = 'import'
ABANDONED = 'обработчик Celery остановлен до его окончания'
# 1C's export on Yandex Disk
EXPORT_FILE = 'ВыгрузкаНаСайтПоВсемСкладамПромимпекс.csv'
# Seconds that each request to Yandex Disk may wait; one that stalls fails the try, which is retried
DISK_TIMEOUT = 60
# An export lists every product, zero stock included: one with fewer of the shop's products than this share of the
# last import that finished is taken for a broken export, which would take the others out of stock
MIN_SHARE = 0.8


@shared_task(name='shop.tasks.update_1c_stocks', bind=True, autoretry_for=(OSError, DatabaseError), retry_backoff=300, retry_jitter=False)
def update_1c_stocks(self):
    """
    Downloads 1C's export from Yandex Disk into SHOP_IMPORT_DIRECTORY, unless it is imported already (see
    imported_already()), and queues import1c() for it. The Disk token is constance's sw_bonuses_ydisk_token, named
    after the retired bonus import that used it first. Disk's documentation has the download sent with the token too.
    The token and the signed link of the download are kept out of the log and of error records.
    """
    with health.monitor(None, health.DOWNLOAD):
        return _update_1c_stocks(self)


def _retry(task, failure, **options):
    """
    Counts the failure in the download's health, which a Retry doesn't, and retries. Celery keeps an explicit
    max_retries on the task object, where the later autoretries of the worker process would take it up: it is dropped.
    """
    health.record_failure(None, health.DOWNLOAD, failure)
    try:
        return task.retry(**options)
    finally:
        vars(task).pop('override_max_retries', None)


def kept_copy(file, kind):
    """ The name of an import's file as the import keeps it: kind is last for the file imported last, penult before """
    return re.sub(r'(\..+$)', f'_{kind}\\1', file)


# A copy that an import kept, which staff can import again in the admin
KEPT_COPY = re.compile(r'_(last|penult)(\.|$)')


def file_md5(path):
    """ The MD5 of a file, None without the file """
    try:
        with open(path, 'rb') as f:
            return hashlib.file_digest(f, 'md5').hexdigest()
    except FileNotFoundError:
        return None


def imported_already(import_dir, file, md5):
    """
    Whether the export of this MD5 needs no import: the last import of the file took it (the import keeps it as
    <name>_last), and either an import of it finished (one of the file or of <name>_last, which staff start in the
    admin, started since it was downloaded), or it failed on it a second time (it is _penult as well). A failed export
    is thus tried once more, and one that fails on every try is not fetched again until the next export.
    """
    last = os.path.join(import_dir, kept_copy(file, 'last'))
    if not md5 or file_md5(last) != md5:
        return False
    downloaded = datetime.fromtimestamp(os.path.getmtime(last), UTC)  # renaming keeps the time
    if ImportRun.objects.filter(file__in=(file, kept_copy(file, 'last')), stage=ImportRun.DONE,
                                started_at__gte=downloaded).exists():
        return True
    return file_md5(os.path.join(import_dir, kept_copy(file, 'penult'))) == md5


def copy_line(*values):
    """ A line of the text format of PostgreSQL's COPY, which takes backslashes, tabs and line breaks as markup """
    return '\t'.join(str(value).translate(COPY_ESCAPES) for value in values) + '\n'


COPY_ESCAPES = str.maketrans({'\\': '\\\\', '\t': '\\t', '\n': '\\n', '\r': '\\r'})


@sensitive_variables()  # the token, and the signed link; the frames of http.client hold the request with the token
def _update_1c_stocks(self):
    filename = EXPORT_FILE
    url = 'https://cloud-api.yandex.net/v1/disk/resources?path={}'.format(quote('disk:/' + filename))
    headers = {
        'Authorization': 'OAuth {token}'.format(token=config.sw_bonuses_ydisk_token),
        'Content-Type': 'application/json; charset=utf-8'
    }
    request = Request(url, None, headers)
    try:
        response = urlopen(request, timeout=DISK_TIMEOUT)
        result = json.loads(response.read().decode('utf-8'))
        import_file = result.get('file', None)
        import_md5 = result.get('md5', None)
        modified = result.get('modified', None)
        if not import_file:
            log.error('No file')
            raise _retry(self, f'На Яндекс.Диске нет файла {filename}', countdown=600, max_retries=4)  # 10 minutes

        import_dir = getattr(settings, 'SHOP_IMPORT_DIRECTORY', 'import')
        filepath = os.path.join(import_dir, filename)
        log.info('1C export on Yandex Disk: modified %s, md5 %s', modified, import_md5)
        if imported_already(import_dir, filename, import_md5):
            log.info('The export is imported already')
            return None

        request = Request(import_file, None, headers)  # the link is signed: it isn't logged
        response = urlopen(request, timeout=DISK_TIMEOUT)
        result = response.read()
        md5 = hashlib.md5(result).hexdigest()
        if md5 != import_md5:
            log.error('MD5 checksums differ')
            raise _retry(self, 'Файл с Яндекс.Диска загрузился с ошибкой: контрольные суммы MD5 не совпадают',
                         countdown=600, max_retries=4)  # 10 minutes

        f = open(filepath, 'wb')
        f.write(result)
        f.close()

        import1c.s(filename).apply_async(queue=self.request.delivery_info['routing_key'])
        return modified
    except HTTPError as e:
        content = health.read_body(e)
        try:
            message = json.loads(content).get('message') or content
        except (ValueError, AttributeError):
            message = content
        message = message or 'Неизвестная ошибка взаимодействия с Яндекс.Диском'
        log.error(message)
        raise _retry(self, f'Яндекс.Диск: HTTP {e.code}: {message}', countdown=600, max_retries=12, exc=e)  # 10 minutes


class fragile(object):
    """ Wraps a context manager so that `raise fragile.Break` leaves the with block early, as no error """
    class Break(Exception):
        """Break out of the with statement"""

    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value.__enter__()

    def __exit__(self, etype, value, traceback):
        error = self.value.__exit__(etype, value, traceback)
        if etype == self.Break:
            return True
        return error


TELEGRAM_ERRORS = 20  # import errors posted to the staff channel; the mail lists them all


@shared_task(name='shop.tasks.count_stocks')
def count_stocks(stock=None):
    """
    Counts the stock of the products whose stock is reset, as import1c() resets it for all of them. Otherwise
    the API counts it in the first requests that show the products, and writes them, which made these requests slow.
    A task of its own, as import1c() runs under a lock that expires.

    stock is [product id, stock] of the products before the import: the storefronts render again the pages of those
    whose stock shows otherwise now, in the background, as few do on each import.
    """
    Product.count_reset_stocks(Product.objects.all())
    if stock:
        revalidate_stock(dict(stock))


def stored_prices(product):
    """ The prices that the storefronts show, as the database stores them: save() leaves them unrounded """
    return tuple(price.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) for price in (product.price, product.ws_price))


def announce_import():
    """
    Tells the open admin pages the import's state at once, rather than on commit, for the top bar's indicator
    (staticfiles/js/admin-indicators.js)
    """
    publish_status('import', **ImportRun.status())


def notify_import(text):
    """ Posts the start or the failure of an import to the staff channel, unless StaffNotification says otherwise """
    if StaffNotification.enabled(StaffNotification.IMPORT, StaffNotification.TELEGRAM):
        notify_staff.delay(text)


@shared_task(name='shop.tasks.import1c', time_limit=int(ImportRun.TIME_LIMIT.total_seconds()), retry_backoff=True)
def import1c(file, manual=False):
    """
    Runs _import1c() as an ImportRun unless another one runs, posting to the staff channel when it starts and if it
    fails. Its outcome is the health of the import (shop/health.py): an exception, or a file that left the stock
    as it was, is a failure. manual is True when staff start it in the admin (OneSImportForm).
    """
    run = ImportRun.start(file)
    if run is None:
        log.info('Another 1C import runs, %s is left to it', file)
        return None
    announce_import()
    notify_import(f'Импорт 1С из {file} начат')
    with health.monitor(None, health.IMPORT) as outcome:
        try:
            date = _import1c(file, run, manual)
        except Exception as e:
            run.fail(f'{type(e).__name__}: {e}')
            announce_import()
            notify_import(f'Импорт 1С из {file} прерван: {type(e).__name__}: {e}')
            raise
        if run.stage == ImportRun.FAILED:
            outcome.fail(run.error)
            reason = run.error.partition('\n')[0]
            notify_import(f'Импорт 1С из {file} прерван: {reason}')
    announce_import()
    return date


@worker_ready.connect
def abandon_interrupted_import(sender, **kwargs):
    """
    The worker of the import queue, starting, has no run going: a deploy lets the one before it finish its run before
    it stops (deploy-backend), so a run that is still active lost its worker, to a reboot or a kill. It is marked
    failed at once, which lets the next run start and products be saved before it would be STALE.
    """
    if IMPORT_QUEUE not in sender.app.amqp.queues.consume_from:
        return
    run = ImportRun.abandon(ABANDONED)
    if run is not None:
        log.warning('1C import of %s abandoned: its worker stopped', run.file)
        announce_import()
        notify_import(f'Импорт 1С из {run.file} прерван: {ABANDONED}')


def _import1c(file, run, manual=False):
    """
    Imports 1C's export of prices and stock, a file in SHOP_IMPORT_DIRECTORY, which is kept as <name>_last.csv (and
    the one before as _penult). The file has the export's date on its first line, then a skipped line,
    '//Список складов' and a 'name;1C code' line for each supplier, then '//Остатки' and a row for each product:
    article; prices and currency codes (sp_, ws_, retail; a code of 0 skips the price); its quantity at each
    supplier in the order of the list.

    Prices are saved and the storefronts revalidated for those that changed. The stock table is replaced as a whole,
    keeping staff's corrections, and the stock of its products before and after is reset for count_stocks(). The
    result goes to the main site's managers by mail and to the staff channel, with frozen orders whose products are
    in stock again. While it runs, the admin shows its run's stage and can't save stock corrections (see
    ProductAdmin.stock_view()), and another import does nothing.

    A file whose format stops the import before the stock table is replaced fails the run, and so does one that would
    take the catalog out of stock: no supplier known, none of the shop's products, or fewer of them than MIN_SHARE of
    the last import that finished, unless staff start it (manual), taking the drop as intended.
    """
    log.info('1C import started')

    currencies = {}

    def get_currency(code):
        if code not in currencies:
            currencies[code] = Currency.objects.get(pk=code)
        return currencies[code]

    def preprocess_quantities(quantities, pi_pos, n1_pos):
        quantities = [float(q.replace('\xA0', '').replace(',', '.')) for q in quantities]
        if pi_pos >= 0 and n1_pos >= 0:
            quantities[n1_pos] = min(quantities[n1_pos], quantities[pi_pos])
        return quantities

    # Frozen orders that wait for products out of stock now, to report those that the import brings back
    frozen_orders = Order.objects.filter(status=Order.STATUS_FROZEN)
    frozen_products = defaultdict(list)
    if frozen_orders.exists():
        for order in frozen_orders:
            for item in order.items.all():
                quantity = 0
                stock = Stock.objects.filter(supplier__count_in_stock=Supplier.COUNT_STOCK, product=item.product)
                if stock.exists():
                    for s in stock:
                        quantity = quantity + s.quantity + s.correction
                if quantity <= 0:
                    frozen_products[item.product.id].append(order)

    log.info('Frozen products %s' % str(frozen_products.keys()))

    stocks = list(Stock.objects.filter(~Q(correction=0)).values_list('product', 'supplier', 'correction', 'reason'))
    corrected_stocks = defaultdict(dict)
    for s in stocks:
        corrected_stocks[s[0]][s[1]] = (s[2], s[3])

    import_dir = getattr(settings, 'SHOP_IMPORT_DIRECTORY', 'import')
    filepath = os.path.join(import_dir, file)

    src_file = open(filepath, mode='rt', encoding='utf-8-sig')  # 1C may start it with a BOM
    if not KEPT_COPY.search(file):
        # Kept as the file imported last before it is read, so that one that can't be read counts as tried (see
        # imported_already()). A kept copy, which staff import in the admin, stays as it is.
        lastpath = os.path.join(import_dir, kept_copy(file, 'last'))
        if os.path.isfile(lastpath):
            os.rename(lastpath, os.path.join(import_dir, kept_copy(file, 'penult')))
        os.rename(filepath, lastpath)
    tmp_file = tempfile.TemporaryFile(mode='r+t')
    for line in src_file:
        tmp_file.write(line)
    src_file.close()
    tmp_file.seek(0)

    table_copy = tempfile.TemporaryFile(mode='r+t')

    imported = 0
    updated = 0
    errors = []
    products = set()
    # The product and supplier pairs of the stock table, whose rows COPY takes once: an article listed twice, or a
    # supplier, keeps the first of its stocks
    written = set()
    updated_products = []
    orders = set()
    suppliers = []
    date_reg = re.compile(r"\d{1,2}\.\d{2}\.\d{4} \d{1,2}:\d{2}:\d{2}")
    date = None

    pi_pos = -1
    n1_pos = -1
    copied = False

    with fragile(tmp_file) as csvfile:  # https://stackoverflow.com/a/23665658
        line = csvfile.readline().strip()
        if date_reg.match(line):
            date = line
        csvfile.readline()  # an empty or cut short file reads as empty lines, refused below
        line = csvfile.readline().strip()
        if line != '//Список складов':
            errors.append("Неправильный формат файла импорта (ожидался список складов)")
            raise fragile.Break
        for line in csvfile:
            line = line.strip()
            if line == '//Остатки':
                break
            name, code = line.split(';')
            try:
                supplier = Supplier.objects.get(code1c=code)
            except ObjectDoesNotExist:
                errors.append("Неизвестный поставщик с кодом %s: %s" % (code, name))
                suppliers.append(None)
                continue
            if supplier in suppliers:  # a repeated stock of its is skipped, see written
                errors.append(f'Поставщик с кодом {code} указан в выгрузке повторно: {name}')
            if supplier.code == 'Промимпэкс':
                pi_pos = len(suppliers)
            if supplier.code == 'H':
                n1_pos = len(suppliers)
            suppliers.append(supplier)
        if not any(suppliers):
            errors.insert(0, "Нет ни одного известного поставщика")
            raise fragile.Break
        csv_fields = ('article', 'sp_cur_price', 'sp_cur_code', 'ws_cur_price', 'ws_cur_code', 'cur_price', 'cur_code')
        records = csv.DictReader(csvfile, delimiter=';', fieldnames=csv_fields, restkey='suppliers')
        for line in records:
            imported = imported + 1
            try:
                product = Product.objects.only(
                    'forbid_ws_price_import',
                    'forbid_price_import',
                    'cur_code',
                    'cur_price',
                    'price',
                    'ws_price'
                ).get(article=line['article'])
                prices = stored_prices(product)
                if line['sp_cur_code'] != '0':
                    try:
                        sp_cur_price = float(line['sp_cur_price'].replace('\xA0', ''))
                        product.sp_cur_price = int(round(sp_cur_price))
                        product.sp_cur_code = get_currency(line['sp_cur_code'])
                    except ValueError:
                        errors.append("%s: цена СП" % line['article'])
                if line['ws_cur_code'] != '0' and not product.forbid_ws_price_import:
                    try:
                        ws_cur_price = float(line['ws_cur_price'].replace('\xA0', ''))
                        if ws_cur_price > 0:
                            product.ws_cur_price = Decimal(ws_cur_price).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
                        product.ws_cur_code = get_currency(line['ws_cur_code'])
                    except ValueError:
                        errors.append("%s: оптовая цена" % line['article'])
                if line['cur_code'] != '0' and not product.forbid_price_import:
                    try:
                        cur_price = float(line['cur_price'].replace('\xA0', ''))
                        # only for products priced in roubles (643), in whole roubles
                        if cur_price > 0 and product.cur_code.code == 643:
                            cur_price = Decimal(cur_price).quantize(Decimal('1'), rounding=ROUND_HALF_EVEN)
                            product.cur_price = cur_price
                    except ValueError:
                        errors.append("%s: розничная цена" % line['article'])
                product.save()  # converts the prices at the rates of their currencies
                if stored_prices(product) != prices:
                    updated_products.append(product.id)
                products.add(product.id)
                quantities = preprocess_quantities(line['suppliers'], pi_pos, n1_pos)
                for idx, quantity in enumerate(quantities):
                    if suppliers[idx] is None:
                        continue
                    try:
                        correction, reason = corrected_stocks.get(product.id, {}).get(suppliers[idx].id, (0, ''))
                        if (quantity or correction) and product.article != 'г66356':
                            if (product.id, suppliers[idx].id) in written:
                                errors.append(f"{line['article']}: остаток у поставщика {suppliers[idx].code} указан в "
                                              f"выгрузке повторно, повтор пропущен")
                            else:
                                written.add((product.id, suppliers[idx].id))
                                table_copy.write(copy_line(quantity, product.id, suppliers[idx].id, correction, reason))
                        try:
                            del corrected_stocks[product.id][suppliers[idx].id]
                            if not corrected_stocks[product.id]:
                                del corrected_stocks[product.id]
                        except KeyError:
                            pass
                        """
                        count = Stock.objects.filter(product=product, supplier=suppliers[idx]).update(quantity=quantity)
                        if count and quantity == 0.0:
                            s = Stock.objects.get(product=product, supplier=suppliers[idx])
                            if s.correction == 0.0:
                                s.delete()
                        if not count and quantity > 0.0:
                            s = Stock.objects.create(product=product, supplier=suppliers[idx], quantity=quantity)
                        """
                    except ValueError:
                        errors.append("%s: состояние складa" % line['article'])
                    except IndexError:
                        errors.append("%s: неправильное количество складов" % line['article'])
                updated = updated + 1
            except MultipleObjectsReturned:
                errors.append("%s: артикль не уникален" % line['article'])
            except ObjectDoesNotExist:
                # Ignore articles from 1C that are absent from the shop catalog.
                pass

        if updated_products:
            post_update_products.s(updated_products).delay()

        if not updated:
            errors.insert(0, 'В выгрузке нет ни одного товара магазина')
            raise fragile.Break
        last = None if manual else ImportRun.objects.filter(stage=ImportRun.DONE, updated__gt=0).first()
        if last is not None and updated < last.updated * MIN_SHARE:
            errors.insert(0, f'Товаров магазина в выгрузке {updated}, а в последнем удачном импорте {last.updated}: '
                             f'похоже, выгрузка неполная. Если она верна, запустите её импорт в админке')
            raise fragile.Break

        # Keep manual corrections when the new 1C export omits the product or supplier.
        for product, stocks in corrected_stocks.items():
            for stock, (correction, reason) in stocks.items():
                table_copy.write(copy_line(0, product, stock, correction, reason))
        table_copy.seek(0)
        with connection.cursor() as cursor:
            log.info('Replacing the stock table')
            run.set_stage(ImportRun.COPYING)
            announce_import()
            # Replace the stock snapshot atomically so readers never see an empty table between DELETE and COPY.
            # A failure rolls back to the old table and leaves the connection usable.
            cursor.execute("BEGIN")
            try:
                cursor.execute("DELETE FROM shop_stock RETURNING product_id")
                # The products that had stock: those that left the export lose it, and their stock is reset too
                had_stock = {product_id for product_id, in cursor.fetchall()}
                # cursor.execute("TRUNCATE TABLE shop_stock RESTART IDENTITY")
                log.info('Copying the stock table')
                cursor.copy_from(table_copy, 'shop_stock', columns=('quantity', 'product_id', 'supplier_id', 'correction', 'reason'))
            except Exception:
                cursor.execute("ROLLBACK")
                raise
            cursor.execute("COMMIT")
            copied = True
            products |= had_stock
            run.set_stage(ImportRun.RUNNING)
            announce_import()
            log.info('Stock table replaced')
    table_copy.close()
    tmp_file.close()

    # the stock the products show, sets made of them included, to tell those whose stock shows otherwise once counted
    stock = list(Product.objects.filter(Q(pk__in=products) | Q(set_constituents__constituent__in=products), num__gte=0)
                 .values_list('pk', 'num').distinct())

    for product_id in products:
        product = Product.objects.only('num').get(pk=product_id)
        product.num = -1
        product.save()
        if product_id in frozen_products.keys() and product.instock > 0:
            orders.update(frozen_products[product_id])
        if product_id in frozen_products.keys():
            log.info('Frozen product %d, in stock %d', product.pk, product.instock)

    log.info('Frozen orders %s' % str(orders))

    if copied:
        run.finish(date, imported, updated, len(errors))
    else:
        run.fail(errors[0] if errors else 'Остатки не заменены')
    count_stocks.delay(stock)
    context = {'file': file, 'date': date, 'imported': imported, 'updated': updated, 'errors': errors, 'orders': orders,
               'opts': Order._meta, 'failed': not copied}
    channels = StaffNotification.channels(StaffNotification.IMPORT_RESULT)
    if StaffNotification.TELEGRAM in channels:
        notify_staff.delay(render_to_string('telegram/import1c_result.txt', {**context, 'errors': errors[:TELEGRAM_ERRORS], 'error_count': len(errors)}))
    if StaffNotification.MAIL in channels:
        msg_plain = render_to_string('mail/shop/import1c_result.txt', context)
        send_mail(
            f'Импорт 1С из {file}' + (' не удался' if not copied else ''),
            msg_plain,
            config.sw_email_from,
            get_default_site().profile.manager_emails.split(','),
        )

    return date
