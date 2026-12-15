"""
Health, shop/health.py: failures counted per operation and raised as problems, their notices, staleness, Wildberries
token expiry, SMS sending, Celery's queues, broker and beat, the backup host's maintenance, the sites' TLS
certificates, the check_health command and the admin's indicators. The certificates' tests need the openssl command.
"""
import base64
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone as dt_timezone
from importlib import import_module
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from celery.exceptions import Retry
from django_celery_beat.models import IntervalSchedule, PeriodicTask
from django_celery_results.models import TaskResult
from kombu.exceptions import OperationalError
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.contrib.sites.models import Site
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path
from django.utils import timezone

from sewingworld import sms
from sewingworld.models import SiteProfile
from sewingworld.signals import create_task_result_on_publish
from shop import health
from shop.models import HealthCheck, ImportRun, Integration, ShopUser, StaffNotification
from shop.tasks import common
from shop.tasks.admin import notify_health, notify_staff
from shop.tasks.monitoring import heartbeat

from .fixtures import add_marketplace_sites, mock_constance

POLL = 'integrations.ozon.tasks.get_integration_unfulfilled_orders'
STOCKS = 'integrations.ozon.tasks.notify_product_stocks'
WB_ORDERS = 'integrations.wb.tasks.get_integration_new_orders'

urlpatterns = [path('admin/', admin.site.urls)]
# Before HealthTestCase patches them
BACKUPS_CONFIGURED = health.backups_configured
SITE_CERTIFICATES = health.site_certificates
CERTIFICATES_DUE = health.certificates_due


def http_error(status, body):
    return HTTPError('https://api.test/', status, 'Error', {}, BytesIO(body.encode()))


def jwt(expiry):
    """ A token that looks like Wildberries' JWT, unsigned """
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b'=').decode()
    return f"{part({'alg': 'ES256'})}.{part({'exp': int(expiry.timestamp()), 'sid': 'seller'})}.signature"


class HealthTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        # The queues' checks that the migration created when the test database was, see QueuesGroupTests
        HealthCheck.objects.all().delete()
        add_marketplace_sites()
        cls.ozon_site = Site.objects.get(domain='ozon.ru')
        SiteProfile.objects.create(site=cls.ozon_site, manager_emails='ozon@shop.test, boss@shop.test')
        cls.wb_site = Site.objects.get(domain='wildberries.ru')
        SiteProfile.objects.create(site=cls.wb_site)
        cls.ozon = Integration.objects.create(name='Ozon', utm_source='ozon', source_site=cls.ozon_site,
                                              target_site=Site.objects.get_current(), uses_api=True, enabled=True,
                                              settings={})
        cls.wb = Integration.objects.create(name='Wildberries', utm_source='wb', source_site=cls.wb_site,
                                            target_site=Site.objects.get_current(), uses_api=True, enabled=True,
                                            settings={'api_key': 'not-a-jwt'})

    def setUp(self):
        self.config = mock_constance(self)
        self.queued = self.enterContext(patch.object(notify_health, 'delay'))
        self.published = self.enterContext(patch.object(heartbeat, 'apply_async'))
        # Whatever the local .env says, see BackupTests
        self.enterContext(patch('shop.health.backups_configured', return_value=False))
        # Nor the local nginx, see CertificateTests
        self.enterContext(patch('shop.health.site_certificates', return_value=[]))

    def failure(self, operation=POLL, error='HTTP 400: Invalid filter', integration=None):
        with self.captureOnCommitCallbacks(execute=True):
            return health.record_failure(integration or self.ozon, operation, error)

    def success(self, operation=POLL, integration=None):
        with self.captureOnCommitCallbacks(execute=True):
            return health.record_success(integration or self.ozon, operation)

    def check(self, operation=POLL, integration=None):
        return HealthCheck.objects.get(integration=integration or self.ozon, operation=operation)


class FailureTests(HealthTestCase):
    def test_first_failure_warns_and_the_third_raises_once(self):
        self.assertIsNone(self.failure())
        self.assertEqual(health.level(self.check(), timezone.now()), health.WARNING)
        self.assertEqual(health.summary(health.INTEGRATIONS)['level'], health.WARNING)
        self.failure()
        self.queued.assert_not_called()

        notice = self.failure(error='HTTP 401: Token expired')
        check = self.check()
        self.assertEqual((check.failures, check.error), (3, 'HTTP 401: Token expired'))
        self.assertIsNotNone(check.raised_at)
        self.assertEqual(health.level(check, timezone.now()), health.PROBLEM)
        self.queued.assert_called_once_with([notice], True)
        self.assertEqual(notice['since'], check.first_failed_at.isoformat())

        self.failure()
        self.queued.assert_called_once()
        self.assertEqual(health.summary(health.INTEGRATIONS)['level'], health.PROBLEM)

    def test_threshold_is_a_setting(self):
        self.config.sw_integration_failures = 1
        self.assertIsNotNone(self.failure())

    def test_success_clears_and_tells_only_about_a_raised_problem(self):
        self.failure()
        self.assertIsNone(self.success())
        check = self.check()
        self.assertEqual((check.failures, check.error, check.first_failed_at), (0, '', None))
        self.queued.assert_not_called()

        for _ in range(3):
            self.failure()
        self.queued.reset_mock()
        notice = self.success()
        self.queued.assert_called_once_with([notice], False)
        self.assertIsNone(self.check().raised_at)
        self.assertEqual(health.summary(health.INTEGRATIONS)['level'], health.OK)

    def test_operations_count_apart(self):
        for _ in range(2):
            self.failure()
            self.success(STOCKS)
        self.assertIsNotNone(self.failure())
        self.assertEqual(self.check(STOCKS).failures, 0)

    def test_success_while_all_is_well_writes_at_most_once_a_minute(self):
        self.success()
        first = self.check().last_success_at
        self.success()
        self.assertEqual(self.check().last_success_at, first)
        HealthCheck.objects.update(last_success_at=first - timedelta(minutes=2))
        self.success()
        self.assertGreater(self.check().last_success_at, first)

    def test_disabled_integrations_are_left_out(self):
        for _ in range(3):
            self.failure()
        Integration.objects.filter(pk=self.ozon.pk).update(enabled=False)
        self.assertEqual(health.summary(health.INTEGRATIONS), {'level': health.OK, 'color': 'limegreen',
                                                               'title': 'Обмен с маркетплейсами и SMS в порядке', 'problems': []})


class PublishTests(HealthTestCase):
    """ Open admin pages hear of a group's change of level, see sewingworld/notifications.py """

    def setUp(self):
        super().setUp()
        self.status = self.enterContext(patch('sewingworld.notifications.publish_status'))

    def statuses(self):
        return [(call.args[0], call.kwargs['group'], call.kwargs['level']) for call in self.status.call_args_list]

    def test_a_change_of_level_is_published_on_commit(self):
        with self.captureOnCommitCallbacks() as callbacks:
            health.record_failure(self.ozon, POLL, 'HTTP 400: Invalid filter')
            self.status.assert_not_called()
        for callback in callbacks:
            callback()
        self.assertEqual(self.statuses(), [('health', health.INTEGRATIONS, health.WARNING)])

        self.failure()  # still a warning
        self.assertEqual(len(self.statuses()), 1)
        self.failure()  # raised
        self.success()
        self.assertEqual(self.statuses()[1:], [('health', health.INTEGRATIONS, health.PROBLEM),
                                               ('health', health.INTEGRATIONS, health.OK)])

    def test_heartbeats_of_a_healthy_queue_publish_nothing(self):
        with self.captureOnCommitCallbacks(execute=True):
            heartbeat.run('priority')
        self.status.reset_mock()
        HealthCheck.objects.filter(operation='celery.priority').update(last_success_at=timezone.now() - timedelta(minutes=2))
        with self.captureOnCommitCallbacks(execute=True):
            heartbeat.run('priority')
        self.status.assert_not_called()

    def test_command_publishes_every_group(self):
        with patch('sewingworld.telegram.send_message'):
            call_command('check_health', stdout=StringIO())
        self.assertEqual({group for _, group, _ in self.statuses()}, set(health.GROUPS))


class MonitorTests(HealthTestCase):
    def test_records_the_outcome_and_reraises_the_original_exception(self):
        error = health.IntegrationFailure('Token expired', status=401, body='{"detail": "Token expired", "code": 401}')
        with self.assertRaises(health.IntegrationFailure) as raised:
            with health.monitor(self.ozon, POLL):
                raise error
        self.assertIs(raised.exception, error)
        self.assertEqual(self.check().error, 'HTTP 401: Token expired\n{"detail": "Token expired", "code": 401}')

        with health.monitor(self.ozon, POLL):
            pass
        self.assertEqual(self.check().failures, 0)

    def test_fail_counts_a_failure_without_an_exception(self):
        with health.monitor(self.ozon, STOCKS) as outcome:
            outcome.fail('Ozon не принял остатки')
        self.assertEqual((self.check(STOCKS).failures, self.check(STOCKS).error), (1, 'Ozon не принял остатки'))

    def test_celery_retry_is_not_a_failure(self):
        with self.assertRaises(Retry):
            with health.monitor(self.ozon, POLL):
                raise Retry()
        self.assertFalse(HealthCheck.objects.exists())

    def test_a_failing_record_does_not_mask_the_task_outcome(self):
        with patch('shop.health.record_failure', side_effect=RuntimeError('database')), \
                self.assertLogs('shop', 'ERROR'):
            with self.assertRaises(KeyError):
                with health.monitor(self.ozon, POLL):
                    raise KeyError('postings')
        with patch('shop.health.record_success', side_effect=RuntimeError('database')), \
                self.assertLogs('shop', 'ERROR'):
            with health.monitor(self.ozon, POLL):
                pass

    def test_describe(self):
        self.assertEqual(health.describe(http_error(502, '<html>Bad gateway</html>')), 'HTTP 502 Error\n<html>Bad gateway</html>')
        self.assertEqual(health.describe(URLError('Name or service not known')), 'Нет связи: Name or service not known')
        self.assertEqual(health.describe(TimeoutError('timed out')), 'Нет ответа: истекло время ожидания')
        self.assertEqual(health.describe(KeyError('postings')), "KeyError: 'postings'")
        self.assertEqual(health.describe(health.IntegrationFailure('Same', status=400, body='Same')), 'HTTP 400: Same')
        long = health.describe(health.IntegrationFailure('x' * 5000))
        self.assertEqual(len(long), health.MAX_ERROR)
        self.assertTrue(long.endswith('…'))


class NoticeTests(HealthTestCase):
    def test_mail_goes_to_the_channel_managers_and_telegram_through_its_own_task(self):
        for _ in range(3):
            notice = self.failure(error='HTTP 400: {"message": "invalid Statuses[6]"}')
        with patch('shop.tasks.admin.notify_staff.delay') as post:
            notify_health.run([notice], True)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['boss@shop.test', 'ozon@shop.test'])
        self.assertEqual(message.subject, 'Сбой: Ozon, получение заказов')
        self.assertIn('неудачных попыток подряд: 3', message.body)
        self.assertIn('"message": "invalid Statuses[6]"', message.body)  # not HTML-escaped
        text = post.call_args.args[0]
        self.assertIn('Ozon (ozon, example.com): получение заказов', text)
        self.assertIn('сбоев подряд: 3', text)
        self.assertIn('https://admin.sewing-world.ru/admin/shop/healthcheck/', text)

    def test_recovery_and_the_main_site_managers_for_a_channel_without_its_own(self):
        main = Site.objects.get_current()
        SiteProfile.objects.create(site=main, manager_emails='main@shop.test')
        for _ in range(3):
            self.failure(WB_ORDERS, integration=self.wb)
        notice = self.success(WB_ORDERS, integration=self.wb)
        with patch('shop.tasks.common.get_default_site', return_value=main), \
                patch('shop.tasks.admin.notify_staff.delay') as post:
            notify_health.run([notice], False)
        self.assertEqual(mail.outbox[0].to, ['main@shop.test'])
        self.assertEqual(mail.outbox[0].subject, 'Восстановлено: Wildberries, получение новых заказов')
        self.assertIn('Не работала с', post.call_args.args[0])

    def test_the_main_site_managers_as_last_set(self):
        """ Workers run for weeks: a change of the main site's manager emails reaches their next mail """
        main, _ = Site.objects.get_or_create(domain='www.sewing-world.ru', defaults={'name': 'Швейный Мир'})
        SiteProfile.objects.update_or_create(site=main, defaults={'manager_emails': 'old@shop.test'})
        self.assertEqual(common.get_default_site().profile.manager_emails, 'old@shop.test')
        SiteProfile.objects.filter(site=main).update(manager_emails='new@shop.test')
        self.assertEqual(common.get_default_site().profile.manager_emails, 'new@shop.test')

    def test_the_system_is_posted_only_and_left_out_of_the_managers_mail(self):
        main = Site.objects.get_current()
        SiteProfile.objects.create(site=main, manager_emails='main@shop.test')
        self.enterContext(patch('shop.tasks.common.get_default_site', return_value=main))
        system = health.raise_problem(None, health.DB_CONNECTIONS, 'Занято 85 из 100', notify=False)
        with patch('shop.tasks.admin.notify_staff.delay') as post:
            notify_health.run([system], True)
        self.assertEqual(mail.outbox, [])
        self.assertIn('подключения к базе данных', post.call_args.args[0])

        for _ in range(3):
            notice = self.failure()
        with patch('shop.tasks.admin.notify_staff.delay') as post:
            notify_health.run([system, notice], True)
        message = mail.outbox[0]
        self.assertEqual((message.subject, message.to), ('Сбой: Ozon, получение заказов', ['boss@shop.test', 'ozon@shop.test']))
        self.assertNotIn('подключения к базе данных', message.body)
        self.assertIn('подключения к базе данных', post.call_args.args[0])
        self.assertIn('получение заказов', post.call_args.args[0])

    def routed(self, notices, mailed=True, posted=True):
        """ notify_health's mail recipients and the chats it posts to, with the channels checked so """
        StaffNotification.objects.update_or_create(event=StaffNotification.HEALTH,
                                                   defaults={'mail': mailed, 'telegram': posted})
        mail.outbox.clear()
        with patch('shop.tasks.admin.notify_staff.delay') as post:
            notify_health.run(notices, True)
        return [message.to for message in mail.outbox], [call.args[1] for call in post.call_args_list]

    @override_settings(TELEGRAM_STAFF_CHAT='-1001', TELEGRAM_ALERTS_CHAT='-1002')
    def test_managers_choose_the_channels_and_what_none_takes_goes_to_the_alerts_channel(self):
        for _ in range(3):
            notice = self.failure()
        system = health.raise_problem(None, health.DB_CONNECTIONS, 'Занято 85 из 100', notify=False)
        managers = ['boss@shop.test', 'ozon@shop.test']
        self.assertEqual(self.routed([notice]), ([managers], ['-1001']))
        self.assertEqual(self.routed([notice], posted=False), ([managers], []))
        self.assertEqual(self.routed([notice], mailed=False), ([], ['-1001']))
        self.assertEqual(self.routed([notice], mailed=False, posted=False), ([], ['-1002']))
        # The system's notices are never mailed, so with mail alone they go to the alerts channel
        self.assertEqual(self.routed([system], posted=False), ([], ['-1002']))
        with override_settings(TELEGRAM_ALERTS_CHAT=''):
            self.assertEqual(self.routed([notice], mailed=False, posted=False), ([], ['-1001']))

    @override_settings(TELEGRAM_STAFF_CHAT='-1001', TELEGRAM_ALERTS_CHAT='-1002')
    def test_command_posts_to_the_alerts_channel_when_no_channel_is_checked(self):
        StaffNotification.objects.create(event=StaffNotification.HEALTH, mail=False, telegram=False)
        self.success()
        HealthCheck.objects.update(last_success_at=timezone.now() - timedelta(hours=2))
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
        self.assertEqual(mail.outbox, [])
        self.assertEqual(post.call_args.args[1], '-1002')
        self.assertIsNotNone(self.check().raised_at)


class StaleTests(HealthTestCase):
    def setUp(self):
        super().setUp()
        self.success()
        self.long_ago = timezone.now() - timedelta(hours=2)
        HealthCheck.objects.update(last_success_at=self.long_ago)

    def test_indicator_shows_stale_operations_as_problems_without_the_command(self):
        status = health.summary(health.INTEGRATIONS)
        self.assertEqual(status['level'], health.PROBLEM)
        self.assertTrue(status['problems'][0]['error'].startswith('Нет успешного обмена с'))
        # Operations that don't run on schedule never go stale
        HealthCheck.objects.update(operation=STOCKS)
        self.assertEqual(health.summary(health.INTEGRATIONS)['level'], health.OK)

    def test_command_raises_once_and_notifies_without_celery(self):
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
            call_command('check_health', stdout=StringIO())
        self.queued.assert_not_called()
        post.assert_called_once()
        self.assertIn('Нет успешного обмена с', post.call_args.args[0])
        self.assertEqual(len(mail.outbox), 1)
        self.assertIsNotNone(self.check().raised_at)

        # The poller comes back
        notice = self.success()
        self.queued.assert_called_once_with([notice], False)

    def test_command_leaves_problems_unraised_when_nothing_takes_the_notice(self):
        with patch('sewingworld.telegram.send_message', side_effect=OSError('down')), \
                patch('shop.health.send_mail', side_effect=OSError('down')), \
                patch.object(notify_staff, 'apply_async') as retried, self.assertLogs('shop', 'ERROR'):
            with self.assertRaises(CommandError):
                call_command('check_health', stdout=StringIO())
        self.assertIsNone(self.check().raised_at)
        # the next run sends it anew, so a queued post would come twice
        retried.assert_not_called()

    def test_a_post_that_fails_is_retried_by_its_task(self):
        # raised: the mail went, so the command won't send the notice again
        with patch('sewingworld.telegram.send_message', side_effect=OSError('down')), \
                patch.object(notify_staff, 'apply_async') as retried, self.assertLogs('shop', 'ERROR'):
            call_command('check_health', stdout=StringIO())
        self.assertIsNotNone(self.check().raised_at)
        self.assertEqual(len(mail.outbox), 1)
        retried.assert_called_once()
        self.assertIn('Нет успешного обмена с', retried.call_args.args[0][0])
        self.assertIs(retried.call_args.kwargs['retry'], False)

        # restored: never sent again by the command
        Integration.objects.filter(pk=self.wb.pk).update(settings={'api_key': jwt(timezone.now() + timedelta(days=2))})
        with patch('sewingworld.telegram.send_message'):
            call_command('check_health', stdout=StringIO())
        Integration.objects.filter(pk=self.wb.pk).update(settings={'api_key': jwt(timezone.now() + timedelta(days=180))})
        with patch('sewingworld.telegram.send_message', side_effect=OSError('down')), \
                patch('shop.health.send_mail', side_effect=OSError('down')), \
                patch.object(notify_staff, 'apply_async') as retried, self.assertLogs('shop', 'ERROR'):
            call_command('check_health', stdout=StringIO())
        retried.assert_called_once()
        self.assertTrue(retried.call_args.args[0][0].startswith('Восстановлено'))

    def test_a_queue_that_is_down_fails_nothing_more(self):
        with patch('sewingworld.telegram.send_message', side_effect=OSError('down')), \
                patch.object(notify_staff, 'apply_async', side_effect=OperationalError('redis down')), \
                self.assertLogs('shop', 'ERROR') as logs:
            call_command('check_health', stdout=StringIO())
        self.assertIsNotNone(self.check().raised_at)
        self.assertIn('Could not queue a health notice for Telegram', '\n'.join(logs.output))

    def test_dry_run_changes_and_sends_nothing(self):
        out = StringIO()
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', '--dry-run', stdout=out)
        post.assert_not_called()
        self.assertIsNone(self.check().raised_at)
        self.assertIn('Интеграции: problem', out.getvalue())


class TokenTests(HealthTestCase):
    def token_level(self, days):
        Integration.objects.filter(pk=self.wb.pk).update(settings={'api_key': jwt(timezone.now() + timedelta(days=days))})
        with patch('sewingworld.telegram.send_message'):
            call_command('check_health', stdout=StringIO())
        check = self.check(health.TOKEN, self.wb)
        return health.level(check, timezone.now())

    def test_warns_two_weeks_ahead_and_raises_three_days_ahead(self):
        self.assertEqual(self.token_level(30), health.OK)
        self.assertEqual(self.token_level(10), health.WARNING)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.token_level(2), health.PROBLEM)
        self.assertIn('Токен API истекает', self.check(health.TOKEN, self.wb).error)
        self.assertEqual(self.token_level(-1), health.PROBLEM)
        self.assertIn('Токен API истёк', self.check(health.TOKEN, self.wb).error)
        # A new token
        self.assertEqual(self.token_level(180), health.OK)

    def test_keys_that_are_not_jwts_are_skipped(self):
        self.assertIsNone(health.token_expiry('not-a-jwt'))
        self.assertIsNone(health.token_expiry('a.b.c'))
        with patch('sewingworld.telegram.send_message'):
            call_command('check_health', stdout=StringIO())
        self.assertFalse(HealthCheck.objects.filter(operation=health.TOKEN).exists())


class QueueTests(HealthTestCase):
    def setUp(self):
        super().setUp()
        # Notices without an integration go to the managers of the main site
        main = Site.objects.get_current()
        SiteProfile.objects.create(site=main, manager_emails='main@shop.test')
        self.enterContext(patch('shop.tasks.common.get_default_site', return_value=main))

    def run_check(self):
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
        return post

    def test_command_sends_a_heartbeat_through_each_queue(self):
        self.run_check()
        sent = {call.kwargs['queue']: call for call in self.published.call_args_list}
        self.assertEqual(set(sent), set(health.QUEUES))
        self.assertEqual(sent['priority'].args, (('priority',),))
        self.assertEqual(sent['priority'].kwargs['expires'], 300)
        self.assertFalse(sent['priority'].kwargs['retry'])
        # Watched from the start, so that a queue that never takes one goes stale
        self.assertEqual(HealthCheck.objects.filter(integration=None, operation__startswith='celery.').count(), 6)  # and the broker
        self.assertEqual(health.summary(health.QUEUES_GROUP)['level'], health.OK)

    def test_heartbeat_is_the_queue_success(self):
        heartbeat.run('priority')
        self.assertIsNotNone(HealthCheck.objects.get(integration=None, operation='celery.priority').last_success_at)

    def test_a_queue_that_leaves_its_heartbeat_waiting_is_raised(self):
        self.run_check()
        HealthCheck.objects.filter(operation='celery.priority').update(created_at=timezone.now() - timedelta(minutes=6))
        status = health.summary(health.QUEUES_GROUP)
        self.assertEqual(status['level'], health.PROBLEM)
        self.assertTrue(status['title'].startswith('очередь priority: Очередь не обработала проверочную задачу с'))

        post = self.run_check()
        self.assertIn('очередь priority', post.call_args.args[0])
        self.assertEqual((mail.outbox[0].subject, mail.outbox[0].to), ('Сбой: очередь priority', ['main@shop.test']))

        # The workers come back: recovery goes through Celery
        with self.captureOnCommitCallbacks(execute=True):
            heartbeat.run('priority')
        self.queued.assert_called_once()
        self.assertEqual(self.queued.call_args.args[0][0]['operation'], 'celery.priority')

    def test_broker_that_takes_no_task_is_a_problem_at_once_and_its_return_is_told(self):
        self.published.side_effect = OperationalError('Error 111 connecting to localhost:6379. Connection refused.')
        post = self.run_check()
        self.assertIn('брокер Celery (Redis)', post.call_args.args[0])
        self.assertIn('Connection refused', HealthCheck.objects.get(operation=health.BROKER).error)

        self.published.side_effect = None
        post = self.run_check()
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))
        self.assertEqual(health.level(HealthCheck.objects.get(operation=health.BROKER), timezone.now()), health.OK)

    def test_beat_that_runs_nothing_for_a_while_is_a_problem(self):
        schedule = IntervalSchedule.objects.create(every=5, period=IntervalSchedule.MINUTES)
        task = PeriodicTask.objects.create(name='poll', task='integrations.ozon.tasks.get_unfulfilled_orders', interval=schedule,
                                           last_run_at=timezone.now() - timedelta(minutes=20))
        post = self.run_check()
        self.assertIn('celery_beat остановлен', post.call_args.args[0])
        task.last_run_at = timezone.now()
        task.save()
        post = self.run_check()
        self.assertIn('запуск задач по расписанию', post.call_args.args[0])
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))

    def test_a_check_that_stops_running_shows(self):
        self.run_check()
        HealthCheck.objects.filter(operation=health.MONITOR).update(last_success_at=timezone.now() - timedelta(minutes=20))
        status = health.summary(health.SYSTEM_GROUP)
        self.assertEqual(status['level'], health.PROBLEM)
        self.assertIn('Проверка состояния не запускалась', status['title'])

    def test_a_check_that_never_ran_shows(self):
        status = health.summary(health.SYSTEM_GROUP)
        self.assertEqual(status['level'], health.PROBLEM)
        self.assertEqual(status['title'], f'проверка состояния (check_health): {health.NEVER_MONITORED}')
        self.run_check()
        self.assertEqual(health.summary(health.SYSTEM_GROUP)['level'], health.OK)
        # The other groups have no such check
        self.assertEqual(health.summary(health.INTEGRATIONS)['level'], health.OK)

    def test_heartbeat_has_no_task_result_rows(self):
        create_task_result_on_publish(headers={'task': 'shop.tasks.heartbeat', 'id': 'h1', 'argsrepr': '', 'kwargsrepr': ''})
        create_task_result_on_publish(headers={'task': 'shop.tasks.send_message', 'id': 't1', 'argsrepr': '', 'kwargsrepr': ''})
        self.assertEqual(list(TaskResult.objects.values_list('task_id', flat=True)), ['t1'])
        self.assertTrue(heartbeat.ignore_result)


class QueuesGroupTests(TestCase):
    """ The queues' checks exist before check_health first runs, so that the admin's list shows them """

    def test_migration_creates_the_checks_of_the_group(self):
        migration = import_module('shop.migrations.0280_queue_health_checks')
        metrika = import_module('shop.migrations.0293_metrika_health_checks')  # tested in test_metrika.py
        created = set(HealthCheck.objects.filter(integration=None).exclude(operation__in=metrika.OPERATIONS).values_list('operation', flat=True))
        self.assertEqual(created, set(migration.OPERATIONS))
        self.assertIn(health.MONITOR, created)
        # Queues added since are the command's to create. MONITOR has moved to the system's group.
        self.assertLessEqual(created, set(health.operations(health.QUEUES_GROUP)) | {health.MONITOR})
        self.assertEqual(health.group(health.MONITOR), health.SYSTEM_GROUP)


class ConnectionTests(HealthTestCase):
    """ The database server's connections near its limit, check_connections() """

    def setUp(self):
        super().setUp()
        main = Site.objects.get_current()
        SiteProfile.objects.create(site=main, manager_emails='main@shop.test')
        self.enterContext(patch('shop.tasks.common.get_default_site', return_value=main))

    def holding(self, uwsgi, uvicorn=0):
        holders = [('', '', 'uwsgi', uwsgi), ('', '', 'uvicorn admin', uvicorn), ('other', 'other', 'psql', 1)]
        return patch('shop.health.connection_usage', return_value=(100, [holder for holder in holders if holder[-1]]))

    def run_check(self):
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
        return post

    def check(self):
        return HealthCheck.objects.get(integration=None, operation=health.DB_CONNECTIONS)

    def test_counts_the_server_connections_by_name(self):
        limit, holders = health.connection_usage()
        self.assertGreater(limit, 0)
        # The test's own connection, named by the settings and in the app's database and role
        self.assertIn(('', '', 'manage.py test'), [holder[:3] for holder in holders])

    def test_text_names_other_databases_and_roles_and_sums_the_rest(self):
        holders = [('', '', 'uwsgi', 20), ('shop2', 'other', 'psql', 3)] + [('', '', f'app {n}', 1) for n in range(10)]
        self.assertEqual(health.connections_text(100, holders).splitlines(), [
            'Занято 33 из 100 подключений к серверу базы данных', 'uwsgi: 20', 'psql (shop2, other): 3',
            *[f'app {n}: 1' for n in range(8)], 'остальные: 2'])

    def test_near_the_limit_is_raised_with_its_holders_and_the_end_told(self):
        with self.holding(50):
            self.run_check()
        self.assertEqual(health.level(self.check(), timezone.now()), health.OK)

        with self.holding(50, uvicorn=24):  # 75 of 100: a warning, no notice
            post = self.run_check()
        self.assertNotIn('подключения к базе данных', post.call_args.args[0] if post.called else '')
        self.assertEqual(health.level(self.check(), timezone.now()), health.WARNING)

        with self.holding(50, uvicorn=34):
            post = self.run_check()
        self.assertIn('Занято 85 из 100', post.call_args.args[0])
        self.assertIn('uvicorn admin: 34', post.call_args.args[0])
        self.assertEqual(mail.outbox, [])  # the system's, for the staff channel only
        self.assertEqual(health.summary(health.SYSTEM_GROUP)['problems'][0]['error'],
                         'Занято 85 из 100 подключений к серверу базы данных')

        with self.holding(50, uvicorn=24):  # still raised, with who holds them now, and told once
            post = self.run_check()
        self.assertIsNotNone(self.check().raised_at)
        self.assertIn('uvicorn admin: 24', self.check().error)
        post.assert_not_called()

        with self.holding(50, uvicorn=5):
            post = self.run_check()
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))
        self.assertEqual(health.level(self.check(), timezone.now()), health.OK)

    def test_a_refused_count_leaves_the_other_checks_alone(self):
        def refused():
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1 / 0')

        with patch('shop.health.connection_usage', side_effect=refused), self.assertLogs('shop', 'ERROR'):
            self.assertEqual(health.check_connections(), ([], []))
        self.assertEqual(HealthCheck.objects.count(), 0)  # the transaction it ran in is still usable


class SmsTests(HealthTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('sewingworld.sms.config', new=Mock(sw_sms_provider='smsru')))
        self.client = self.enterContext(patch('sewingworld.sms.smsru.Client')).return_value

    def send(self, code, descr='Сообщение принято к отправке'):
        self.client.send.return_value = {'code': code, 'descr': descr, 'msg': '201-123'}
        return sms.send_sms('+79161234567', 'Код для доступа на сайт: 1234')

    def check(self):
        return HealthCheck.objects.get(integration=None, operation=health.SMS)

    def test_provider_failures_raise_and_count(self):
        for _ in range(3):
            with self.assertRaisesRegex(sms.SmsFailure, 'sms.ru 201: Не хватает средств'),                     self.captureOnCommitCallbacks(execute=True):
                self.send(201, 'Не хватает средств на лицевом счету')
        self.assertEqual((self.check().failures, self.check().error), (3, 'SmsFailure: sms.ru 201: Не хватает средств на лицевом счету'))
        self.queued.assert_called_once()
        self.assertEqual(health.summary(health.INTEGRATIONS)['problems'][0]['name'], 'отправка SMS')

        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.send(100)['code'], 100)
        self.assertEqual(self.check().failures, 0)
        self.assertEqual(self.queued.call_count, 2)  # restored

    def test_errors_about_the_recipient_are_not_the_provider(self):
        # a wrong number, a foreign one (+7 7xx of Kazakhstan), sms.ru's stop-list, too many codes to the number
        for code in (202, 214, 215, 233):
            with self.subTest(code=code):
                self.assertEqual(self.send(code, 'Отказ')['code'], code)
                self.assertEqual(self.check().failures, 0)

    def test_connection_errors_count(self):
        self.client.send.side_effect = URLError('timed out')
        with self.assertRaises(URLError):
            sms.send_sms('+79161234567', 'Текст')
        self.assertEqual(self.check().error, 'Нет связи: timed out')


class ImportFreshnessTests(HealthTestCase):
    """ 1C exports about every two hours by day, see health.import_deadline() """

    def at(self, text):
        return timezone.make_aware(datetime.strptime(text, '%d.%m.%Y %H:%M'))

    def test_deadline(self):
        for last, deadline in (
            ('27.11.2026 11:40', '27.11.2026 16:10'),  # by day, two imports missed and some more
            ('27.11.2026 21:40', '28.11.2026 10:00'),  # the night's gap ends at 10:00, the first comes at about 07:40
            ('27.11.2026 19:40', '28.11.2026 10:00'),
            ('28.11.2026 07:40', '28.11.2026 12:10'),
        ):
            with self.subTest(last=last):
                self.assertEqual(health.import_deadline(self.at(last)), self.at(deadline))

    def test_no_import_in_time_is_raised_and_the_next_one_clears(self):
        run = ImportRun.objects.create(file='stock.csv', stage=ImportRun.DONE, finished_at=self.at('27.11.2026 11:40'))
        self.assertEqual(health.check_import(self.at('27.11.2026 16:00')), ([], []))
        raised, _ = health.check_import(self.at('27.11.2026 16:20'))
        self.assertEqual(raised[0]['operation'], health.IMPORT_FRESH)
        self.assertIn('Нет удачного импорта 1С с 27.11.2026 11:40', raised[0]['error'])
        run.finished_at = self.at('27.11.2026 16:30')
        run.save()
        _, restored = health.check_import(self.at('27.11.2026 16:40'))
        self.assertEqual(restored[0]['operation'], health.IMPORT_FRESH)

    def test_nothing_before_the_first_import(self):
        self.assertEqual(health.check_import(), ([], []))


@override_settings(ROOT_URLCONF=__name__)
class AdminTests(HealthTestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.superuser = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        self.superuser.is_verified = lambda: True  # as the OTP middleware sets it
        health.record_success(None, health.MONITOR, notify=False)  # check_health runs

    def request(self, user, url='/admin/'):
        request = self.factory.get(url)
        request.user = user
        return request

    def test_checks_are_in_the_system_tab(self):
        response = admin.site.index(self.request(self.superuser))
        tabs = {tab['id']: [app['app_label'] for app in tab['apps']] for tab in response.context_data['tabs']}
        self.assertIn('monitoring', tabs['system'])
        self.assertEqual(tabs['system'][tabs['system'].index('errors') + 1], 'monitoring')
        shop = next(app for app in response.context_data['app_list'] if app['app_label'] == 'shop')
        self.assertFalse({'HealthCheck', 'StaffNotification'} & {model['object_name'] for model in shop['models']})
        monitoring = next(app for app in response.context_data['app_list'] if app['app_label'] == 'monitoring')
        self.assertCountEqual([model['object_name'] for model in monitoring['models']],
                              ['HealthCheck', 'ImportRun', 'StaffNotification'])

    def test_top_bar_shows_the_level_and_the_problems(self):
        for _ in range(3):
            self.failure(error='HTTP 401: Token expired')
        content = admin.site.index(self.request(self.superuser)).render().content.decode()
        self.assertIn('id="health_integrations" data-group="integrations" title="Ozon, получение заказов: HTTP 401: Token expired"', content)
        # The indicator's colour, and the name as a link without it, which hovering underlines
        self.assertIn('class="sw-level" style="color: red">&#9670;</span> <a href="/admin/shop/healthcheck/?group=integrations">Интеграции</a>', content)
        self.assertIn('id="health_queues" data-group="queues" title="Очереди Celery в порядке"', content)
        self.assertIn('?group=queues', content)
        # The system's indicator comes before the queues'
        system = content.index('id="health_system" data-group="system" title="Проверка состояния, оповещения, база данных, резервные копии и сертификаты сайтов в порядке"')
        self.assertLess(content.index('id="health_integrations"'), system)
        self.assertLess(system, content.index('id="health_queues"'))
        self.assertIn('<a href="/admin/shop/healthcheck/?group=system">Система</a>', content)
        # The 1C import's name links to its runs, without the date
        self.assertIn('<a href="/admin/shop/importrun/"><span class="sw-wide">Актуализация склада</span><span class="sw-narrow">Склад</span></a>: <span id="import1c_date">', content)

    def test_status_view_needs_the_view_permission(self):
        model_admin = admin.site._registry[HealthCheck]
        self.failure()
        response = model_admin.status_view(self.request(self.superuser))
        levels = {group: status['level'] for group, status in json.loads(response.content).items()}
        self.assertEqual(levels, {health.INTEGRATIONS: health.WARNING, health.SYSTEM_GROUP: health.OK,
                                  health.QUEUES_GROUP: health.OK})

        staff = ShopUser.objects.create(phone='+79990000001', is_staff=True)
        staff.is_verified = lambda: True
        content = admin.site.index(self.request(staff)).render().content.decode()
        self.assertNotIn('class="sw-health"', content)
        self.assertNotIn('/admin/shop/importrun/', content)
        with self.assertRaises(PermissionDenied):
            model_admin.status_view(self.request(staff))

        staff.user_permissions.add(Permission.objects.get(codename='view_healthcheck'))
        staff = ShopUser.objects.get(pk=staff.pk)
        staff.is_verified = lambda: True
        self.assertEqual(model_admin.status_view(self.request(staff)).status_code, 200)

    def test_list_names_the_integration_the_sms_provider_or_1c(self):
        model_admin = admin.site._registry[HealthCheck]
        self.failure()
        self.config.sw_sms_provider = 'smsru'
        checks = {check.operation: check for check in (
            self.check(), HealthCheck.objects.create(operation=health.SMS),
            HealthCheck.objects.create(operation=health.IMPORT), HealthCheck.objects.get(operation=health.MONITOR))}
        self.assertEqual({operation: model_admin.subject(check) for operation, check in checks.items()},
                         {POLL: 'Ozon', health.SMS: 'sms.ru', health.IMPORT: '1С', health.MONITOR: 'сервер'})
        self.config.sw_sms_provider = 'sms_uslugi'
        self.assertEqual(model_admin.subject(checks[health.SMS]), 'смс-услуги')
        content = model_admin.changelist_view(self.request(self.superuser, '/admin/shop/healthcheck/')).render().content.decode()
        self.assertRegex(content, r'<th class="field-subject"><a href="[^"]+">смс-услуги</a></th>')

    def test_reset_clears_a_check(self):
        for _ in range(3):
            self.failure()
        model_admin = admin.site._registry[HealthCheck]
        with patch.object(model_admin, 'message_user'):
            model_admin.reset(self.request(self.superuser), HealthCheck.objects.all())
        self.assertEqual(health.level(self.check(), timezone.now()), health.OK)


@override_settings(GRAFANA_WEBHOOK_TOKEN='grafana-token')
class GrafanaWatchdogTests(HealthTestCase):
    URL = '/integrations/grafana/watchdog/'

    def beat(self, status='firing', alertname='Watchdog', token='grafana-token'):
        payload = {'status': status, 'alerts': [{'status': status, 'labels': {'alertname': alertname}}]}
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.URL, json.dumps(payload), content_type='application/json',
                                    HTTP_AUTHORIZATION=f'Bearer {token}')

    def grafana(self):
        return HealthCheck.objects.filter(operation=health.GRAFANA).first()

    def test_a_beat_is_the_success_and_starts_the_watch(self):
        self.assertIsNone(self.grafana())  # a server without Grafana has nothing to go stale
        self.assertEqual(self.beat().status_code, 204)
        self.assertEqual(health.level(self.grafana(), timezone.now()), health.OK)

    def test_other_notifications_are_no_beat(self):
        self.assertEqual(self.beat(status='resolved').status_code, 204)
        self.assertEqual(self.beat(alertname='DatasourceError').status_code, 204)
        self.assertEqual(self.beat(token='other').status_code, 403)
        self.assertIsNone(self.grafana())
        bad = self.client.post(self.URL, '{not json', content_type='application/json',
                               HTTP_AUTHORIZATION='Bearer grafana-token')
        self.assertEqual(bad.status_code, 400)

    def test_alerts_webhook_takes_a_stray_watchdog_for_a_beat_and_posts_nothing(self):
        payload = {'status': 'firing', 'message': 'Watchdog',
                   'alerts': [{'status': 'firing', 'labels': {'alertname': 'Watchdog'}}]}
        with patch('shop.tasks.admin.notify_alerts.delay') as queued, \
                override_settings(TELEGRAM_ALERTS_CHAT='-1002'), self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/integrations/grafana/', json.dumps(payload), content_type='application/json',
                                        HTTP_AUTHORIZATION='Bearer grafana-token')
        self.assertEqual(response.status_code, 204)
        queued.assert_not_called()
        self.assertIsNotNone(self.grafana().last_success_at)

    def test_beats_that_stop_are_raised_by_the_command_and_their_return_told(self):
        self.beat()
        HealthCheck.objects.filter(operation=health.GRAFANA).update(
            last_success_at=timezone.now() - timedelta(minutes=16))
        problems = health.summary(health.SYSTEM_GROUP)['problems']
        self.assertIn('Grafana не присылала проверочное оповещение', next(
            item['error'] for item in problems if item['name'] == 'оповещения Grafana'))
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
        self.assertIn('оповещения Grafana', post.call_args.args[0])
        self.assertIsNotNone(self.grafana().raised_at)

        self.beat()  # Grafana is back
        self.assertIsNone(self.grafana().raised_at)
        self.queued.assert_called_once()
        self.assertEqual(self.queued.call_args.args[0][0]['operation'], health.GRAFANA)


def maintenance(job, ok=True, ago=timedelta(minutes=5), snapshot=None):
    """ A status snapshot of maintain.sh as restic lists it, with nanoseconds and the backup host's offset """
    time = (timezone.now() - ago).astimezone(dt_timezone(timedelta(hours=3)))
    return {
        'id': snapshot or f'{job}{int(time.timestamp())}', 'hostname': 'uno', 'paths': ['/maintenance.log'],
        'time': time.strftime('%Y-%m-%dT%H:%M:%S.%f') + '789+03:00',
        'tags': ['maintenance', f'job:{job}', f'status:{"ok" if ok else "failed"}'],
    }


class FakeRestic:
    """ restic for shop.health: the snapshots it lists, the logs it dumps by snapshot, or a failure """
    def __init__(self):
        self.snapshots, self.logs, self.calls = [], {}, []
        self.fail = self.dump_fail = None

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        command = cmd[2]
        fail = self.fail or (self.dump_fail if command == 'dump' else None)
        if isinstance(fail, Exception):
            raise fail
        if fail:
            return subprocess.CompletedProcess(cmd, 1, '', fail)
        if command == 'snapshots':
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.snapshots), '')
        return subprocess.CompletedProcess(cmd, 0, self.logs.get(cmd[3], ''), '')

    def dumps(self):
        return [cmd for cmd in self.calls if cmd[2] == 'dump']


class BackupTests(HealthTestCase):
    """ The backup host's maintenance, read from the repository by check_health, see the description of shop/health.py """

    def setUp(self):
        super().setUp()
        self.enterContext(patch('shop.health.backups_configured', return_value=True))
        self.restic = FakeRestic()
        self.enterContext(patch('shop.health.subprocess.run', self.restic))
        main = Site.objects.get_current()
        SiteProfile.objects.create(site=main, manager_emails='main@shop.test')
        self.enterContext(patch('shop.tasks.common.get_default_site', return_value=main))

    def run_check(self, later=True):
        """ check_health, the repository's last reading moved back past BACKUP_INTERVAL first """
        if later:
            past = timezone.now() - health.BACKUP_INTERVAL - timedelta(minutes=1)
            for field in ('last_success_at', 'last_failed_at'):
                HealthCheck.objects.filter(operation=health.BACKUP_REPOSITORY, **{f'{field}__isnull': False}) \
                    .update(**{field: past})
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
        return post

    def job(self, job):
        return HealthCheck.objects.get(integration=None, operation=f'backup.{job}')

    def test_only_a_site_with_a_repository_watches_the_backups(self):
        with patch.dict(os.environ, {'RESTIC_REPOSITORY': '', 'RESTIC_REPOSITORY_FILE': ''}):
            self.assertFalse(BACKUPS_CONFIGURED())
        with patch.dict(os.environ, {'RESTIC_REPOSITORY': 'rest:https://uno:8000/sworld/'}):
            self.assertTrue(BACKUPS_CONFIGURED())
        with patch('shop.health.backups_configured', return_value=False):
            self.run_check()
        self.assertEqual(self.restic.calls, [])
        self.assertFalse(HealthCheck.objects.filter(operation__in=health.BACKUP_OPERATIONS).exists())

    def test_outcomes_are_successes_dated_when_the_jobs_ran(self):
        fresh = maintenance('fresh', ago=timedelta(minutes=40))
        self.restic.snapshots = [maintenance('fresh', ago=timedelta(hours=2)), fresh,
                                 maintenance('prune', ago=timedelta(hours=5)), maintenance('verify', ago=timedelta(days=2)),
                                 # not maintain.sh's
                                 {**maintenance('other'), 'tags': ['maintenance', 'job:other', 'status:failed']}]
        self.run_check()
        self.assertEqual(self.restic.calls, [['restic', '--no-lock', 'snapshots', '--json', '--tag', 'maintenance']])
        self.assertEqual(self.job('fresh').last_success_at, datetime.fromisoformat(fresh['time'][:26] + '+03:00'))
        self.assertEqual(health.summary(health.SYSTEM_GROUP)['level'], health.OK)
        self.assertEqual(health.level(HealthCheck.objects.get(operation=health.BACKUP_REPOSITORY), timezone.now()), health.OK)
        self.assertEqual(health.subject(self.job('verify')), 'резервные копии')

    def test_the_repository_is_read_every_ten_minutes(self):
        self.run_check()
        self.run_check(later=False)
        self.assertEqual(len(self.restic.calls), 1)
        self.run_check()
        self.assertEqual(len(self.restic.calls), 2)

    def test_a_failed_job_is_raised_with_its_log_once_and_its_return_told(self):
        failed = maintenance('fresh', ok=False, snapshot='f1')
        self.restic.snapshots = [maintenance('fresh', ago=timedelta(hours=1)), failed]
        self.restic.logs['f1'] = 'sworld has no database snapshots\n'
        post = self.run_check()
        self.assertEqual(self.restic.dumps(), [['restic', '--no-lock', 'dump', 'f1', '/maintenance.log']])
        self.assertEqual(mail.outbox, [])  # the system's, for the staff channel only
        self.assertIn('поступление резервных копий', post.call_args.args[0])
        self.assertIn('sworld has no database snapshots', post.call_args.args[0])
        error = self.job('fresh').error
        self.assertTrue(error.startswith('maintain.sh fresh завершился с ошибкой '), error)
        self.assertTrue(error.endswith(' на uno\nsworld has no database snapshots'), error)
        self.assertEqual(health.summary(health.SYSTEM_GROUP)['level'], health.PROBLEM)

        # The same failure is neither read nor told again
        post = self.run_check()
        self.assertEqual(len(self.restic.dumps()), 1)
        post.assert_not_called()

        self.restic.snapshots.append(maintenance('fresh', ago=timedelta(0)))
        post = self.run_check()
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))
        self.assertIn('поступление резервных копий', post.call_args.args[0])
        self.assertEqual(mail.outbox, [])
        self.assertIsNone(self.job('fresh').raised_at)

    def test_a_log_that_cannot_be_read_still_raises_the_failure(self):
        self.restic.snapshots = [maintenance('verify', ok=False, snapshot='v1')]
        self.restic.dump_fail = 'Fatal: unable to load snapshot v1'
        self.run_check()
        self.assertIn('Журнал не прочитан: restic dump завершился с кодом 1\nFatal: unable to load snapshot v1',
                      self.job('verify').error)
        self.assertIsNotNone(self.job('verify').raised_at)

    def test_a_long_log_keeps_its_end(self):
        status = health.JobStatus(timezone.now(), False, 'uno', 'x', 'начало\n' + 'x' * 5000 + '\nконец')
        error = health.job_failure('verify', status)
        self.assertEqual(len(error), health.MAX_ERROR)
        self.assertTrue(error.startswith('maintain.sh verify завершился с ошибкой'))
        self.assertNotIn('начало', error)
        self.assertTrue(error.endswith('конец'))

    def test_a_job_that_stops_running_is_raised_from_its_last_run(self):
        self.restic.snapshots = [maintenance('fresh', ago=timedelta(hours=4)), maintenance('prune'),
                                 maintenance('verify')]
        post = self.run_check()
        self.assertIn('Обслуживание резервных копий (fresh) не завершалось успешно с', post.call_args.args[0])
        self.assertIn('db-backup@fresh.timer', post.call_args.args[0])
        self.assertIsNotNone(self.job('fresh').raised_at)

        # Read again, the same run neither ends the problem nor tells it again
        post = self.run_check()
        post.assert_not_called()
        self.assertIsNotNone(self.job('fresh').raised_at)

        self.restic.snapshots.append(maintenance('fresh'))
        post = self.run_check()
        self.assertIn('поступление резервных копий', post.call_args.args[0])
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))
        self.assertIsNone(self.job('fresh').raised_at)

    def test_a_job_that_never_reports_goes_stale_from_the_first_reading(self):
        self.run_check()
        self.assertEqual(health.summary(health.SYSTEM_GROUP)['level'], health.OK)
        HealthCheck.objects.filter(operation='backup.fresh').update(created_at=timezone.now() - timedelta(hours=4))
        problems = health.summary(health.SYSTEM_GROUP)['problems']
        self.assertEqual([item['name'] for item in problems], ['поступление резервных копий'])

    def test_a_repository_that_cannot_be_read_is_raised_after_failures_without_its_password(self):
        self.restic.fail = ('Fatal: unable to open config file: Stat: Get "https://sworld:s3cret@uno.test:8000/sworld/config":'
                            ' dial tcp 192.0.2.1:8000: connect: connection refused')
        self.run_check()
        self.run_check()
        repository = HealthCheck.objects.get(operation=health.BACKUP_REPOSITORY)
        self.assertEqual(health.level(repository, timezone.now()), health.WARNING)
        post = self.run_check()
        self.assertIn('хранилище резервных копий (restic-rest-server)', post.call_args.args[0])
        repository.refresh_from_db()
        self.assertIsNotNone(repository.raised_at)
        self.assertNotIn('s3cret', repository.error)
        self.assertIn('https://sworld:***@uno.test:8000/', repository.error)
        self.assertTrue(repository.error.startswith('restic snapshots завершился с кодом 1\nFatal: unable to open config'))
        # The jobs are only watched, unread
        self.assertEqual(health.level(self.job('fresh'), timezone.now()), health.OK)

        self.restic.fail = None
        post = self.run_check()
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))

    def test_a_restic_that_hangs_or_is_missing(self):
        self.restic.fail = subprocess.TimeoutExpired(['restic'], health.BACKUP_TIMEOUT)
        self.run_check()
        self.assertEqual(HealthCheck.objects.get(operation=health.BACKUP_REPOSITORY).error,
                         'Нет ответа: restic snapshots не завершился за 60 с')
        self.restic.fail = FileNotFoundError(2, 'No such file or directory', 'restic')
        self.run_check()
        self.assertIn('restic не запускается', HealthCheck.objects.get(operation=health.BACKUP_REPOSITORY).error)


class TLSServer:
    """ A TLS server on a free local port with a self-signed certificate for site.test, valid for 30 days """

    def __init__(self):
        self.directory = tempfile.TemporaryDirectory()
        self.certificate = Path(self.directory.name) / 'cert.pem'
        key = Path(self.directory.name) / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
                        '-keyout', key, '-out', self.certificate, '-days', '30', '-subj', '/CN=site.test',
                        '-addext', 'subjectAltName=DNS:site.test'], check=True, capture_output=True)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.certificate, key)
        self.socket = socket.create_server(('127.0.0.1', 0))
        self.address = self.socket.getsockname()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                client, _ = self.socket.accept()
            except OSError:
                return  # closed
            try:
                with self.context.wrap_socket(client, server_side=True):
                    pass
            except OSError:
                pass  # the client refused the certificate

    def close(self):
        self.socket.close()
        self.directory.cleanup()


class CertificateTests(HealthTestCase):
    """ The sites' TLS certificates, read_certificates() and check_certificates() """

    def setUp(self):
        super().setUp()
        self.enterContext(patch('shop.health.site_certificates', return_value=['shop.test', 'www.shop.test']))
        self.due = self.enterContext(patch('shop.health.certificates_due', return_value=True))
        self.served = {}
        self.enterContext(patch('shop.health.served_certificate', side_effect=self.serve))

    def serve(self, name, **kwargs):
        served = self.served.get(name, 10)
        if isinstance(served, Exception):
            raise served
        # Let's Encrypt's 90 days, issued the given number of days ago
        issued = timezone.now() - timedelta(days=served)
        return issued, issued + timedelta(days=90)

    def run_check(self, **served):
        self.served = {name.replace('_', '.'): value for name, value in served.items()}
        with patch('sewingworld.telegram.send_message') as post:
            call_command('check_health', stdout=StringIO())
        return post

    def check(self):
        return HealthCheck.objects.get(integration=None, operation=health.CERTIFICATES)

    def level(self):
        return health.level(self.check(), timezone.now())

    def test_the_names_of_the_enabled_sites_certificates(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'shop.test.conf').write_text(
                'server {\n'
                '  ssl_certificate     /etc/letsencrypt/live/shop.test/fullchain.pem;\n'
                '  ssl_certificate_key /etc/letsencrypt/live/shop.test/privkey.pem;\n'
                '  # ssl_certificate /etc/letsencrypt/live/old.test/fullchain.pem;\n'
                '}\n')
            Path(directory, 'api.test.conf').write_text(
                'ssl_certificate /etc/letsencrypt/live/api.test/fullchain.pem; # managed by Certbot\n')
            Path(directory, 'default.conf').write_text('server { listen 443 default_server ssl; }\n')
            Path(directory, 'removed.conf').symlink_to(Path(directory, 'gone.conf'))
            self.assertEqual(SITE_CERTIFICATES(directory), ['api.test', 'shop.test'])
        self.assertEqual(SITE_CERTIFICATES(directory), [])  # no nginx

    def test_renewed_certificates_are_ok_and_one_that_is_not_warns_then_raises(self):
        self.run_check()
        self.assertEqual(self.level(), health.OK)

        post = self.run_check(www_shop_test=70)  # 20 of 90 days left
        self.assertEqual(self.level(), health.WARNING)
        post.assert_not_called()
        self.assertTrue(self.check().error.startswith('www.shop.test: сертификат истекает'))

        post = self.run_check(www_shop_test=78)  # 12 days left
        self.assertEqual(self.level(), health.PROBLEM)
        self.assertIn('www.shop.test: сертификат истекает', post.call_args.args[0])
        self.assertIn('проверьте certbot.timer', post.call_args.args[0])
        self.assertEqual(mail.outbox, [])  # the system's, for the staff channel only

        post = self.run_check(www_shop_test=79, shop_test=health.CertificateFailure('сертификат не принимается: certificate has expired'))
        post.assert_not_called()  # told once, the text tells both, the worst first
        refused, expiring, advice = self.check().error.splitlines()
        self.assertEqual(refused, 'shop.test: сертификат не принимается: certificate has expired')
        self.assertTrue(expiring.startswith('www.shop.test: сертификат истекает'))

        post = self.run_check(www_shop_test=0, shop_test=0)
        self.assertTrue(post.call_args.args[0].startswith('Восстановлено'))
        self.assertEqual(self.level(), health.OK)

    def test_only_the_first_run_of_an_hour_checks_them(self):
        self.due.return_value = False
        self.run_check(shop_test=health.CertificateFailure('сертификат не принимается: certificate has expired'))
        self.assertFalse(HealthCheck.objects.filter(operation=health.CERTIFICATES).exists())
        self.assertEqual([CERTIFICATES_DUE(datetime(2026, 12, 4, 10, minute, tzinfo=dt_timezone.utc)) for minute in (0, 1, 2, 58)],
                         [True, True, False, False])

    def test_nginx_that_does_not_answer_warns(self):
        self.run_check(shop_test=ConnectionRefusedError(111, 'Connection refused'))
        self.assertEqual(self.level(), health.WARNING)
        self.assertEqual(self.check().error, 'shop.test: nginx не отвечает: [Errno 111] Connection refused')

    def test_lifetimes_count_in_proportion(self):
        now = timezone.now()
        short = health.CertificateState('short.test', now - timedelta(days=33), now + timedelta(days=12))
        self.assertEqual(health.certificate_level(short, now), health.OK)  # 12 days of 45, renewed at 15
        self.assertEqual(health.certificate_level(short, now + timedelta(days=4)), health.WARNING)
        self.assertEqual(health.certificate_level(short, now + timedelta(days=5)), health.PROBLEM)
        expired = health.CertificateState('old.test', now - timedelta(days=91), now - timedelta(days=1))
        self.assertEqual(health.certificate_level(expired, now), health.PROBLEM)

    def test_dry_run_lists_the_certificates(self):
        self.run_check(www_shop_test=health.CertificateFailure('nginx не отдаёт сертификат: TLSV1_UNRECOGNIZED_NAME'))
        HealthCheck.objects.all().delete()
        output = StringIO()
        call_command('check_health', '--dry-run', stdout=output)
        self.assertIn('Certificate shop.test: expires', output.getvalue())
        self.assertIn('Certificate www.shop.test: nginx не отдаёт сертификат: TLSV1_UNRECOGNIZED_NAME', output.getvalue())
        self.assertFalse(HealthCheck.objects.exists())


class ServedCertificateTests(TestCase):
    """ served_certificate() against a TLS server """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = TLSServer()
        cls.addClassCleanup(cls.server.close)

    def test_dates_of_a_trusted_certificate(self):
        context = ssl.create_default_context(cafile=self.server.certificate)
        issued, expiry = health.served_certificate('site.test', address=self.server.address, context=context)
        self.assertAlmostEqual(issued, timezone.now(), delta=timedelta(minutes=5))
        self.assertAlmostEqual(expiry - issued, timedelta(days=30), delta=timedelta(minutes=5))

    def test_a_certificate_a_browser_refuses(self):
        context = ssl.create_default_context(cafile=self.server.certificate)
        with self.assertRaisesMessage(health.CertificateFailure, "сертификат не принимается: Hostname mismatch"):
            health.served_certificate('other.test', address=self.server.address, context=context)
        with self.assertRaisesMessage(health.CertificateFailure, 'сертификат не принимается: self-signed certificate'):
            health.served_certificate('site.test', address=self.server.address)

    def test_no_answer(self):
        with socket.create_server(('127.0.0.1', 0)) as closed:
            address = closed.getsockname()
        with self.assertRaises(OSError):
            health.served_certificate('site.test', address=address)
