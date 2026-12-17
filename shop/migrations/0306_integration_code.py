"""
Integration.utm_source is renamed code, and Order.utm_source and Basket.utm_source, which recorded where a storefront
customer came from, are no longer kept.

The old fields leave the model here, while their columns stay until a later deploy: the workers of the previous code
still select them during the chain reload. The columns get a database default meanwhile, so that the rows the new code
adds, without them, can be saved. An integration's code is a new column with a copy of its utm_source; the unique
constraint moves to it, as two integrations that the new code adds would otherwise both have an empty utm_source.
"""
from django.db import migrations, models
from django.db.models import F


def copy_to_code(apps, schema_editor):
    apps.get_model('shop', 'Integration').objects.update(code=F('utm_source'))


def copy_from_code(apps, schema_editor):
    apps.get_model('shop', 'Integration').objects.update(utm_source=F('code'))


def keep_column(table):
    return migrations.RunSQL(f"ALTER TABLE {table} ALTER COLUMN utm_source SET DEFAULT ''",
                             f'ALTER TABLE {table} ALTER COLUMN utm_source DROP DEFAULT')


class Migration(migrations.Migration):

    dependencies = [
        ('shop', '0305_integration_user'),
    ]

    operations = [
        # first, so that a rollback adds it back only once the integrations' codes are copied back
        migrations.RemoveConstraint(model_name='integration', name='shop_integration_target_utm_unique'),
        migrations.AddField(
            model_name='integration',
            name='code',
            field=models.CharField(default='', max_length=20, verbose_name='код'),
            preserve_default=False,
        ),
        migrations.RunPython(copy_to_code, copy_from_code),
        migrations.AddConstraint(
            model_name='integration',
            constraint=models.UniqueConstraint(fields=['target_site', 'code'], name='shop_integration_target_code_unique'),
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[keep_column('shop_integration'), keep_column('shop_order'), keep_column('shop_basket')],
            state_operations=[
                migrations.RemoveField(model_name='integration', name='utm_source'),
                migrations.RemoveField(model_name='order', name='utm_source'),
                migrations.RemoveField(model_name='basket', name='utm_source'),
            ],
        ),
    ]
