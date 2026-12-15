"""
Indexes for the two user lookups that read the whole table: the staff, for the order pages' owner filter and field,
and an email in any case (email__iexact), for the checks that an email is taken. Production's statistics of
2026-12-05 to 2026-12-15 showed about 2,000 sequential scans of the users a day.

The indexes are built CONCURRENTLY, as in 0300, so the migration isn't atomic. A build that fails leaves an invalid
index, which migrating again drops and builds anew.
"""
from django.db import migrations, models
from django.db.models.functions import Upper

TABLE = 'shop_shopuser'
# name: what follows ON <table>
INDEXES = {
    'shop_shopuser_staff': '("id") WHERE "is_staff"',
    'shop_shopuser_email_upper': '((UPPER("email")))',
}


def add_indexes(apps, schema_editor):
    quote = schema_editor.quote_name
    for name, definition in INDEXES.items():
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                'SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid '
                'WHERE c.relname = %s AND c.relnamespace = current_schema()::regnamespace',
                [name],
            )
            row = cursor.fetchone()
        if row is not None and row[0]:
            continue
        if row is not None:
            schema_editor.execute(f'DROP INDEX CONCURRENTLY {quote(name)}')
        schema_editor.execute(f'CREATE INDEX CONCURRENTLY {quote(name)} ON {quote(TABLE)} {definition}')


def remove_indexes(apps, schema_editor):
    for name in INDEXES:
        schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {schema_editor.quote_name(name)}')


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('shop', '0301_serial_number_upper_unique'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(add_indexes, remove_indexes)],
            state_operations=[
                migrations.AddIndex(
                    model_name='shopuser',
                    index=models.Index(fields=['id'], condition=models.Q(is_staff=True), name='shop_shopuser_staff'),
                ),
                migrations.AddIndex(
                    model_name='shopuser',
                    index=models.Index(Upper('email'), name='shop_shopuser_email_upper'),
                ),
            ],
        ),
    ]
