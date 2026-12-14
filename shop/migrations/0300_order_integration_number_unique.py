"""
An integration's order numbers are unique: a marketplace's order is registered once. The orders that repeated a number
were removed before.

The constraint's unique index is built CONCURRENTLY, as Django would build it but without blocking writes to the
orders, so the migration isn't atomic. A build that fails, because a number repeats, leaves an invalid index, which
migrating again drops and builds anew.
"""
from django.db import migrations, models

TABLE = 'shop_order'
INDEX = 'shop_order_integration_number_unique'


def add_index(apps, schema_editor):
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            'SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid '
            'WHERE c.relname = %s AND c.relnamespace = current_schema()::regnamespace',
            [INDEX],
        )
        row = cursor.fetchone()
    if row is not None and row[0]:
        return
    if row is not None:
        schema_editor.execute(f'DROP INDEX CONCURRENTLY {quote(INDEX)}')
    schema_editor.execute(f'CREATE UNIQUE INDEX CONCURRENTLY {quote(INDEX)} ON {quote(TABLE)} '
                          f'("integration_id", "integration_number") WHERE NOT ("integration_number" = \'\')')


def remove_index(apps, schema_editor):
    schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {schema_editor.quote_name(INDEX)}')


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('shop', '0299_productset_not_own_part'),
        ('sites', '0002_alter_domain_unique'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(add_index, remove_index)],
            state_operations=[
                migrations.AddConstraint(
                    model_name='order',
                    constraint=models.UniqueConstraint(
                        condition=~models.Q(integration_number=''),
                        fields=('integration', 'integration_number'),
                        name='shop_order_integration_number_unique',
                        violation_error_message='Заказ с таким номером в этой интеграции уже есть.',
                    ),
                ),
            ],
        ),
    ]
