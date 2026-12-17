import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from shop.models import Product, ProductIntegration, Integration

from .tasks import zero_out_stocks

logger = logging.getLogger('wb')


@receiver(post_save, sender=Product, dispatch_uid='product_saved_wb_receiver')
def product_saved(sender, instance, **kwargs):
    """
    A product whose stock is reset has it sent to Wildberries by the next run, by the integrations with a warehouse.
    The stock import resets every product it touches, so this is a single query.
    """
    if instance.num >= 0:  # report new stock only if stock is reset (this disables double renew on stocks import)
        return

    (ProductIntegration.objects
     .filter(product=instance, integration__source_site__domain='wildberries.ru', integration__settings__has_key='warehouse_id')
     .exclude(integration__settings__warehouse_id=0)
     .update(notify_stock=True))


@receiver(post_delete, sender=ProductIntegration, dispatch_uid='product_integration_deleted_wb_receiver')
def product_integration_deleted(sender, instance, **kwargs):
    """
    A product taken out of an integration, whichever way (the list's checkboxes or actions, the product's page,
    the product deleted), has its stock zeroed at the warehouse of Wildberries: once that commits, by the size that its
    link kept, as the link is gone then. Not if it never had stock sent there, nor when the integration goes too.
    """
    chrt_id = (instance.meta or {}).get('chrtID')
    if chrt_id is None:
        return
    integration_id = instance.integration_id

    def zero_out():
        integration = Integration.objects.filter(pk=integration_id, source_site__domain='wildberries.ru', enabled=True, uses_api=True).first()
        if integration is not None and integration.settings.get('warehouse_id'):
            zero_out_stocks.s([chrt_id], integration.utm_source, target_site_id=integration.target_site_id).apply_async()

    transaction.on_commit(zero_out)
