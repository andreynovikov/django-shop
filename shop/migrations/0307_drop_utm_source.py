"""
Drops the utm_source columns that 0306 took out of the models of Integration, Order and Basket, now that no worker of
the code that selected them remains. A rollback adds them back empty; rolling back 0306 then copies the integrations'
codes into theirs.
"""
from django.db import migrations

TABLES = ('shop_integration', 'shop_order', 'shop_basket')


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0306_integration_code'),
    ]

    operations = [
        migrations.RunSQL(
            [f'ALTER TABLE {table} DROP COLUMN utm_source' for table in TABLES],
            [f"ALTER TABLE {table} ADD COLUMN utm_source varchar(20) NOT NULL DEFAULT ''" for table in TABLES],
        ),
    ]
