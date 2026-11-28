"""
The checks of the queues' group (shop/health.py), so that the admin's list shows them, ok ones included, before
check_health first runs. That command keeps them and adds those of queues added later. A server whose timer never
runs then shows its check as stale ten minutes after this migration, rather than a group that looks well.
"""
from django.db import migrations

# As they were when this migration was written; health.QUEUES and OPERATIONS may change since
OPERATIONS = [
    'celery.priority', 'celery.default', 'celery.integrations', 'celery.revalidation', 'celery.import',
    'celery.broker', 'celery.beat', 'monitor',
]


def create_checks(apps, schema_editor):
    HealthCheck = apps.get_model('shop', 'HealthCheck')
    HealthCheck.objects.bulk_create([HealthCheck(operation=operation) for operation in OPERATIONS], ignore_conflicts=True)


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0279_remove_yandex_delivery_and_pickpoint'),
    ]

    operations = [
        migrations.RunPython(create_checks, migrations.RunPython.noop),
    ]
