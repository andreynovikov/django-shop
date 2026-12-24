from django.db.models.signals import post_save
from django.dispatch import receiver

from shop.models import CdekAccount, Order

from .registration import ALERT
from .tasks import attach_shipment, ensure_webhooks, register_collected

# What the order's page may mend of the reasons that keep an order from being registered (registration.problems());
# its boxes and the popup of its shipment have the order looked at again themselves
REGISTERED_BY = ('status', 'paid', 'payment', 'delivery', 'delivery_price', 'delivery_tracking_number', 'seller_id',
                 'name', 'phone', 'recipient_name', 'recipient_phone', 'address')


@receiver(post_save, sender=Order, dispatch_uid='cdek_order_saved_receiver')
def order_saved(sender, instance, created=False, raw=False, **kwargs):
    """
    A CDEK number typed into an order of delivery "СДЭК", or taken from it, is attached or detached once the order is
    saved, see tasks.attach_shipment(); so is a change of the seller, whose account the shipment goes through. An order
    of delivery "СДЭК" without a number is registered with CDEK once it is collected and paid, or once what kept it from
    that is mended, and the alert of it goes, see tasks.register_collected().
    """
    if raw:
        return
    if created:
        if instance.delivery == Order.DELIVERY_CDEK and instance.delivery_tracking_number.strip():
            attach_shipment.delay_on_commit(instance.pk)
        return
    tracker = instance.tracker
    if Order.DELIVERY_CDEK not in (instance.delivery, tracker.previous('delivery')):
        return
    if ((instance.status == Order.STATUS_COLLECTED or ALERT in instance.alert)
            and any(tracker.has_changed(field) for field in REGISTERED_BY)):
        register_collected.delay_on_commit(instance.pk)
    if any(tracker.has_changed(field) for field in ('delivery', 'delivery_tracking_number', 'seller_id')):
        attach_shipment.delay_on_commit(instance.pk)


@receiver(post_save, sender=CdekAccount, dispatch_uid='cdek_account_saved_receiver')
def account_saved(sender, instance, raw=False, **kwargs):
    """ A new or changed account's webhook is subscribed at once, not on the next run of beat """
    if not raw and instance.enabled:
        ensure_webhooks.delay_on_commit()
