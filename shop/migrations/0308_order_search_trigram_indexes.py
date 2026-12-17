"""
Trigram indexes for the order list's search: one for each field of OrderAdmin.search_fields, of UPPER() of the field,
which icontains compares. OrderAdmin.get_search_results() looks in the fields of each table apart, so that its query can
use them. Production's statistics of 2026-12-05 to 2026-12-17 showed each search reading the orders, their users and
their items whole, for about 10 seconds for its count and as many for its page.

The indexes are built CONCURRENTLY, as in 0302, so the migration isn't atomic. A build that fails leaves an invalid
index, which migrating again drops and builds anew. The three tables are analyzed afterwards, for the statistics of the
indexed expressions, by which the planner estimates the rows a search term matches.
"""
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import migrations, models
from django.db.models.functions import Cast, Upper


def trigram(expression, name):
    return GinIndex(OpClass(Upper(expression), name='gin_trgm_ops'), name=name)


INDEXES = [
    ('order', trigram(Cast('id', models.TextField()), 'shop_order_id_trgm')),
    ('order', trigram('name', 'shop_order_name_trgm')),
    ('order', trigram('phone', 'shop_order_phone_trgm')),
    ('order', trigram('email', 'shop_order_email_trgm')),
    ('order', trigram('address', 'shop_order_address_trgm')),
    ('order', trigram('city', 'shop_order_city_trgm')),
    ('order', trigram('comment', 'shop_order_comment_trgm')),
    ('order', trigram('manager_comment', 'shop_order_mgr_comment_trgm')),
    ('order', trigram('integration_number', 'shop_order_int_number_trgm')),
    ('order', trigram('delivery_tracking_number', 'shop_order_tracking_trgm')),
    ('order', trigram('delivery_info', 'shop_order_deliv_info_trgm')),
    ('orderitem', trigram('serial_number', 'shop_orderitem_serial_trgm')),
    ('shopuser', trigram('name', 'shop_shopuser_name_trgm')),
    ('shopuser', trigram('phone', 'shop_shopuser_phone_trgm')),
    ('shopuser', trigram('email', 'shop_shopuser_email_trgm')),
    ('shopuser', trigram('address', 'shop_shopuser_address_trgm')),
    ('shopuser', trigram('postcode', 'shop_shopuser_postcode_trgm')),
]


def add_indexes(apps, schema_editor):
    tables = {}
    for model_name, index in INDEXES:
        model = apps.get_model('shop', model_name)
        tables[model._meta.db_table] = None
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                'SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid '
                'WHERE c.relname = %s AND c.relnamespace = current_schema()::regnamespace',
                [index.name],
            )
            row = cursor.fetchone()
        if row is not None and row[0]:
            continue
        if row is not None:
            schema_editor.remove_index(model, index, concurrently=True)
        schema_editor.add_index(model, index, concurrently=True)
    schema_editor.execute(f'ANALYZE {", ".join(map(schema_editor.quote_name, tables))}')


def remove_indexes(apps, schema_editor):
    for model_name, index in INDEXES:
        schema_editor.remove_index(apps.get_model('shop', model_name), index, concurrently=True)


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('shop', '0307_drop_utm_source'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(add_indexes, remove_indexes)],
            state_operations=[migrations.AddIndex(model_name=model_name, index=index) for model_name, index in INDEXES],
        ),
    ]
