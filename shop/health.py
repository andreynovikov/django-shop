"""
Health of what the shop depends on, a HealthCheck per operation, in three groups with an indicator each in the
admin's top bar: the integrations' exchange with the marketplaces' APIs and the SMS provider ("Интеграции"); the
system around the app, that is the check itself, Grafana, the database server's connections, the backups, the sites'
TLS certificates and the updates of the database of cities by IP address ("Система"); and Celery's queues, broker and
beat ("Очереди").

A task wraps its exchange in monitor(integration, self.name), or monitor(None, operation) for one without an
integration, such as sending an SMS. An exception counts a failure, with a description such as the body of the API's
4xx reply, and finishing without one clears them. The first failure is a warning, gold in the top bar.
config.sw_integration_failures failures in a row raise a problem: red, and the managers get a notice by Telegram and
mail, once; the system's problems (SYSTEM_GROUP) go to the staff channel only. The managers choose the channels in
the admin (StaffNotification.HEALTH); a notice none of them takes goes to the alerts channel (routes()). The next success clears it and tells
them that the operation is restored. Operations count apart, so that stocks sent every two minutes don't hide orders
that fail to come.

Operations with a max_age in OPERATIONS succeed on schedule whatever happens, so not succeeding for longer means that
they stopped. The check_health command, run every two minutes by a systemd timer rather than by Celery, sends a
heartbeat task through each queue (QUEUES), whose success is the queue's, and checks beat and the broker. summary()
shows stale operations as problems right away, and the command raises them and sends the notices itself, so that they
go out while Celery is down. A command that stops running shows as a stale MONITOR, one that never ran as a problem
of the system's group without a MONITOR check. A migration created the checks of the queues and MONITOR, so that the
lists show them.

The backup host can't send mail, and the production server can only add to the restic repository through its
restic-rest-server. Its deploy/backup/maintain.sh leaves the outcome of each job in the repository as a snapshot
tagged maintenance, job:<job> and status:ok or status:failed, with the end of its log. Every BACKUP_INTERVAL the
command reads them through rest-server (read_backups()): a listing that fails counts a failure of BACKUP_REPOSITORY, a
failed job raises a problem with its log, and an ok one is a success dated when the job ran, so that a job which
stops running goes stale like any scheduled operation. Sites without a repository in their .env watch none of this.

certbot renews the sites' Let's Encrypt certificates, and nginx serves a renewed one after its deploy hook reloads it.
When either breaks, the sites stop opening once the certificate expires. The command takes the certificates that the
enabled nginx sites name (NGINX_SITES), asks nginx on this server for each by its name, verifies what it serves as a
browser would, and raises CERTIFICATES when one is refused or near its expiry, well after certbot should have renewed
it. Expiry comes in days, so only the first run of each hour checks them. Servers without such sites, such as a
developer's, watch none of this.

Open admin pages hear of a change of a group's level at once (publish()), and the command publishes every group on
each run, which covers what goes stale with time.
"""
import base64
import binascii
import json
import logging
import os
import re
import socket
import ssl
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import NamedTuple
from urllib.error import HTTPError, URLError

from django.conf import settings
from django.contrib.sites.models import Site
from django.core.mail import send_mail
from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.formats import date_format
from django.views.decorators.debug import sensitive_variables

from celery.exceptions import Ignore, Retry
from constance import config

from shop.models import HealthCheck, ImportRun, Integration, StaffNotification

logger = logging.getLogger('shop')

OK, WARNING, PROBLEM = 'ok', 'warning', 'problem'
LEVELS = (OK, WARNING, PROBLEM)  # by severity
# The colours of the admin's top bar, as its 1C import indicator's, see templates/admin/base_site.html
COLORS = {OK: 'limegreen', WARNING: 'gold', PROBLEM: 'red'}
INTEGRATIONS, SYSTEM_GROUP, QUEUES_GROUP = 'integrations', 'system', 'queues'
# In the order of the top bar's indicators
GROUPS = {INTEGRATIONS: 'Интеграции', SYSTEM_GROUP: 'Система', QUEUES_GROUP: 'Очереди'}
ALL_WELL = {
    INTEGRATIONS: 'Обмен с маркетплейсами и SMS в порядке',
    SYSTEM_GROUP: 'Проверка состояния, оповещения, база данных, резервные копии и сертификаты сайтов в порядке',
    QUEUES_GROUP: 'Очереди Celery в порядке',
}
MAX_ERROR = 4000
# While all is well, a success refreshes last_success_at at most this often
SUCCESS_THROTTLE = timedelta(minutes=1)

TOKEN = 'token'
TOKEN_WARNING = timedelta(days=14)
TOKEN_PROBLEM = timedelta(days=3)
SMS = 'sms'
BROKER = 'celery.broker'
BEAT = 'celery.beat'
BEAT_MAX_AGE = timedelta(minutes=15)
MONITOR = 'monitor'
# Grafana's Watchdog rule always fires, and its webhook beats every five minutes (sewingworld/grafana.py): no beat
# means Grafana or the Prometheus it reads stopped, and with them every alert about the server. Watched from the first
# beat, so that a server without Grafana raises nothing.
GRAFANA = 'grafana.watchdog'
# The database server refuses connections once its slots for ordinary roles are taken, and those are counted across
# all its databases. Shares of them: from the first a problem is raised, below the second it ends, in between a warning.
DB_CONNECTIONS = 'db.connections'
CONNECTIONS_PROBLEM = 0.8
CONNECTIONS_CLEAR = 0.7
CONNECTIONS_LISTED = 10  # holders the text names, most connections first
DOWNLOAD = 'shop.tasks.update_1c_stocks'
IMPORT = 'shop.tasks.import1c'
IMPORT_FRESH = 'import1c.fresh'
# 1C exports about every two hours from 07:40 to 21:40, Moscow time: a problem when none came for IMPORT_GAP, but
# for the night, when the first one may come as late as IMPORT_QUIET_END
IMPORT_GAP = timedelta(hours=4, minutes=30)
IMPORT_QUIET_START, IMPORT_QUIET_END = time(22), time(10)
# Celery's queues and how long each may go without taking a heartbeat: import runs one 1C import at a time, for up
# to two hours
QUEUES = {
    'priority': timedelta(minutes=5),
    'default': timedelta(minutes=30),
    'integrations': timedelta(minutes=30),
    'revalidation': timedelta(minutes=30),
    'import': timedelta(hours=3),
}
QUEUES_OPERATIONS = {f'celery.{queue}' for queue in QUEUES}
# The restic repository that backup_db fills, read through the backup host's restic-rest-server, and the jobs of
# deploy/backup/maintain.sh there with how long each may go without succeeding: their timers are backup_host_timers of
# the Ansible role backup_host, hourly, daily and weekly, and a run may take hours.
BACKUP_REPOSITORY = 'backup.repository'
BACKUP_JOBS = {
    'fresh': ('поступление резервных копий', timedelta(hours=3)),
    'prune': ('удаление старых резервных копий', timedelta(hours=30)),
    'verify': ('проверка восстановления из резервных копий', timedelta(days=8)),
}
BACKUP_OPERATIONS = {BACKUP_REPOSITORY} | {f'backup.{job}' for job in BACKUP_JOBS}
# How often the command reads the repository, and how long a restic command may take
BACKUP_INTERVAL = timedelta(minutes=10)
BACKUP_TIMEOUT = 60
ONEC_OPERATIONS = {DOWNLOAD, IMPORT, IMPORT_FRESH}
# The storefronts' orders in Yandex Metrika's CRM data, see shop/tasks/metrika.py
METRIKA_OPERATIONS = {'shop.tasks.ym_upload_user', 'shop.tasks.ym_upload_order'}
# CDEK's tasks, of its accounts as a whole rather than of an integration
CDEK_OPERATIONS = {'integrations.cdek.tasks.sync_shipment', 'integrations.cdek.tasks.sync_open_shipments',
                   'integrations.cdek.tasks.ensure_webhooks', 'integrations.cdek.tasks.attach_shipment',
                   'integrations.cdek.tasks.register_shipment', 'integrations.cdek.tasks.sync_payouts',
                   'integrations.cdek.tasks.fetch_receipt'}
# The sites' TLS certificates, one check for all of them: those named in the enabled nginx sites, as the Ansible role
# reads them (deploy/ansible/roles/server/tasks/certificates.yml), each asked for by its name, which is its first domain,
# from nginx on this server. certbot renews a certificate with a third of its lifetime left (30 of 90 days, and Let's
# Encrypt's shorter ones in proportion): a warning when a quarter of it is left, a problem with a sixth.
CERTIFICATES = 'tls.certificates'
NGINX_SITES = '/etc/nginx/sites-enabled'
CERTIFICATE_PATH = re.compile(r'/etc/letsencrypt/live/([^/\s;]+)/')
TLS_ADDRESS = ('127.0.0.1', 443)
TLS_TIMEOUT = 10
CERTIFICATE_WARNING, CERTIFICATE_PROBLEM = 1 / 4, 1 / 6
# The runs that check them: the timer runs the command on even minutes, so one run an hour starts in these
CERTIFICATES_MINUTES = 2


class Operation(NamedTuple):
    label: str
    # How long an operation that succeeds on schedule may go without a success
    max_age: timedelta | None = None
    group: str = INTEGRATIONS


OPERATIONS = {
    'integrations.cdek.tasks.sync_shipment': Operation('уведомления о статусах отправлений СДЭК'),
    'integrations.cdek.tasks.sync_open_shipments': Operation('опрос статусов отправлений СДЭК', timedelta(hours=2)),
    'integrations.cdek.tasks.ensure_webhooks': Operation('подписка на уведомления СДЭК', timedelta(hours=13)),
    'integrations.cdek.tasks.attach_shipment': Operation('поиск отправлений СДЭК по номеру'),
    'integrations.cdek.tasks.register_shipment': Operation('регистрация отправлений СДЭК'),
    'integrations.cdek.tasks.sync_payouts': Operation('получение выплат СДЭК', timedelta(hours=13)),
    'integrations.cdek.tasks.fetch_receipt': Operation('получение чеков СДЭК'),
    'integrations.ozon.tasks.get_integration_unfulfilled_orders': Operation('получение заказов', timedelta(minutes=30)),
    'integrations.ozon.tasks.sync_integration_posting': Operation('уведомления о заказах'),
    'integrations.ozon.tasks.notify_product_stocks': Operation('передача остатков'),
    'integrations.wb.tasks.get_integration_new_orders': Operation('получение новых заказов', timedelta(minutes=30)),
    'integrations.wb.tasks.get_integration_detached_orders': Operation('получение неучтённых заказов', timedelta(hours=1)),
    'integrations.wb.tasks.get_integration_order_statuses': Operation('получение статусов заказов'),
    'integrations.wb.tasks.notify_product_stocks': Operation('передача остатков'),
    'integrations.wb.tasks.zero_out_stocks': Operation('обнуление остатков убранных товаров'),
    'integrations.ym.tasks.get_integration_orders': Operation('получение заказов', timedelta(minutes=30)),
    'integrations.ym.tasks.sync_integration_order': Operation('уведомления о заказах'),
    'integrations.ym.tasks.notify_order_status': Operation('передача готовности заказов к отгрузке'),
    'integrations.ym.tasks.notify_product_stocks': Operation('передача остатков'),
    'shop.tasks.ym_upload_user': Operation('передача покупателей в Яндекс Метрику'),
    'shop.tasks.ym_upload_order': Operation('передача заказов в Яндекс Метрику'),
    TOKEN: Operation('срок действия токена API'),
    SMS: Operation('отправка SMS'),
    DOWNLOAD: Operation('загрузка выгрузки 1С с Яндекс.Диска'),
    IMPORT: Operation('импорт 1С'),
    IMPORT_FRESH: Operation('новые выгрузки 1С'),
    BROKER: Operation('брокер Celery (Redis)', group=QUEUES_GROUP),
    BEAT: Operation('запуск задач по расписанию (beat)', group=QUEUES_GROUP),
    MONITOR: Operation('проверка состояния (check_health)', timedelta(minutes=10), SYSTEM_GROUP),
    GRAFANA: Operation('оповещения Grafana', timedelta(minutes=15), SYSTEM_GROUP),
    DB_CONNECTIONS: Operation('подключения к базе данных', group=SYSTEM_GROUP),
    BACKUP_REPOSITORY: Operation('хранилище резервных копий (restic-rest-server)', group=SYSTEM_GROUP),
    CERTIFICATES: Operation('сертификаты TLS сайтов', group=SYSTEM_GROUP),
    # weekly: two updates missed
    'shop.tasks.update_ip_cities': Operation('обновление базы городов по IP-адресам', timedelta(days=15), SYSTEM_GROUP),
    **{f'backup.{job}': Operation(job_label, max_age, SYSTEM_GROUP) for job, (job_label, max_age) in BACKUP_JOBS.items()},
    **{f'celery.{queue}': Operation(f'очередь {queue}', max_age, QUEUES_GROUP) for queue, max_age in QUEUES.items()},
}


def label(operation):
    known = OPERATIONS.get(operation)
    return known.label if known else operation


def group(operation):
    known = OPERATIONS.get(operation)
    return known.group if known else INTEGRATIONS


def operations(group_name):
    return [operation for operation, known in OPERATIONS.items() if known.group == group_name]


def subject(check):
    """
    Whose operation the check's is, for the admin's list: the integration, the SMS provider, 1C, Yandex Metrika, CDEK,
    the backups, or the server for the rest, such as Celery's queues and the database
    """
    if check.integration_id:
        return str(check.integration)
    if check.operation == SMS:
        choices = dict(settings.CONSTANCE_ADDITIONAL_FIELDS['sms_provider_select'][1]['choices'])
        return choices.get(config.sw_sms_provider, config.sw_sms_provider)
    if check.operation in ONEC_OPERATIONS:
        return '1С'
    if check.operation in METRIKA_OPERATIONS:
        return 'Яндекс Метрика'
    if check.operation in CDEK_OPERATIONS:
        return 'СДЭК'
    if check.operation in BACKUP_OPERATIONS:
        return 'резервные копии'
    return 'сервер'


def name(check):
    """ What the check is about, for people """
    operation = label(check.operation)
    return f'{check.integration}, {operation}' if check.integration_id else operation


class IntegrationFailure(Exception):
    """ A failed exchange: the API's message, with the HTTP status and the body of its reply when it had one """
    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def retryable(status):
    """
    Whether an API's error reply with the HTTP status may go well later: a timeout, a rate limit (Yandex's 420 among
    them) or a server error. A marketplace's request raises an OSError for it, which the tasks retry, whatever the body.
    """
    return status in (408, 420, 429) or status >= 500


def read_body(error):
    """ The text of an HTTPError's reply, empty once read """
    try:
        return error.read().decode('utf-8', 'replace').strip()
    except Exception:
        return ''


def describe(exc):
    """ What went wrong, for the managers: the API's reply, the network's error, or ours. Never request headers. """
    if isinstance(exc, IntegrationFailure):
        text = str(exc)
        if exc.status:
            text = f'HTTP {exc.status}: {text}'
        if exc.body and exc.body.strip() != str(exc):
            text += '\n' + exc.body.strip()
    elif isinstance(exc, HTTPError):
        text = f'HTTP {exc.code} {exc.reason}'
        body = read_body(exc)
        if body:
            text += '\n' + body
    elif isinstance(exc, URLError):
        text = f'Нет связи: {exc.reason}'
    elif isinstance(exc, TimeoutError):
        text = 'Нет ответа: истекло время ожидания'
    else:
        text = f'{type(exc).__name__}: {exc}'
    return truncate(text)


def truncate(text):
    return text if len(text) <= MAX_ERROR else text[:MAX_ERROR - 1] + '…'


def watched():
    """ The checks that count: those of enabled integrations, and those without one """
    return HealthCheck.objects.filter(Q(integration__isnull=True) | Q(integration__enabled=True))


def stale_since(check, now):
    """ The last success of a scheduled operation that has gone without one for too long, otherwise None """
    known = OPERATIONS.get(check.operation)
    if known is None or known.max_age is None:
        return None
    since = check.last_success_at or check.created_at
    return since if now - since > known.max_age else None


NEVER_MONITORED = 'Проверка состояния ни разу не запускалась: таймер health_check не работает, оповещений не будет'


def stale_message(check, since):
    when = date_format(timezone.localtime(since), 'd.m.Y H:i')
    if check.operation == MONITOR:
        return f'Проверка состояния не запускалась с {when}: таймер health_check не работает, оповещений не будет'
    if check.operation == GRAFANA:
        return f'Grafana не присылала проверочное оповещение с {when}: Grafana или Prometheus не работают, оповещений о сервере не будет'
    if check.operation in QUEUES_OPERATIONS:
        return f'Очередь не обработала проверочную задачу с {when}: обработчики Celery остановлены или заняты'
    if check.operation in BACKUP_OPERATIONS:
        job = check.operation.removeprefix('backup.')
        return (f'Обслуживание резервных копий ({job}) не завершалось успешно с {when}: таймер db-backup@{job}.timer'
                ' на сервере резервных копий не работает')
    return f'Нет успешного обмена с {when}'


def level(check, now):
    if check.raised_at is not None or stale_since(check, now):
        return PROBLEM
    if check.failures or check.error:
        return WARNING
    return OK


def status_text(check, now):
    """ The check's error, or that it went stale while the command hasn't raised it yet """
    since = stale_since(check, now)
    if since and check.raised_at is None:
        return stale_message(check, since) + (f'\n{check.error}' if check.error else '')
    return check.error


def summary(group_name, now=None):
    """
    The worst level of the group's checks with its colour, and those that aren't ok, worst first, also as the
    indicator's title
    """
    now = now or timezone.now()
    worst, items, seen = OK, [], set()
    for check in watched().filter(operation__in=operations(group_name)).select_related('integration'):
        seen.add(check.operation)
        check_level = level(check, now)
        if check_level == OK:
            continue
        lines = status_text(check, now).splitlines()
        items.append({'name': name(check), 'level': check_level, 'error': lines[0][:200] if lines else ''})
        worst = max(worst, check_level, key=LEVELS.index)
    if group_name == SYSTEM_GROUP and MONITOR not in seen:
        # Without the command's own check, which a migration creates and the command keeps, nothing could go stale
        items.append({'name': label(MONITOR), 'level': PROBLEM, 'error': NEVER_MONITORED})
        worst = PROBLEM
    items.sort(key=lambda item: -LEVELS.index(item['level']))
    title = '\n'.join(f"{item['name']}: {item['error']}" for item in items)
    return {'level': worst, 'color': COLORS[worst], 'title': title or ALL_WELL[group_name], 'problems': items}


def _locked(integration, operation):
    check, created = HealthCheck.objects.get_or_create(integration_id=_pk(integration), operation=operation)
    if created:
        return check
    return HealthCheck.objects.select_for_update().get(pk=check.pk)


def _pk(integration):
    return getattr(integration, 'pk', integration)


def _notice(check, since):
    """ What a notice tells about a check, as Celery can pass it """
    return {
        'integration': check.integration_id, 'operation': check.operation, 'error': check.error,
        'failures': check.failures, 'since': since.isoformat() if since else None,
    }


def publish(group_name):
    """ Tells the open admin pages the group's state, see sewingworld/notifications.py """
    from sewingworld.notifications import publish_status
    publish_status('health', group=group_name, **summary(group_name))


def _publish_change(check, before):
    """ Publishes the check's group once the transaction commits, when its level changed """
    if level(check, timezone.now()) != before:
        transaction.on_commit(lambda: publish(group(check.operation)), robust=True)


def _queue(notices, raised):
    from shop.tasks.admin import notify_health  # the tasks import this module
    transaction.on_commit(lambda: notify_health.delay(notices, raised), robust=True)


def expect(integration, operation):
    """ Starts watching a scheduled operation, so that it goes stale even if it never succeeds """
    HealthCheck.objects.get_or_create(integration_id=_pk(integration), operation=operation)


def record_success(integration, operation, *, notify=True, at=None):
    """
    Clears the check's failures. Returns the notice that a raised problem is gone, queued unless notify is off. at is
    when the operation succeeded, if not now.
    """
    now = timezone.now()
    current = HealthCheck.objects.filter(integration_id=_pk(integration), operation=operation) \
        .values('failures', 'error', 'raised_at', 'last_success_at').first()
    if current and not current['failures'] and not current['error'] and current['raised_at'] is None \
            and current['last_success_at'] and now - current['last_success_at'] < SUCCESS_THROTTLE:
        return None
    with transaction.atomic():
        check = _locked(integration, operation)
        before = level(check, now)
        notice = None
        if check.raised_at is not None:
            notice = _notice(check, check.first_failed_at or check.last_success_at or check.raised_at)
        check.failures = 0
        check.error = ''
        check.first_failed_at = check.raised_at = None
        check.last_success_at = at or now
        check.save()
        _publish_change(check, before)
        if notice and notify:
            _queue([notice], raised=False)
    return notice


def record_failure(integration, operation, error, *, notify=True):
    """ Counts a failure. Returns the notice of the problem it raises, queued unless notify is off. """
    now = timezone.now()
    with transaction.atomic():
        check = _locked(integration, operation)
        before = level(check, now)
        check.failures += 1
        check.error = truncate(error)
        check.last_failed_at = now
        check.first_failed_at = check.first_failed_at or now
        notice = None
        if check.raised_at is None and check.failures >= max(1, config.sw_integration_failures):
            check.raised_at = now
            notice = _notice(check, check.first_failed_at)
        check.save()
        _publish_change(check, before)
        if notice and notify:
            _queue([notice], raised=True)
    return notice


def raise_problem(integration, operation, error, *, notify=True, at=None):
    """
    Raises a problem at once. Returns its notice when it wasn't raised yet, queued unless notify is off. at is when
    the operation failed, if it should be kept.
    """
    now = timezone.now()
    with transaction.atomic():
        check = _locked(integration, operation)
        before = level(check, now)
        check.error = truncate(error)
        check.first_failed_at = check.first_failed_at or at or now
        if at is not None:
            check.last_failed_at = at
        notice = None
        if check.raised_at is None:
            check.raised_at = now
            notice = _notice(check, check.first_failed_at)
        check.save()
        _publish_change(check, before)
        if notice and notify:
            _queue([notice], raised=True)
    return notice


def warn(integration, operation, error):
    """ A warning, which takes back a problem raised earlier, such as for a token replaced with a shorter one """
    with transaction.atomic():
        check = _locked(integration, operation)
        before = level(check, timezone.now())
        check.error = truncate(error)
        check.first_failed_at = check.first_failed_at or timezone.now()
        check.raised_at = None
        check.save()
        _publish_change(check, before)


def _quietly(func, *args):
    """ Health records never break or mask a task's own outcome """
    try:
        func(*args)
    except Exception:
        logger.exception('Could not record the health of %s', args[1] if len(args) > 1 else 'an operation')


def _record_exception(integration, operation, exc):
    record_failure(integration, operation, describe(exc))


class Outcome:
    """ What monitor() gives: fail() counts a failure that raised nothing, such as errors in a reply of HTTP 200 """
    error = None

    def fail(self, error):
        self.error = error


@contextmanager
def monitor(integration, operation):
    """ Records the outcome of an exchange with an outside service, see the module's description """
    outcome = Outcome()
    try:
        yield outcome
    except (Retry, Ignore):
        raise
    except Exception as exc:
        _quietly(_record_exception, integration, operation, exc)
        raise
    else:
        if outcome.error:
            _quietly(record_failure, integration, operation, outcome.error)
        else:
            _quietly(record_success, integration, operation)


def raise_stale(now=None):
    """ Raises the checks that went stale, see stale_since(), and returns their notices to send """
    now = now or timezone.now()
    scheduled = [operation for operation, known in OPERATIONS.items() if known.max_age]
    notices = []
    for candidate in watched().filter(raised_at__isnull=True, operation__in=scheduled):
        if stale_since(candidate, now) is None:
            continue
        with transaction.atomic():
            check = HealthCheck.objects.select_for_update().get(pk=candidate.pk)
            since = stale_since(check, now)
            if check.raised_at is not None or since is None:
                continue
            check.raised_at = now
            error = stale_message(check, since)
            check.error = truncate(error + (f'\nПоследняя ошибка: {check.error}' if check.error else ''))
            check.save()
            notices.append(_notice(check, since))
    return notices


def send_heartbeats():
    """
    Sends a heartbeat through each queue, see QUEUES, without retrying when the broker doesn't take it. Returns the
    notice of a broker problem raised, or of one gone, as (raised, restored).
    """
    from shop.tasks.monitoring import heartbeat  # the tasks import this module

    try:
        for queue, max_age in QUEUES.items():
            # One that waits longer than the queue may doesn't tell anything any more
            heartbeat.apply_async((queue,), queue=queue, expires=max_age.total_seconds(), retry=False)
    except Exception as exc:
        notice = raise_problem(None, BROKER, f'Брокер не принимает задачи: {describe(exc)}', notify=False)
        return [notice] if notice else [], []
    notice = record_success(None, BROKER, notify=False)
    return [], [notice] if notice else []


def check_beat(now=None):
    """ Raises a problem when no periodic task has run for BEAT_MAX_AGE; returns (raised, restored) as above """
    from django_celery_beat.models import PeriodicTask

    now = now or timezone.now()
    last = PeriodicTask.objects.filter(enabled=True, last_run_at__isnull=False).order_by('-last_run_at') \
        .values_list('last_run_at', flat=True).first()
    if last is None:
        return [], []
    if now - last > BEAT_MAX_AGE:
        when = date_format(timezone.localtime(last), 'd.m.Y H:i')
        notice = raise_problem(None, BEAT, f'Задачи по расписанию не запускались с {when}: celery_beat остановлен', notify=False)
        return [notice] if notice else [], []
    notice = record_success(None, BEAT, notify=False)
    return [], [notice] if notice else []


def connection_usage():
    """
    The database server's connection slots that ordinary roles may use, and its client connections by holder:
    (database, role, application_name, count), most first, with '' for the app's own database and role. An ordinary
    role sees these columns of every session, but not the backend_type of others', so a session it can't classify
    counts when it has a database and a role, as background processes have not both. See application_name in
    sewingworld/settings/__init__.py.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('max_connections')::int"
                       " - current_setting('superuser_reserved_connections')::int"
                       " - coalesce(current_setting('reserved_connections', true)::int, 0)")  # PostgreSQL 16
        limit = cursor.fetchone()[0]
        cursor.execute("SELECT CASE WHEN datname = current_database() THEN '' ELSE coalesce(datname, '') END,"
                       " CASE WHEN usename = current_user THEN '' ELSE coalesce(usename, '') END,"
                       " coalesce(application_name, ''), count(*)"
                       " FROM pg_stat_activity"
                       " WHERE backend_type = 'client backend'"
                       " OR (backend_type IS NULL AND datname IS NOT NULL AND usename IS NOT NULL)"
                       " GROUP BY 1, 2, 3 ORDER BY 4 DESC, 1, 2, 3")
        return limit, cursor.fetchall()


def connections_text(limit, holders):
    """ How many slots are taken, then who holds them, other databases and roles named """
    used = sum(holder[-1] for holder in holders)
    lines = [f'Занято {used} из {limit} подключений к серверу базы данных']
    for database, role, application, count in holders[:CONNECTIONS_LISTED]:
        whose = ', '.join(filter(None, (database, role)))
        lines.append(f"{application or 'без имени'}{f' ({whose})' if whose else ''}: {count}")
    if len(holders) > CONNECTIONS_LISTED:
        lines.append(f'остальные: {sum(holder[-1] for holder in holders[CONNECTIONS_LISTED:])}')
    return '\n'.join(lines)


def check_connections(now=None):
    """
    Raises a problem when the connections take CONNECTIONS_PROBLEM of the slots, see connection_usage(), and tells who
    holds them; returns (raised, restored) as above
    """
    try:
        with transaction.atomic():  # a refused query leaves the command's transaction usable
            limit, holders = connection_usage()
    except DatabaseError:
        logger.exception('Could not count the database connections')
        return [], []
    used = sum(holder[-1] for holder in holders)
    text = connections_text(limit, holders)
    if used >= limit * CONNECTIONS_PROBLEM:
        notice = raise_problem(None, DB_CONNECTIONS, text, notify=False)
        return [notice] if notice else [], []
    if used >= limit * CONNECTIONS_CLEAR:
        if HealthCheck.objects.filter(integration=None, operation=DB_CONNECTIONS, raised_at__isnull=False).exists():
            raise_problem(None, DB_CONNECTIONS, text, notify=False)  # still raised, with who holds them now
        else:
            warn(None, DB_CONNECTIONS, text)
        return [], []
    notice = record_success(None, DB_CONNECTIONS, notify=False)
    return [], [notice] if notice else []


def import_deadline(last):
    """ When a 1C import after the one at last is overdue, see IMPORT_GAP """
    deadline = timezone.localtime(last) + IMPORT_GAP
    if deadline.time() >= IMPORT_QUIET_START or deadline.time() < IMPORT_QUIET_END:
        day = deadline.date() if deadline.time() < IMPORT_QUIET_END else deadline.date() + timedelta(days=1)
        deadline = datetime.combine(day, IMPORT_QUIET_END, tzinfo=deadline.tzinfo)
    return deadline


def check_import(now=None):
    """ Raises a problem when no 1C import has succeeded in time, see import_deadline(); returns (raised, restored) """
    now = now or timezone.now()
    last = ImportRun.objects.filter(stage=ImportRun.DONE).values_list('finished_at', flat=True).first()
    if last is None:
        return [], []
    if now > import_deadline(last):
        when = date_format(timezone.localtime(last), 'd.m.Y H:i')
        notice = raise_problem(None, IMPORT_FRESH, f'Нет удачного импорта 1С с {when}: выгрузка не приходит на '
                                                   'Яндекс.Диск, не загружается или не импортируется', notify=False)
        return [notice] if notice else [], []
    notice = record_success(None, IMPORT_FRESH, notify=False)
    return [], [notice] if notice else []


@sensitive_variables()
def token_expiry(token):
    """ The expiry of a JWT, read without verifying it, or None for a token that isn't one """
    try:
        payload = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        return datetime.fromtimestamp(int(claims['exp']), UTC)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError, binascii.Error):
        return None


@sensitive_variables()
def check_tokens(now=None):
    """
    Checks the expiry of the Wildberries API tokens: a warning two weeks ahead, a problem three days ahead. Returns
    the notices of raised problems and of those that are gone, to send.
    """
    now = now or timezone.now()
    raised, restored = [], []
    for integration in Integration.objects.filter(source_site__domain='wildberries.ru', enabled=True, uses_api=True):
        expiry = token_expiry((integration.settings or {}).get('api_key', ''))
        if expiry is None:
            continue
        left = expiry - now
        when = date_format(timezone.localtime(expiry), 'd.m.Y H:i')
        if left <= timedelta(0):
            message = f'Токен API истёк {when}. Выпустите новый в кабинете Wildberries и замените api_key в настройках интеграции.'
        else:
            message = f'Токен API истекает {when}. Выпустите новый в кабинете Wildberries и замените api_key в настройках интеграции.'
        if left < TOKEN_PROBLEM:
            notice = raise_problem(integration, TOKEN, message, notify=False)
            if notice:
                raised.append(notice)
        elif left < TOKEN_WARNING:
            warn(integration, TOKEN, message)
        else:
            notice = record_success(integration, TOKEN, notify=False)
            if notice:
                restored.append(notice)
    return raised, restored


REPOSITORY_PASSWORD = re.compile(r'(://[^/:@\s]+:)[^@\s]+@')


def redact(text):
    """ Hides the password in a rest-server URL, should restic's messages show one """
    return REPOSITORY_PASSWORD.sub(r'\1***@', text)


class BackupFailure(Exception):
    pass


class JobStatus(NamedTuple):
    """ The newest outcome of a maintenance job on the backup host, see the module's description """
    time: datetime
    ok: bool
    host: str
    snapshot: str
    log: str = ''


class BackupState(NamedTuple):
    """ What read_backups() found: the jobs' newest outcomes by job, or why the repository couldn't be read """
    jobs: dict
    error: str = ''


def backups_configured():
    """ Whether the site has a restic repository, which settings/__init__.py loads from .env like backup_db """
    return bool(os.environ.get('RESTIC_REPOSITORY') or os.environ.get('RESTIC_REPOSITORY_FILE'))


@sensitive_variables()
def _restic(*args):
    """ restic's output, read only: without a lock, which an exclusive one of the backup host's prune would refuse """
    cmd = [settings.DB_BACKUP['RESTIC'], '--no-lock', *args]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=BACKUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise BackupFailure(f'Нет ответа: restic {args[0]} не завершился за {BACKUP_TIMEOUT} с') from None
    except OSError as exc:
        raise BackupFailure(f'restic не запускается: {exc}') from None
    if result.returncode:
        messages = '\n'.join(result.stderr.strip().splitlines()[-10:])
        raise BackupFailure(redact(f'restic {args[0]} завершился с кодом {result.returncode}\n{messages}'.strip()))
    return result.stdout


def _newest_jobs(snapshots):
    jobs = {}
    for snapshot in snapshots:
        tags = snapshot.get('tags') or []
        job = next((tag.removeprefix('job:') for tag in tags if tag.startswith('job:')), None)
        when = parse_datetime(snapshot.get('time', ''))
        if job not in BACKUP_JOBS or when is None:
            continue
        if job not in jobs or when > jobs[job].time:
            jobs[job] = JobStatus(when, 'status:ok' in tags, snapshot.get('hostname', ''), snapshot['id'])
    return jobs


def read_backups(now=None):
    """
    The outcomes of the backup host's maintenance jobs, read from the repository through its restic-rest-server, with
    the log of each failure not seen yet; None when the site has no repository or it was read less than
    BACKUP_INTERVAL ago. Outside a transaction, as it may wait for restic for minutes.
    """
    if not backups_configured():
        return None
    now = now or timezone.now()
    checked = HealthCheck.objects.filter(integration=None, operation=BACKUP_REPOSITORY) \
        .values_list('last_success_at', 'last_failed_at').first()
    last = max(filter(None, checked or ()), default=None)
    if last is not None and now - last < BACKUP_INTERVAL:
        return None
    try:
        jobs = _newest_jobs(json.loads(_restic('snapshots', '--json', '--tag', 'maintenance') or '[]'))
    except BackupFailure as exc:
        return BackupState({}, str(exc))
    except ValueError as exc:
        return BackupState({}, f'restic snapshots: непонятный ответ: {exc}')
    seen = dict(HealthCheck.objects.filter(integration=None, operation__in=[f'backup.{job}' for job in jobs])
                .values_list('operation', 'last_failed_at'))
    for job, status in jobs.items():
        last_failed = seen.get(f'backup.{job}')
        if status.ok or (last_failed is not None and status.time <= last_failed):
            continue
        try:
            log = _restic('dump', status.snapshot, '/maintenance.log')
        except BackupFailure as exc:
            log = f'Журнал не прочитан: {exc}'
        jobs[job] = status._replace(log=redact(log))
    return BackupState(jobs)


def job_failure(job, status):
    """ The problem of a failed job: when and where it failed, then the end of its log that fits """
    when = date_format(timezone.localtime(status.time), 'd.m.Y H:i')
    head = f'maintain.sh {job} завершился с ошибкой {when} на {status.host or "сервере резервных копий"}'
    log = status.log.strip()
    room = MAX_ERROR - len(head) - 1
    if len(log) > room:
        log = '…' + log[-(room - 1):]
    return f'{head}\n{log}' if log else head


def check_backups(state, now=None):
    """
    Records what read_backups() found, see the module's description; returns the notices of raised problems and of
    those that are gone, to send
    """
    if state is None:
        return [], []
    now = now or timezone.now()
    for job in BACKUP_JOBS:
        expect(None, f'backup.{job}')
    if state.error:
        notice = record_failure(None, BACKUP_REPOSITORY, state.error, notify=False)
        return [notice] if notice else [], []
    raised, restored = [], []
    notice = record_success(None, BACKUP_REPOSITORY, notify=False)
    if notice:
        restored.append(notice)
    checks = {check.operation: check for check in
              HealthCheck.objects.filter(integration=None, operation__in=[f'backup.{job}' for job in state.jobs])}
    for job, status in state.jobs.items():
        operation = f'backup.{job}'
        check = checks[operation]
        if status.ok:
            if check.last_success_at is not None and status.time <= check.last_success_at:
                continue  # seen
            if now - status.time <= BACKUP_JOBS[job][1]:
                notice = record_success(None, operation, notify=False, at=status.time)
                if notice:
                    restored.append(notice)
            elif check.raised_at is None:
                # A run too old to end a problem, which raise_stale() raises, as if the job had been watched since
                HealthCheck.objects.filter(pk=check.pk).update(last_success_at=status.time)
        elif check.last_failed_at is None or status.time > check.last_failed_at:
            notice = raise_problem(None, operation, job_failure(job, status), notify=False, at=status.time)
            if notice:
                raised.append(notice)
    return raised, restored


def site_certificates(directory=NGINX_SITES):
    """ The names of the Let's Encrypt certificates that the enabled nginx sites serve, see CERTIFICATES """
    names = set()
    try:
        files = sorted(Path(directory).iterdir())
    except OSError:
        return []
    for file in files:
        try:
            text = file.read_text(errors='replace')
        except OSError:
            continue  # a link to a site removed since, or not a file
        for line in text.splitlines():
            names.update(CERTIFICATE_PATH.findall(line.split('#', 1)[0]))
    return sorted(names)


class CertificateFailure(Exception):
    pass


def served_certificate(name, *, address=TLS_ADDRESS, context=None):
    """
    When the certificate that nginx serves for the name was issued and when it expires, verified as a browser would.
    Raises CertificateFailure when nginx serves none that a browser takes, OSError when it doesn't answer.
    """
    context = context or ssl.create_default_context()
    with socket.create_connection(address, timeout=TLS_TIMEOUT) as sock:
        try:
            with context.wrap_socket(sock, server_hostname=name) as tls:
                certificate = tls.getpeercert()
        except ssl.SSLCertVerificationError as exc:
            raise CertificateFailure(f'сертификат не принимается: {exc.verify_message}') from None
        except ssl.SSLError as exc:
            raise CertificateFailure(f'nginx не отдаёт сертификат: {exc.reason or exc}') from None
    return tuple(datetime.fromtimestamp(ssl.cert_time_to_seconds(certificate[field]), UTC)
                 for field in ('notBefore', 'notAfter'))


class CertificateState(NamedTuple):
    """ What read_certificates() found of a certificate: its dates, or why they couldn't be had """
    name: str
    issued: datetime | None = None
    expiry: datetime | None = None
    refused: str = ''  # nginx serves no certificate that a browser takes
    unanswered: str = ''  # nginx didn't answer


def certificates_due(now):
    """ Whether the run checks the certificates: the first of each hour, see CERTIFICATES_MINUTES """
    return now.minute < CERTIFICATES_MINUTES


def read_certificates():
    """ The state of each certificate of the sites, see CERTIFICATES. Outside a transaction, as nginx may be slow. """
    states, context = [], ssl.create_default_context()
    for name in site_certificates():
        try:
            states.append(CertificateState(name, *served_certificate(name, context=context)))
        except CertificateFailure as exc:
            states.append(CertificateState(name, refused=str(exc)))
        except OSError as exc:
            states.append(CertificateState(name, unanswered=f'nginx не отвечает: {exc}'))
    return states


def certificate_level(state, now):
    if state.refused:
        return PROBLEM
    if state.unanswered:
        return WARNING
    left = (state.expiry - now) / (state.expiry - state.issued)
    if left < CERTIFICATE_PROBLEM:
        return PROBLEM
    return WARNING if left < CERTIFICATE_WARNING else OK


def certificates_text(states, now):
    """ The certificates that aren't ok, worst first, and what to do about those that expire """
    lines, expiring = [], False
    for state in sorted(states, key=lambda state: (-LEVELS.index(certificate_level(state, now)), state.name)):
        if certificate_level(state, now) == OK:
            continue
        if state.refused or state.unanswered:
            lines.append(f'{state.name}: {state.refused or state.unanswered}')
            continue
        when = date_format(timezone.localtime(state.expiry), 'd.m.Y H:i')
        lines.append(f'{state.name}: сертификат истекает {when}')
        expiring = True
    if expiring:
        lines.append('Сертификаты не продлеваются: проверьте certbot.timer и «certbot renew» на сервере')
    return '\n'.join(lines)


def check_certificates(states, now=None):
    """
    Records what read_certificates() found: a refused certificate or one near its expiry raises a problem, nginx
    that doesn't answer for one is a warning, as the other checks notice a server that is down. Returns the notices of
    a raised problem and of its end, to send. As one check covers them all, another certificate that fails while it is
    raised only changes its text.
    """
    if not states:
        return [], []
    now = now or timezone.now()
    worst = max((certificate_level(state, now) for state in states), key=LEVELS.index)
    if worst == PROBLEM:
        notice = raise_problem(None, CERTIFICATES, certificates_text(states, now), notify=False)
        return [notice] if notice else [], []
    if worst == WARNING:
        warn(None, CERTIFICATES, certificates_text(states, now))
        return [], []
    notice = record_success(None, CERTIFICATES, notify=False)
    return [], [notice] if notice else []


def _manager_emails(site):
    profile = getattr(site, 'profile', None)
    return profile.manager_emails if profile is not None else ''


class Notice(NamedTuple):
    subject: str
    telegram: str
    mail: str
    recipients: list


def render_notice(notices, raised):
    """
    The texts of a notice about raised problems, or about their end, and who gets its mail: the managers of the
    integrations' channels, and of the main site for those without a channel or an integration. The system's checks
    (SYSTEM_GROUP) are for the staff channel only, neither in the mail nor making one: without other checks, the
    notice has no recipients.
    """
    from shop.tasks.common import get_default_site  # the tasks import this module

    integrations = Integration.objects.select_related('source_site__profile', 'target_site').in_bulk(
        {notice['integration'] for notice in notices if notice['integration'] is not None})
    items = []
    for notice in notices:
        integration = None
        if notice['integration'] is not None:
            integration = integrations.get(notice['integration'])
            if integration is None:
                continue
        since = datetime.fromisoformat(notice['since']) if notice.get('since') else None
        items.append({
            'integration': integration,
            'label': label(notice['operation']),
            'error': notice.get('error', ''),
            'failures': notice.get('failures', 0),
            'since': since,
            'system': group(notice['operation']) == SYSTEM_GROUP,
        })

    mailed = [item for item in items if not item['system']]
    recipients = set()
    for item in mailed:
        emails = _manager_emails(item['integration'].source_site) if item['integration'] else ''
        if not emails:
            try:
                emails = _manager_emails(get_default_site())
            except Site.DoesNotExist:
                pass
        recipients.update(email.strip() for email in emails.split(',') if email.strip())

    if len(mailed) == 1:
        item = mailed[0]
        subject = f'{item["integration"]}, {item["label"]}' if item['integration'] else item['label']
        subject = f'Сбой: {subject}' if raised else f'Восстановлено: {subject}'
    else:
        subject = f'Сбои ({len(mailed)})' if raised else f'Восстановлено ({len(mailed)})'
    context = {'items': items, 'raised': raised, 'now': timezone.now()}
    return Notice(
        subject,
        render_to_string('telegram/health.txt', context),
        render_to_string('mail/shop/health.txt', {**context, 'items': mailed}) if mailed else '',
        sorted(recipients),
    )


def routes(notice):
    """
    Where a notice goes, as checked for StaffNotification.HEALTH: the recipients of its mail, and the Telegram chat it
    is posted to, or None. One that no checked channel takes, such as a notice of the system's checks only, never
    mailed, with mail alone checked, goes to the alerts channel (the staff channel without TELEGRAM_ALERTS_CHAT), so
    that a problem is never left unheard.
    """
    channels = StaffNotification.channels(StaffNotification.HEALTH)
    recipients = notice.recipients if StaffNotification.MAIL in channels else []
    if StaffNotification.TELEGRAM in channels:
        return recipients, settings.TELEGRAM_STAFF_CHAT
    if recipients:
        return recipients, None
    return recipients, settings.TELEGRAM_ALERTS_CHAT or settings.TELEGRAM_STAFF_CHAT


def deliver(notices, raised):
    """
    Sends a notice right away, without Celery, for the check_health command, by the channels of routes(). Returns
    whether at least one of them took it.

    A post that Telegram doesn't take goes to notify_staff, which retries it with backoff (it waits in the queue while
    Celery is down, and says itself when its problems began), unless nothing took the notice of raised problems: the
    command then leaves them unraised, and its next run sends the notice anew, by both channels.
    """
    from sewingworld.telegram import send_message
    from shop.tasks.admin import notify_staff  # the tasks import this module

    if not notices:
        return True
    notice = render_notice(notices, raised)
    recipients, chat = routes(notice)
    delivered = False
    if recipients:
        try:
            send_mail(notice.subject, notice.mail, config.sw_email_from, recipients)
            delivered = True
        except Exception:
            logger.exception('Could not mail a health notice')
    if chat is not None:
        try:
            send_message(notice.telegram, chat)
            delivered = True
        except Exception:
            logger.exception('Could not post a health notice')
            if delivered or not raised:
                try:
                    # as the heartbeats: without retrying, the check never waits for a broker that is down
                    notify_staff.apply_async((notice.telegram, chat), retry=False)
                except Exception:
                    logger.exception('Could not queue a health notice for Telegram')
    return delivered
