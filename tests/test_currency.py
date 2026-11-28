"""
A currency's new rate converts the prices of the products set in it. See settings.py on how to run.
"""
from decimal import Decimal

from django.test import TestCase

from shop.models import Currency, Product

from .fixtures import add_product


class RateTests(TestCase):
    def test_new_rate_converts_each_price_in_the_currency(self):
        usd = Currency.objects.create(code=840, name='USD', rate=Decimal('90'))
        for pk, field in ((2, 'cur'), (3, 'ws_cur'), (4, 'sp_cur')):
            add_product(pk, price=0, **{f'{field}_price': Decimal('10'), f'{field}_code': usd})  # not converted yet
        usd.rate = Decimal('100')
        usd.save()
        prices = {product.pk: (product.price, product.ws_price, product.sp_price) for product in Product.objects.filter(pk__in=(2, 3, 4))}
        self.assertEqual(prices[2][0], 1000)
        self.assertEqual(prices[3][1], 1000)
        self.assertEqual(prices[4][2], 1000)
