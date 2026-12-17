from django.db import IntegrityError, models, transaction
from django.db.models.functions import Upper
from django.utils import timezone

from celery import current_app

from . import Product, Order, OrderItem, ShopUser

__all__ = [
    'Serial'
]


class Serial(models.Model):
    number = models.CharField('SN', max_length=30, unique=True)
    user = models.ForeignKey(ShopUser, verbose_name='пользователь', related_name='serials', on_delete=models.PROTECT)
    purchase_date = models.DateField('дата покупки', blank=True, null=True)
    product = models.ForeignKey(Product, related_name='+', verbose_name='товар', blank=True, null=True, on_delete=models.PROTECT)
    order = models.ForeignKey(Order, related_name='serials', verbose_name='заказ', blank=True, null=True, on_delete=models.PROTECT)
    approved = models.BooleanField('проверен', default=False)
    comment = models.TextField('комментарий менеджера', blank=True)

    class Meta:
        verbose_name = 'гарантийный талон'
        verbose_name_plural = 'гарантийные талоны'
        ordering = ['-purchase_date', 'number']
        constraints = [
            # in any case, as register() checks it: a submit that races the check makes no second card
            models.UniqueConstraint(Upper('number'), name='shop_serial_number_upper_unique',
                                    violation_error_message='Талон с таким номером уже зарегистрирован.'),
        ]

    def __str__(self):
        return self.number

    @classmethod
    def register(cls, sn, user):
        """
        Registers the user's warranty card of the serial number. It is approved when an order of the user has the
        number, or an order that sent it to a marketplace's warehouse (an integration that uses FBO), whose item is
        then copied to a new order of the user; otherwise staff check it. Returns None when the number is registered
        already, in whatever case: a repeated submit, even at the same time, leaves no second card and no second copy
        of the order.
        """
        sn = sn.strip()
        if cls.objects.filter(number__iexact=sn).exists():
            return None
        item = OrderItem.objects.filter(serial_number__iexact=sn).order_by('-order').first()
        try:
            with transaction.atomic():
                serial = cls._card(sn, user, item)
                serial.save()
        except IntegrityError:
            return None  # registered meanwhile; the copy of the order is rolled back with the card
        return serial

    @classmethod
    def _card(cls, sn, user, item):
        """ The card of the serial number that the item was sold with (None when no order has it) """
        if item is None:
            # Unknown serials also need manual approval.
            return cls(number=sn, user=user)

        purchase_date = timezone.localdate(item.order.created)
        if item.order.user == user:
            # The order belongs to the claimant, so the warranty can be approved automatically.
            return cls(number=sn, user=user, product=item.product, order=item.order, purchase_date=purchase_date,
                       approved=True)

        if item.order.integration_id and item.order.integration.uses_fbo:
            # Record the FBO sale under the claimant while keeping the original purchase date. The copy has no
            # integration: it is the claimant's order, not one that sends goods to the marketplace.
            order = Order(
                site=item.order.site,
                user=user,
                name=user.name,
                phone=user.phone,
                status=Order.STATUS_DONE,
                manager_comment=f'Заказ сформирован при регистрации гарантийного талона из заказа №{item.order.pk}'
            )
            order.save()
            # created has auto_now_add, so the original date can only be set after the insert
            Order.objects.filter(pk=order.pk).update(created=item.order.created)
            order.created = item.order.created
            order.items.create(
                product=item.product,
                product_price=item.product_price,
                serial_number=sn,
                quantity=1
            )
            message = f'Товар с серийным номером {sn} перенесён в заказ №{order.pk}'
            # by name, which avoids a circular import of the models, and once the copy is there
            transaction.on_commit(lambda: current_app.send_task(
                'shop.tasks.update_order', (item.order.pk, {}), {'append': {'manager_comment': message}}))
            return cls(number=sn, user=user, product=item.product, order=order, purchase_date=purchase_date, approved=True)

        # A different customer bought this serial. Leave the warranty pending review.
        return cls(number=sn, user=user, product=item.product, order=item.order, purchase_date=purchase_date)
