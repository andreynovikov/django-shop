from django.db import models

__all__ = ['Supplier']


class Supplier(models.Model):
    # Only COUNT_STOCK suppliers count in a product's stock; an integration counts its own suppliers whatever their
    # setting. See Product.get_stocks().
    COUNT_STOCK = 1
    COUNT_DEFER = 2
    COUNT_NONE = 99
    COUNT_CHOICES = (
        (COUNT_NONE, 'не учитывать'),
        (COUNT_STOCK, 'наличие'),
        (COUNT_DEFER, 'под заказ'),
    )
    code = models.CharField('код', max_length=10)
    code1c = models.CharField('код 1С', max_length=50)
    name = models.CharField('название', max_length=100)
    show_in_order = models.BooleanField('показывать в заказе', default=False, db_index=True)
    show_in_list = models.BooleanField('показывать в списках', default=False, db_index=True)
    count_in_stock = models.SmallIntegerField('учитывать в наличии', choices=COUNT_CHOICES, default=COUNT_NONE)
    express_count_in_stock = models.SmallIntegerField('учитывать в наличии Экспресс', choices=COUNT_CHOICES, default=COUNT_NONE)
    # Where parcels of the orders shipped from this warehouse are handed over to CDEK, see integrations/cdek/quotes.py
    cdek_point = models.CharField('ПВЗ СДЭК', max_length=50, blank=True,
                                  help_text='код пункта СДЭК, куда сдают заказы с этого склада; пусто — пункт из аккаунта СДЭК продавца')
    order = models.PositiveIntegerField()

    class Meta:
        verbose_name = 'поставщик'
        verbose_name_plural = 'поставщики'
        ordering = ['order']

    @staticmethod
    def autocomplete_search_fields():
        return ['code__startswith', 'name__icontains']

    def __str__(self):
        return self.name
