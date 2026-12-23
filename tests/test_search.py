"""
The product search (shop/search.py): what the index holds, how a customer's words find the products and in which
order, and what the product list tells about it. See settings.py on how to run.
"""
import csv
import datetime
import io
import json
import os
import tempfile
from unittest import mock

from django.contrib.sites.models import Site
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from shop import search
from shop.admin.forms import ProductAdminForm
from shop.models import Category, Manufacturer, Order, OrderItem, Product, ProductSearchData, SearchSynonym, SearchWord, ShopUser
from shop.tasks.workflow import update_search_index

from .clients import StorefrontClient, add_storefront_key
from .fixtures import add_catalog, add_product


class WordsTests(SimpleTestCase):
    def test_words(self):
        for text, words in (
            ('  Швейная   МАШИНКА! ', ['швейная', 'машинка']),
            ('ml-645 d', ['ml', '645', 'd']),
            ('SK840/SRP60N', ['sk840', 'srp60n']),
            ('игла 2.5 мм', ['игла', '2.5', 'мм']),
            ('нитки №40', ['нитки', '40']),
            ("д'артаньян & (мышь) | !*:", ['д', 'артаньян', 'мышь']),
            ('нитки\x00\n_черные_', ['нитки', 'черные']),
            ('%%%', []),
            ('', []),
        ):
            with self.subTest(text):
                self.assertEqual(search.split_words(text), words)

    def test_letters_of_the_other_alphabet(self):
        """ As the titles have them, typed with the wrong layout on """
        for typed, word in (
            ('Мadeira', 'madeira'),  # the first letter is Cyrillic
            ('SК840', 'sk840'),  # and here the second
            ('нитkи', 'нитки'),  # a Latin k
            ('джинсs', 'джинсs'),  # no such letter there: left as it is
            ('janome', 'janome'),
        ):
            with self.subTest(typed):
                self.assertEqual(search.split_words(typed), [word])

    def test_long_query_is_cut(self):
        self.assertLessEqual(len(search.normalize('нитки ' * 1000)), search.MAX_LENGTH)


class Base(TestCase):
    def setUp(self):
        cache.clear()  # the synonyms
        add_storefront_key()
        self.site = Site.objects.get_current()
        root = add_catalog()
        self.machines = Category.objects.create(name='Швейные машины', slug='machines', parent=root)
        self.overlocks = Category.objects.create(name='Оверлоки и коверлоки', slug='overlocks', parent=root)
        self.needles = Category.objects.create(name='Иглы для машин', slug='needles', parent=root)
        self.singer = Manufacturer.objects.create(code='singer', name='Singer')
        self.janome = Manufacturer.objects.create(code='janome', name='Janome')
        self.gutermann = Manufacturer.objects.create(code='gutermann', name='Gutermann')
        self.client = StorefrontClient()
        for pk, title, fields, category in (
            (1, 'Singer Heavy Duty 4423', {'whatisit': 'Швейная машина', 'manufacturer': self.singer, 'descr': 'Шьёт толстые ткани'}, self.machines),
            (2, 'Memory Craft 550e', {'whatisit': 'Вышивальная машина', 'manufacturer': self.janome}, self.machines),
            (3, 'Сумка для швейных машин', {'type_prefix': 'Сумка для швейной машины'}, None),
            (4, 'Family ML645D', {'whatisit': 'Оверлок'}, self.overlocks),
            (5, 'Иглы для джинсы №100 Schmetz 5 шт', {'type_prefix': 'Иглы для швейных машин'}, self.needles),
            (6, 'Нитки Gütermann Cotton №30 цвет 1024', {'type_prefix': 'Нитки для вышивки', 'manufacturer': self.gutermann}, None),
            (7, 'Шпульки Janome в коробке, 25 шт', {'type_prefix': 'Шпульки', 'manufacturer': self.janome}, None),
            (8, 'Мadeira Super Stable', {'partnumber': '98402228'}, None),
            (9, 'Каретка для SK840/SRP60N', {}, None),
        ):
            add_product(pk, title=title, enabled=True, sites=[self.site], categories=[category] if category else [], **fields)
        self.index()

    def index(self):
        search.update_index()
        search.update_words()

    def get(self, text, **params):
        response = self.client.get('/api/v0/products/', {'text': text, **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def ids(self, text, **params):
        return [product['id'] for product in self.get(text, **params)['results']]


class SearchTests(Base):
    def test_finds_by(self):
        for text, ids in (
            ('singer', [1]),  # the brand
            ('memory craft', [2]),
            ('janome memory', [2]),  # the brand and the title
            ('оверлок', [4]),  # the type
            ('коверлок', [4]),  # the category
            ('ТОЛСТАЯ ткань', [1]),  # the description, in another form
            ('98402228', [8]), ('984022', [8]),  # the start of a part number
            ('madeira', [8]),  # though the title has a Cyrillic letter in it
            ('gutermann', [6]), ('gütermann', [6]),
        ):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(sorted(product['id'] for product in data['results']), ids)
                self.assertNotIn('correction', data)
                self.assertNotIn('partial', data)

    def test_model_written_in_any_way(self):
        for text in ('ml645d', 'ML 645D', 'ml-645 d', 'ml645', 'family 645'):
            with self.subTest(text):
                self.assertEqual(self.ids(text), [4])
        for text in ('sk840', 'sk 840', 'srp60n', 'SRP-60'):
            with self.subTest(text):
                self.assertEqual(self.ids(text), [9])
        add_product(10, title='Juki MO-654DE', enabled=True, sites=[self.site])
        search.update_index([10])
        for text in ('mo654', 'mo-654de', 'MO 654 DE', 'mo654de'):
            with self.subTest(text):
                self.assertEqual(self.ids(text), [10])

    def test_machines_before_their_accessories(self):
        for text in ('швейная машина', 'швейная машинка', 'швейные машины'):
            with self.subTest(text):
                ids = self.ids(text)
                self.assertEqual(ids[0], 1)
                self.assertIn(3, ids)

    def test_what_follows_a_preposition_is_not_what_is_asked_for(self):
        """ A bag for a sewing machine is no sewing machine, even when the machine's description has a bag """
        Product.objects.filter(pk=1).update(descr='В комплекте сумка')
        ProductSearchData.objects.filter(pk=1).update(popularity=1000)
        search.update_index([1])
        self.assertEqual(self.ids('сумка для швейной машины')[0], 3)

    def test_synonyms(self):
        self.assertEqual(sorted(self.ids('джаноме')), [2, 7])
        self.assertEqual(self.ids('иголки для джинсов'), [5])
        self.assertEqual(self.ids('нитки для вышивания'), [6])
        self.assertEqual(self.ids('оверлок merrylock'), [4])

    def test_synonym_of_staff_works_at_once(self):
        self.assertEqual(self.ids('бобина'), [])
        with self.captureOnCommitCallbacks(execute=True):
            SearchSynonym.objects.create(words='бобина, катушка для нижней нитки', meanings='шпулька')
        self.assertEqual(self.ids('бобина'), [7])
        self.assertEqual(self.ids('катушка для нижней нитки janome'), [7])
        self.assertNotIn(7, self.ids('катушка'))  # a word of the phrase alone is not the phrase
        self.assertEqual(self.ids('шпулька'), [7])
        with self.captureOnCommitCallbacks(execute=True):
            SearchSynonym.objects.filter(words__startswith='бобина').delete()  # as the action of the admin's list does
        self.assertEqual(self.ids('бобина'), [])

    def test_corrects_typing_errors(self):
        for text, correction, first in (('аверлок', 'оверлок', 4), ('zinger', 'singer', 1), ('швейная машына', 'швейная машина', 1),
                                        ('жданоме', 'джаноме', 2)):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(data['correction'], correction)
                self.assertIn(first, [product['id'] for product in data['results']])
                self.assertNotIn('partial', data)

    def test_keyboard_layout(self):
        for text, correction, found in (('l;fyjvt', 'джаноме', 2), ('jdthkjr', 'оверлок', 4), ('ыштпук', 'singer', 1)):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(data['correction'], correction)
                self.assertIn(found, [product['id'] for product in data['results']])

    def test_some_of_the_words(self):
        """ What the shop doesn't have: the nearest it has, and the list says so """
        data = self.get('шпульки brother')
        self.assertEqual([product['id'] for product in data['results']], [7])
        self.assertIs(data['partial'], True)
        data = self.get('шпульки singer janome')  # every word is known, no product has them all
        self.assertEqual(data['results'][0]['id'], 7)
        self.assertIs(data['partial'], True)

    def test_nothing_found(self):
        for text in ('бернина', 'квартира в ипотеку', '%%%', 'для', "'", ':*', 'a' * 5000):
            with self.subTest(text[:20]):
                data = self.get(text)
                self.assertEqual((data['count'], data['results']), (0, []))
                self.assertNotIn('correction', data)
                self.assertNotIn('partial', data)

    def test_popular_and_available_first(self):
        user = ShopUser.objects.create(phone='+79160000001')
        for pk in (21, 22, 23, 24):
            add_product(pk, title='Ножницы портновские', enabled=True, sites=[self.site])
        for pk, count, fields in ((22, 3, {}), (23, 9, {'status': Order.STATUS_CANCELED}), (24, 9, {'created': timezone.now() - datetime.timedelta(days=400)})):
            for order in Order.objects.bulk_create(Order(user=user, site=self.site, **fields) for _ in range(count)):
                if 'created' in fields:
                    Order.objects.filter(pk=order.pk).update(**fields)
                OrderItem.objects.bulk_create([OrderItem(order=order, product_id=pk, product_price=1000)])
        self.index()
        self.assertEqual(self.ids('ножницы'), [22, 21, 23, 24])  # canceled and old orders don't count
        Product.objects.filter(pk=22).update(num=0)
        self.assertEqual(self.ids('ножницы'), [21, 23, 24, 22])
        Product.objects.filter(pk=21).update(num=-1)  # waits to be counted
        self.assertEqual(self.ids('ножницы')[0], 21)

    def test_picking_a_filter_does_not_change_the_words(self):
        """ The filters narrow what the text finds: it isn't searched for again in what they leave """
        self.assertEqual(self.ids('singer', manufacturer=self.janome.pk), [])
        data = self.get('аверлок', cost='5000-9000')
        self.assertEqual((data['count'], data['correction']), (0, 'оверлок'))

    def test_products_that_the_storefront_does_not_list(self):
        """ They don't stand for a word: with the flag the word finds nothing, so it is corrected """
        add_product(30, title='Аверлок', enabled=True, show_on_sw=False, sites=[self.site])
        search.update_index([30])
        self.assertEqual(self.ids('аверлок'), [30])
        self.assertEqual(self.ids('аверлок', show_on_sw='true'), [4])

    def test_correction_is_a_word_of_the_storefront(self):
        """ The words come from the whole catalog: neither the word itself nor one that finds nothing here will do """
        for pk in range(40, 52):
            add_product(pk, title=f'Аверлог {pk}', enabled=True)  # on no site
        self.index()
        for text in ('шпульки аверлог', 'шпульки аверлогг'):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual([product['id'] for product in data['results']], [7])
                self.assertNotIn('correction', data)
                self.assertIs(data['partial'], True)

    def test_right_words_are_not_corrected(self):
        """ Words of products that this storefront doesn't sell, and those with synonyms """
        add_product(60, title='Finger Protector', enabled=True, sites=[self.site])
        for pk in range(61, 64):
            add_product(pk, title=f'Linger {pk}', enabled=True)
        self.index()
        self.assertNotIn('correction', self.get('linger'))
        SearchSynonym.objects.create(words='гингер', meanings='ginger')
        cache.clear()
        add_product(65, title='Гинген', enabled=True, sites=[self.site])
        self.index()
        self.assertNotIn('correction', self.get('гингер'))
        self.assertEqual(self.get('гингенн')['correction'], 'гинген')

    def test_rare_misspelling_of_a_common_word(self):
        """ A title with a typing error doesn't make it a word """
        add_product(30, title='Аверлок', enabled=True, show_on_sw=False, sites=[self.site])
        for pk in range(31, 42):
            add_product(pk, title=f'Нож для оверлока {pk}', enabled=True, whatisit='Оверлок', sites=[self.site])
        self.index()
        data = self.get('аверлок', show_on_sw='true')
        self.assertEqual((data['correction'], data['count']), ('оверлок', 12))

    def test_facets_and_typeahead_of_a_corrected_query(self):
        data = self.get('жданоме')
        self.assertEqual(data['filters']['manufacturer']['choices'], [[self.janome.pk, 'Janome']])
        data = self.get('жданоме', ta=1)
        self.assertEqual(sorted(data['results']), ['Memory Craft 550e', 'Шпульки Janome в коробке, 25 шт'])
        self.assertNotIn('filters', data)


class IndexTests(Base):
    def vector(self, pk):
        return Product.objects.values_list('fts_vector', flat=True).get(pk=pk)

    def test_only_what_changed_is_written(self):
        self.assertEqual(search.update_index(), 0)
        Product.objects.filter(pk=1).update(title='Singer 4432')
        self.assertEqual(search.update_index(), 1)

    def test_in_chunks(self):
        Product.objects.update(fts_vector=None)
        with mock.patch.object(search, 'INDEX_CHUNK', 4):
            self.assertEqual(search.update_index(), 9)

    def test_nightly_task_picks_up_what_no_save_tells(self):
        Manufacturer.objects.filter(pk=self.singer.pk).update(name='Necchi')
        Category.objects.filter(pk=self.overlocks.pk).update(name='Краеобмёточные машины')
        self.assertEqual(update_search_index(), 2)
        self.assertEqual(self.ids('necchi'), [1])
        self.assertIn(4, self.ids('краеобмёточная'))
        self.assertTrue(SearchWord.objects.filter(word='necchi').exists())
        self.assertTrue(SearchWord.objects.filter(word='джаноме').exists())  # of a synonym

    def test_inactive_categories_do_not_count(self):
        self.assertIn('коверлок', self.vector(4))
        Category.objects.filter(pk=self.overlocks.pk).update(active=False)
        search.update_index()
        self.assertNotIn('коверлок', self.vector(4))

    def test_keywords(self):
        """ Those of staff are locked, and the index's own counts leave them """
        search.set_keywords(Product.objects.get(pk=1), 'для кожи, для начинающих')
        search.update_index([1])
        self.assertEqual(self.ids('машинка для кожи'), [1])
        data = ProductSearchData.objects.get(pk=1)
        self.assertEqual((data.keywords, data.keywords_locked), ('для кожи, для начинающих', True))

    def test_saved_product(self):
        """ As the task of the admin does """
        Product.objects.filter(pk=3).update(title='Чехол')
        Product.objects.get(pk=3).update_fts_vector()
        self.assertEqual(self.ids('чехол'), [3])

    def test_index_is_used(self):
        """ See test_db_indexes.py """
        with connection.cursor() as cursor:
            cursor.execute('SET LOCAL enable_seqscan = off')
        found = search.Search('швейная машинка', Product.objects.all())
        self.assertIn('fts_vector', Product.objects.filter(fts_vector=search.ParsedQuery(found.query)).explain())
        self.assertIn('shop_searchword_trgm', SearchWord.objects.filter(word__trigram_similar='аверлок').explain())


class ProductFormTests(Base):
    """ The words for the search on the product's page """
    def form(self, keywords, pk=1):
        product = Product.objects.get(pk=pk)
        form = ProductAdminForm({'search_keywords': keywords}, instance=product)
        for name in set(form.fields) - {'search_keywords'}:  # as mass editing does with the fields that aren't changed
            del form.fields[name]
        return product, form

    def save(self, keywords):
        product, form = self.form(keywords)
        self.assertTrue(form.is_valid(), form.errors)
        form.save_search_keywords(product)

    def test_words(self):
        self.save('')
        self.assertFalse(ProductSearchData.objects.get(pk=1).keywords_locked)  # nothing changed
        self.save('для кожи')
        data = ProductSearchData.objects.get(pk=1)
        self.assertEqual((data.keywords, data.keywords_locked), ('для кожи', True))
        self.assertEqual(self.form('')[1].initial['search_keywords'], 'для кожи')
        self.save('')  # cleared for good
        data = ProductSearchData.objects.get(pk=1)
        self.assertEqual((data.keywords, data.keywords_locked), ('', True))

    def test_product_without_data(self):
        ProductSearchData.objects.all().delete()
        self.assertEqual(self.ids('singer'), [1])  # is found all the same
        self.save('для кожи')
        self.assertEqual(ProductSearchData.objects.get(pk=1).keywords, 'для кожи')


class EvaluateSearchTests(Base):
    def evaluate(self, *queries, baseline=None):
        with tempfile.TemporaryDirectory() as directory:
            paths = {name: os.path.join(directory, name) for name in ('queries', 'baseline', 'sheet', 'key')}
            with open(paths['queries'], 'w', encoding='utf-8') as file:
                file.write('\n'.join(queries))
            options = {}
            if baseline is not None:
                with open(paths['baseline'], 'w', encoding='utf-8') as file:
                    json.dump(baseline, file)
                options = {name: paths[name] for name in ('baseline', 'sheet', 'key')}
            output = io.StringIO()
            call_command('evaluate_search', paths['queries'], site=self.site.domain, all=True, stdout=output, **options)
            rows = {}
            for name in ('sheet', 'key') if baseline is not None else ():
                with open(paths[name], encoding='utf-8-sig', newline='') as file:
                    rows[name] = list(csv.reader(file, delimiter=';'))[1:]
            return output.getvalue(), rows

    def test_report(self):
        output, _ = self.evaluate('аверлок', 'шпульки brother', 'бернина', '')
        self.assertIn('аверлок [1] → оверлок', output)
        self.assertIn('шпульки brother [1] some words', output)
        self.assertIn('3 queries: 1 found nothing (33%), 1 by some of the words, 1 corrected', output)

    def test_sheet_to_compare(self):
        """ The lists of both searches, and in another file which of them is ours """
        output, rows = self.evaluate('оверлок', 'singer', 'сумка', baseline={'оверлок': [4, 1], 'singer': [], 'сумка': [999]})
        self.assertIn('Baseline: 3 queries, 1 found nothing; 25% of its first 10 are among ours', output)
        ours = {query: row[int(number)] for (query, number), row in zip(rows['key'], rows['sheet'])}
        self.assertEqual(ours, {'оверлок': 'Family ML645D', 'singer': 'Singer Heavy Duty 4423', 'сумка': 'Сумка для швейных машин'})
        self.assertIn('ничего не найдено', rows['sheet'][1])
        self.assertIn('№ 999, нет в каталоге', rows['sheet'][2])
