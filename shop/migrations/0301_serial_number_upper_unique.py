"""
A warranty card's number is unique in any case, as Serial.register() has checked it since PR #60. Customers had
registered some numbers twice in different cases: of the cards of such a number, the migration keeps one, with the
comments of the others. It refuses to go on, changing nothing, when they belong to different customers, for staff to
decide which to keep.

The unique index is built CONCURRENTLY, as in 0300, so the migration isn't atomic; the removal of the repeated cards is
a transaction of its own. A build that fails, because a number was registered again meanwhile, leaves an invalid index,
which migrating again drops and builds anew after removing the repeat.
"""
from collections import defaultdict

from django.db import migrations, models, transaction
from django.db.models import Count
from django.db.models.functions import Upper

TABLE = 'shop_serial'
INDEX = 'shop_serial_number_upper_unique'


def kept_first(card):
    """ The order in which the cards of a number are kept: approved by staff, with the order and the product, oldest """
    return (not card.approved, card.order_id is None, card.product_id is None, card.pk)


def remove_case_repeats(apps, schema_editor):
    Serial = apps.get_model('shop', 'Serial')
    with transaction.atomic(using=schema_editor.connection.alias):
        cards = Serial.objects.annotate(key=Upper('number'))
        repeated = list(cards.values('key').annotate(count=Count('pk')).filter(count__gt=1).values_list('key', flat=True))
        numbers = defaultdict(list)
        for card in cards.filter(key__in=repeated).select_for_update():
            numbers[card.key].append(card)
        shared = sum(1 for repeats in numbers.values() if len({card.user_id for card in repeats}) > 1)
        if shared:
            # no numbers or customers, which the deploy's public log would show
            raise RuntimeError(
                f'{shared} warranty card numbers are registered by different customers in different cases, nothing was '
                f'changed. Staff decide which card to keep, then migrate again. They are listed by: SELECT upper(number) '
                f'FROM shop_serial GROUP BY 1 HAVING count(DISTINCT user_id) > 1')
        for repeats in numbers.values():
            kept, *others = sorted(repeats, key=kept_first)
            notes = [card.comment for card in others if card.comment and card.comment not in kept.comment]
            if notes:
                kept.comment = '\n'.join(filter(None, [kept.comment, *notes]))
                kept.save(update_fields=['comment'])
            Serial.objects.filter(pk__in=[card.pk for card in others]).delete()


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
    schema_editor.execute(f'CREATE UNIQUE INDEX CONCURRENTLY {quote(INDEX)} ON {quote(TABLE)} ((UPPER({quote("number")})))')


def remove_index(apps, schema_editor):
    schema_editor.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {schema_editor.quote_name(INDEX)}')


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('shop', '0300_order_integration_number_unique'),
    ]

    operations = [
        migrations.RunPython(remove_case_repeats, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunPython(add_index, remove_index)],
            state_operations=[
                migrations.AddConstraint(
                    model_name='serial',
                    constraint=models.UniqueConstraint(
                        Upper('number'),
                        name='shop_serial_number_upper_unique',
                        violation_error_message='Талон с таким номером уже зарегистрирован.',
                    ),
                ),
            ],
        ),
    ]
