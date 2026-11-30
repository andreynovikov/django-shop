"""
The ozon, wb and ym packages moved into integrations/: the health checks of their tasks, which health.monitor() keys by
the task's name, take the new names. The beat schedule is changed by hand; the former names forward to the tasks until
then, see integrations.forward_former_names().
"""
from django.db import migrations

OPERATIONS = [
    'ozon.tasks.get_integration_unfulfilled_orders',
    'ozon.tasks.sync_integration_posting',
    'ozon.tasks.notify_product_stocks',
    'wb.tasks.get_integration_new_orders',
    'wb.tasks.get_integration_detached_orders',
    'wb.tasks.get_integration_order_statuses',
    'wb.tasks.notify_product_stocks',
    'ym.tasks.get_integration_orders',
    'ym.tasks.sync_integration_order',
    'ym.tasks.notify_order_status',
    'ym.tasks.notify_product_stocks',
]
RENAMES = {old: f'integrations.{old}' for old in OPERATIONS}


def rename(apps, renames):
    HealthCheck = apps.get_model('shop', 'HealthCheck')
    for old, new in renames.items():
        for check in HealthCheck.objects.filter(operation=old):
            # a worker that already runs the new code may have made the new one
            if HealthCheck.objects.filter(integration_id=check.integration_id, operation=new).exists():
                check.delete()
            else:
                check.operation = new
                check.save(update_fields=['operation'])


def forwards(apps, schema_editor):
    rename(apps, RENAMES)


def backwards(apps, schema_editor):
    rename(apps, {new: old for old, new in RENAMES.items()})


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0282_integration_manager_phones'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
