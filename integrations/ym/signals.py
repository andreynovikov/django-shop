from django.db.models.signals import post_save
from django.dispatch import receiver

from shop.models import Product, ProductIntegration, Order

from .tasks import notify_order_status


@receiver(post_save, sender=Product, dispatch_uid='product_saved_ym_receiver')
def product_saved(sender, instance, **kwargs):
    """
    A product whose stock is reset has it sent to Yandex.Market by the next run, by the integrations with a campaign
    (which makes them Market's) and a warehouse. The stock import resets every product it touches, so this is a single
    query.
    """
    if instance.num >= 0:  # report new stock only if stock is reset (this disables double renew on stocks import)
        return

    (ProductIntegration.objects
     .filter(product=instance, integration__settings__has_keys=['ym_campaign', 'warehouse_id'])
     .exclude(integration__settings__warehouse_id='')
     .update(notify_stock=True))


@receiver(post_save, sender=Order, dispatch_uid='order_saved_ym_receiver')
def order_saved(sender, **kwargs):
    """ Tasks wait for the commit: the admin fills the boxes they send after the order, in save_related() """
    order = kwargs['instance']

    integration = order.integration
    if (integration and integration.enabled and integration.uses_api
            and 'ym_campaign' in (integration.settings or {})
            and order.status == Order.STATUS_COLLECTED and order.tracker.has_changed('status')):
        notify_order_status.delay_on_commit(order.id, 'PROCESSING', 'READY_TO_SHIP')
