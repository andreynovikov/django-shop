from django.contrib.sites.models import Site
from django.db import models

from .order import Order

__all__ = ['DeliveryOption']


class DeliveryOption(models.Model):
    """
    A way of delivery that a site's checkout offers the buyer of a new order, in their order. Pickup offers the site's
    stores that have a warehouse, and CDEK, while the order's seller has an enabled CDEK account, its pickup points or
    the door (sewingworld/api/checkout.py). The managers agree on the price, except for the CDEK orders that
    integrations/cdek/offers.py prices.
    """
    site = models.ForeignKey(Site, verbose_name='сайт', related_name='delivery_options', on_delete=models.CASCADE)
    delivery = models.SmallIntegerField('доставка', choices=Order.DELIVERY_CHOICES)
    title = models.CharField('название', max_length=100)
    description = models.CharField('пояснение', max_length=255, blank=True)
    position = models.PositiveSmallIntegerField('порядок', default=0)
    enabled = models.BooleanField('включён', default=True)

    class Meta:
        verbose_name = 'способ доставки при оформлении'
        verbose_name_plural = 'способы доставки при оформлении'
        ordering = ['site', 'position', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['site', 'delivery'], name='shop_deliveryoption_site_delivery'),
        ]

    def __str__(self):
        return self.title
