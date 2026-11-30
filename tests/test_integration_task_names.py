"""
The integrations' tasks after their packages moved into integrations/: the former names forward to them, and the
health checks keyed by a former name take the new one. See settings.py on how to run.
"""
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.contrib.sites.models import Site
from django.test import SimpleTestCase, TestCase

from integrations.ozon import tasks as ozon
from integrations.sber import tasks as sber
from integrations.wb import tasks as wb
from integrations.ym import tasks as ym
from integrations.yookassa import tasks as yookassa
from sewingworld.celery import app
from shop import health
from shop.models import HealthCheck, Integration

from .fixtures import add_marketplace_sites

MODULES = [(ozon, 'ozon.tasks', 5), (sber, 'sber.tasks', 5), (wb, 'wb.tasks', 9), (ym, 'ym.tasks', 7),
           (yookassa, 'yandex_kassa.tasks', 1)]


class FormerNameTests(SimpleTestCase):
    def test_former_names_forward_to_the_tasks(self):
        for module, former, count in MODULES:
            with self.subTest(former):
                self.assertEqual(len(module.FORMER_NAMES), count)
                for name, task in module.FORMER_NAMES.items():
                    function = name.removeprefix(former + '.')
                    self.assertEqual(task.name, f'{module.__name__}.{function}')
                    with patch.object(task, 'apply_async') as apply_async:
                        app.tasks[name].run(5, 'wb', target_site_id=1)
                    apply_async.assert_called_once_with((5, 'wb'), {'target_site_id': 1})

    def test_health_operations_are_tasks(self):
        for operation in health.OPERATIONS:
            if '.tasks.' in operation:
                self.assertIn(operation, app.tasks, operation)
                self.assertTrue(operation.startswith(('integrations.', 'shop.tasks.')), operation)


class HealthCheckMigrationTests(TestCase):
    migration = import_module('shop.migrations.0283_integration_task_names')

    def test_checks_take_the_new_names(self):
        add_marketplace_sites()
        integration = Integration.objects.create(name='Ozon', utm_source='ozon', source_site=Site.objects.get(domain='ozon.ru'),
                                                 target_site=Site.objects.get_current())
        HealthCheck.objects.create(integration=integration, operation='ozon.tasks.notify_product_stocks', failures=2)
        HealthCheck.objects.create(integration=integration, operation='wb.tasks.get_integration_new_orders')
        # one made by the new code before the migration ran: the former one goes
        HealthCheck.objects.create(integration=integration, operation='integrations.wb.tasks.get_integration_new_orders', failures=1)
        checks = HealthCheck.objects.filter(integration=integration)
        self.migration.forwards(apps, None)
        self.assertEqual(sorted(checks.values_list('operation', 'failures')), [
            ('integrations.ozon.tasks.notify_product_stocks', 2),
            ('integrations.wb.tasks.get_integration_new_orders', 1),
        ])
        self.migration.backwards(apps, None)
        self.assertEqual(sorted(checks.values_list('operation', flat=True)),
                         ['ozon.tasks.notify_product_stocks', 'wb.tasks.get_integration_new_orders'])
