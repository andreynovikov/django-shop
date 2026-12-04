from django.db import migrations
from django.db.models import F
from django.db.models.functions import Length


def move_integration_numbers(apps, schema_editor):
    """
    Integration orders keep their number in integration_number alone, which 0290 filled in. The previous code, running
    during that deploy's reload, could still register marketplace orders with delivery_tracking_number only: their
    numbers move first.
    """
    Order = apps.get_model('shop', 'Order')
    (Order.objects.filter(integration__uses_api=True, integration_number='').exclude(delivery_tracking_number='')
     .update(integration_number=F('delivery_tracking_number')))
    (Order.objects.filter(integration__isnull=False, delivery_tracking_number=F('integration_number'))
     .exclude(integration_number='').update(delivery_tracking_number=''))


def restore_integration_numbers(apps, schema_editor):
    """ The numbers back in delivery_tracking_number, where the code before 0290 looks for them, those that fit it """
    Order = apps.get_model('shop', 'Order')
    max_length = Order._meta.get_field('delivery_tracking_number').max_length
    (Order.objects.alias(number_length=Length('integration_number'))
     .filter(integration__isnull=False, delivery_tracking_number='', number_length__lte=max_length)
     .exclude(integration_number='').update(delivery_tracking_number=F('integration_number')))


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0290_order_integration_number"),
    ]

    operations = [
        migrations.RunPython(move_integration_numbers, restore_integration_numbers),
    ]
