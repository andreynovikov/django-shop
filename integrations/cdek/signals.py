from django.db.models.signals import post_save
from django.dispatch import receiver

from shop.models import CdekAccount, Order

from .tasks import attach_shipment, ensure_webhooks


@receiver(post_save, sender=Order, dispatch_uid='cdek_order_saved_receiver')
def order_saved(sender, instance, created=False, raw=False, **kwargs):
    """
    A CDEK number typed into an order of delivery "СДЭК", or taken from it, is attached or detached once the order is
    saved, see tasks.attach_shipment(); so is a change of the seller, whose account the shipment goes through
    """
    if raw:
        return
    if created:
        if instance.delivery == Order.DELIVERY_CDEK and instance.delivery_tracking_number.strip():
            attach_shipment.delay_on_commit(instance.pk)
        return
    tracker = instance.tracker
    if not any(tracker.has_changed(field) for field in ('delivery', 'delivery_tracking_number', 'seller_id')):
        return
    if Order.DELIVERY_CDEK in (instance.delivery, tracker.previous('delivery')):
        attach_shipment.delay_on_commit(instance.pk)


@receiver(post_save, sender=CdekAccount, dispatch_uid='cdek_account_saved_receiver')
def account_saved(sender, instance, raw=False, **kwargs):
    """ A new or changed account's webhook is subscribed at once, not on the next run of beat """
    if not raw and instance.enabled:
        ensure_webhooks.delay_on_commit()
