import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from shop.models import Product, ProductIntegration


logger = logging.getLogger('ozon')


@receiver(post_save, sender=Product, dispatch_uid='product_saved_ozon_receiver')
def product_saved(sender, instance, **kwargs):
    """
    A product whose stock is reset has it sent to Ozon by the next run. The stock import resets every product it
    touches, so this is a single query.
    """
    if instance.num >= 0:  # report new stock only if stock is reset (this disables double renew on stocks import)
        return

    ProductIntegration.objects.filter(product=instance, integration__source_site__domain='ozon.ru').update(notify_stock=True)
