"""
A product whose stock is reset (num < 0) is marked for the marketplaces that are sent stock: its links to them get
notify_stock, which the next run of their notify_marked_stocks reads. The stock import resets every product it touches.
"""
from django.contrib.sites.models import Site
from django.test import TestCase

from integrations.ozon.signals import product_saved as ozon_product_saved
from integrations.wb.signals import product_saved as wb_product_saved
from integrations.ym.signals import product_saved as ym_product_saved
from shop.models import Integration, Product, ProductIntegration

from .fixtures import add_product


class StockFlagTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        storefront = Site.objects.get_current()
        ozon = Site.objects.create(domain='ozon.ru', name='Ozon')
        wb = Site.objects.create(domain='wildberries.ru', name='Wildberries')
        market = Site.objects.create(domain='market.yandex.ru', name='Яндекс Маркет')
        integrations = {
            # sent stock
            'ozon': (ozon, None),
            'wb': (wb, {'warehouse_id': 101}),
            'ym': (market, {'ym_campaign': 123, 'warehouse_id': '230'}),
            # not sent stock: no warehouse, or not a marketplace
            'wb_no_settings': (wb, None),
            'wb_no_warehouse': (wb, {}),
            'wb_zero_warehouse': (wb, {'warehouse_id': 0}),
            'ym_no_warehouse': (market, {'ym_campaign': 124}),
            'ym_empty_warehouse': (market, {'ym_campaign': 125, 'warehouse_id': ''}),
            'feed': (storefront, {'warehouse_id': 7}),
        }
        cls.product = add_product(1)
        cls.other = add_product(2)
        for utm_source, (site, settings) in integrations.items():
            integration = Integration.objects.create(name=utm_source, utm_source=utm_source, source_site=site,
                                                     target_site=storefront, enabled=True, settings=settings)
            for product in (cls.product, cls.other):
                ProductIntegration.objects.create(product=product, integration=integration)

    def marked(self):
        return set(ProductIntegration.objects.filter(notify_stock=True).values_list('product', 'integration__utm_source'))

    def reset(self, product):
        product = Product.objects.get(pk=product.pk)
        product.num = -1
        product.save()  # as the stock import does

    def test_a_reset_marks_the_links_to_the_marketplaces_sent_stock(self):
        self.reset(self.product)
        self.assertEqual(self.marked(), {(1, 'ozon'), (1, 'wb'), (1, 'ym')})

    def test_a_counted_stock_marks_nothing(self):
        Product.objects.get(pk=1).save_stock(3)
        self.assertEqual(self.marked(), set())

    def test_each_marketplace_marks_a_product_in_one_query(self):
        self.product.num = -1
        for receiver in (ozon_product_saved, wb_product_saved, ym_product_saved):
            with self.subTest(receiver.__module__), self.assertNumQueries(1):
                receiver(sender=Product, instance=self.product)
        self.assertEqual(self.marked(), {(1, 'ozon'), (1, 'wb'), (1, 'ym')})


class NoMarketplaceTests(TestCase):
    def test_a_reset_needs_no_marketplace_site(self):
        self.assertFalse(Site.objects.filter(domain__in=['ozon.ru', 'wildberries.ru']).exists())
        product = add_product(1)
        product.num = -1
        product.save()
        self.assertEqual(Product.objects.get(pk=1).num, -1)
