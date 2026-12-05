"""
The checks of the uploads to Yandex Metrika (shop/tasks/metrika.py), so that the admin's list shows them before the
first upload: an order with the visitor's Metrika client id whose status changes. Until then they are ok without a
last success.
"""
from django.db import migrations

# As they were when this migration was written; health.OPERATIONS may change since
OPERATIONS = ['shop.tasks.ym_upload_user', 'shop.tasks.ym_upload_order']


def create_checks(apps, schema_editor):
    HealthCheck = apps.get_model('shop', 'HealthCheck')
    HealthCheck.objects.bulk_create([HealthCheck(operation=operation) for operation in OPERATIONS], ignore_conflicts=True)


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0292_staff_notification'),
    ]

    operations = [
        migrations.RunPython(create_checks, migrations.RunPython.noop),
    ]
