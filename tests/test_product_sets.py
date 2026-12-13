"""
Product sets: none may contain itself, however deep (ProductSet's constraint, the product admin's ProductSetFormSet,
and Product.get_stocks() as a last defence), and what a product's save passes on to the sets it is part of. See
settings.py on how to run.
"""
from decimal import Decimal

from django.contrib.admin.sites import site as admin_site
from django.contrib.sites.models import Site
from django.db import IntegrityError, connection, transaction
from django.forms import inlineformset_factory
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext

from shop.admin.forms import ProductSetFormSet
from shop.models import Integration, Order, OrderItem, Product, ProductIntegration, ProductSet, ShopUser
from shop.models.product import MAX_SET_DEPTH

from .fixtures import add_marketplace_sites, add_product

PartsFormSet = inlineformset_factory(Product, ProductSet, formset=ProductSetFormSet, fk_name='declaration',
                                     fields=('constituent', 'quantity', 'discount'), extra=0)


def parts_formset(product, *constituents, formset=PartsFormSet):
    """ The admin's formset of the product's parts, with these added to the ones it has """
    existing = list(ProductSet.objects.filter(declaration=product)) if product.pk else []
    prefix = formset.get_default_prefix()
    data = {f'{prefix}-TOTAL_FORMS': len(existing) + len(constituents), f'{prefix}-INITIAL_FORMS': len(existing)}
    rows = [(part.pk, part.constituent_id) for part in existing] + [('', constituent.pk) for constituent in constituents]
    for index, (pk, constituent) in enumerate(rows):
        data.update({f'{prefix}-{index}-id': pk, f'{prefix}-{index}-declaration': product.pk,
                     f'{prefix}-{index}-constituent': constituent, f'{prefix}-{index}-quantity': 1,
                     f'{prefix}-{index}-discount': 0})
    return formset(data, instance=product, prefix=prefix)


class CycleTests(TestCase):
    def setUp(self):
        self.machine, self.table, self.bundle, self.big = (add_product(pk) for pk in (1, 2, 3, 4))
        ProductSet.objects.create(declaration=self.bundle, constituent=self.machine)
        ProductSet.objects.create(declaration=self.big, constituent=self.bundle)

    def test_a_product_is_no_part_of_itself(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductSet.objects.create(declaration=self.table, constituent=self.table)
        formset = parts_formset(self.table, self.table)
        self.assertFalse(formset.is_valid())
        self.assertIn('Товар не может быть составляющей самого себя', formset.non_form_errors())

    def test_no_part_contains_the_set_however_deep(self):
        for part in (self.bundle, self.big):
            with self.subTest(part.pk):
                formset = parts_formset(self.machine, self.table, part)
                self.assertFalse(formset.is_valid())
                self.assertEqual(formset.non_form_errors(), [f'Составляющая {part} сама содержит этот товар'])

    def test_the_product_page_checks_the_parts(self):
        request = RequestFactory().post('/')
        request.user = ShopUser.objects.create(phone='+79160000002', is_staff=True, is_superuser=True)
        [inline] = [inline for inline in admin_site._registry[Product].get_inline_instances(request, self.machine)
                    if inline.model is ProductSet]
        formset = parts_formset(self.machine, self.big, formset=inline.get_formset(request, self.machine))
        self.assertFalse(formset.is_valid())
        self.assertEqual(formset.non_form_errors(), [f'Составляющая {self.big} сама содержит этот товар'])

    def test_sets_of_sets_without_a_cycle(self):
        self.assertTrue(parts_formset(self.big, self.table).is_valid())
        self.assertTrue(parts_formset(self.table, self.big).is_valid())
        self.assertTrue(parts_formset(Product(), self.big).is_valid())  # a new product is no part of anything

    def test_a_cycle_made_otherwise_counts_no_stock(self):
        ProductSet.objects.create(declaration=self.machine, constituent=self.big)
        with self.assertLogs('shop.models.product', 'ERROR') as logs:
            self.assertEqual(Product.get_stocks([self.machine.pk, self.table.pk]), {self.machine.pk: 0, self.table.pk: 0})
        self.assertIn(f'nested deeper than {MAX_SET_DEPTH}', logs.output[0])

    def test_staff_can_take_apart_a_cycle_made_otherwise(self):
        add_marketplace_sites()
        ProductSet.objects.create(declaration=self.machine, constituent=self.big)
        machine = Product.objects.get(pk=1)
        machine.num = -1  # as the product admin saves it, see ProductAdmin.save_model()
        with self.assertLogs('shop.models.product', 'ERROR'):
            machine.save(update_fields={'title', 'num', *Product.CONVERTED_FIELDS})
        self.assertEqual(dict(Product.objects.values_list('pk', 'num')), {1: -1, 2: 5, 3: -1, 4: -1})
        formset = parts_formset(self.machine)
        formset.data[f'{formset.prefix}-0-DELETE'] = 'on'
        self.assertTrue(formset.is_valid(), formset.errors)
        formset.save()
        self.assertFalse(ProductSet.objects.filter(declaration=self.machine).exists())

    def test_nested_sets_are_counted(self):
        with self.assertNoLogs('shop.models.product', 'ERROR'):
            self.assertEqual(Product.get_stocks([self.big.pk]), {self.big.pk: 0})


class SaveTests(TestCase):
    """ A product's save works out its prices only when it writes them, and passes on to its sets what it changed """
    def setUp(self):
        add_marketplace_sites()
        self.machine = add_product(1, price=600)
        self.table = add_product(2, price=200)
        self.bundle = add_product(3, price=800, recalculate_price=True)
        for part in (self.machine, self.table):
            ProductSet.objects.create(declaration=self.bundle, constituent=part)

    def row(self, product, *fields):
        return Product.objects.filter(pk=product.pk).values_list(*fields).get()

    def test_the_stock_alone_leaves_the_prices_and_the_rest(self):
        stale = Product.objects.get(pk=1)
        # as an import or an editor would, meanwhile
        Product.objects.filter(pk=1).update(cur_price=650, price=650, title='Новое название')
        Product.objects.filter(pk=3).update(price=900)
        stale.num = -1
        stale.save(update_fields=['num'])
        self.assertEqual(self.row(self.machine, 'num', 'price', 'title'), (-1, 650, 'Новое название'))
        self.assertEqual(self.row(self.bundle, 'num', 'price'), (-1, 900))  # reset, not priced again

    def test_an_order_line_resets_only_the_stock(self):
        stale = Product.objects.get(pk=1)
        Product.objects.filter(pk=1).update(cur_price=650, price=650, title='Новое название')
        user = ShopUser.objects.create(phone='+79160000001')
        [order] = Order.objects.bulk_create([Order(user=user, site=Site.objects.get_current())])  # without its signals
        OrderItem.objects.create(order=order, product=stale, quantity=1)
        self.assertEqual(self.row(self.machine, 'num', 'price', 'title'), (-1, 650, 'Новое название'))
        self.assertEqual(self.row(self.bundle, 'num', 'price'), (-1, 800))

    def test_every_reset_of_a_part_marks_the_set_for_the_marketplaces(self):
        """ Their tasks count the set's stock without saving it, so it stays reset once they have taken the mark """
        ozon = Integration.objects.create(name='Ozon', utm_source='ozon', source_site=Site.objects.get(domain='ozon.ru'),
                                          target_site=Site.objects.get_current(), enabled=True, uses_api=True)
        link = ProductIntegration.objects.create(product=self.bundle, integration=ozon)
        for part in (self.machine, self.table, self.machine):
            with self.subTest(part.pk):
                ProductIntegration.objects.filter(pk=link.pk).update(notify_stock=False)  # sent
                part.num = -1
                part.save(update_fields=['num'])
                link.refresh_from_db()
                self.assertTrue(link.notify_stock)

    def test_a_set_of_sets_counted_meanwhile_is_reset_again(self):
        big = add_product(4)
        ProductSet.objects.create(declaration=big, constituent=self.bundle)
        self.machine.num = -1
        self.machine.save(update_fields=['num'])
        Product.objects.get(pk=4).save_stock(2)  # as a storefront reads it, its parts left reset
        self.machine.save(update_fields=['num'])
        self.assertEqual(self.row(big, 'num'), (-1,))

    def test_a_set_is_priced_when_its_parts_change(self):
        """ As the product admin saves a new set before its parts """
        cushion = add_product(5, price=50)
        bundle = add_product(6, price=0, recalculate_price=True)
        ProductSet.objects.create(declaration=bundle, constituent=self.machine)
        part = ProductSet.objects.create(declaration=bundle, constituent=cushion, quantity=2)
        self.assertEqual(self.row(bundle, 'price'), (700,))
        part.delete()
        self.assertEqual(self.row(bundle, 'price'), (600,))
        fixed = add_product(7, price=100, cur_price=90, recalculate_price=False)  # not saved since its price was set
        ProductSet.objects.create(declaration=fixed, constituent=self.machine)
        self.assertEqual(self.row(fixed, 'price'), (100,))  # a set with a price of its own is left alone

    def test_new_prices_reprice_the_sets(self):
        Product.objects.filter(pk=3).update(title='Новое название')  # the set's other fields stay as they are
        self.machine.cur_price = 700
        self.machine.save()
        self.assertEqual(self.row(self.machine, 'price'), (700,))
        self.assertEqual(self.row(self.bundle, 'num', 'price', 'title'), (5, 900, 'Новое название'))

    def test_a_copy_without_the_currency_keeps_its_prices_and_reprices_the_sets(self):
        """ As the 1C import resets the stock of the products it priced """
        Product.objects.filter(pk=1).update(price=650)  # in roubles from a currency, which cur_price is not
        product = Product.objects.only('num').get(pk=1)
        product.num = -1
        with CaptureQueriesContext(connection) as context:
            product.save()
        self.assertEqual(self.row(self.machine, 'num', 'price'), (-1, 650))
        self.assertEqual(self.row(self.bundle, 'num', 'price'), (-1, Decimal(850)))
        # the set's prices are its parts' ones, not converted from its currency
        self.assertEqual([query['sql'] for query in context.captured_queries if 'shop_currency' in query['sql']], [])
