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

    def test_numbers_that_look_the_same_in_the_other_alphabet(self):
        for typed, others in (
            ('500е', ['500e']), ('500e', ['500е']), ('в92005', ['b92005']), ('100х100', ['100x100']),
            ('sk840', []), ('ю100', []),  # no such letters there
            ('500', []), ('мех', []),
        ):
            with self.subTest(typed):
                self.assertEqual(search.look_alikes(typed), others)

    def test_words_of_a_query(self):
        """ Each word once, but every preposition: what follows one isn't what is asked for """
        self.assertEqual(search.query_words('для ткани лапка доя машины, лапка'), ['для', 'ткани', 'лапка', 'для', 'машины'])
        self.assertEqual(search.query_words('1 для 2 для 3 4 5 6 7 8 9')[-1], '8')  # eight besides the prepositions

    def test_typing_errors(self):
        for word, right, errors in (('игла', 'игла', 0), ('игда', 'игла', 1), ('игл', 'игла', 1), ('иигла', 'игла', 1), ('илга', 'игла', 1),
                                    ('флезилин', 'флизелин', 2), ('саратов', 'салатово', 2), ('', 'игла', 4)):
            with self.subTest(word):
                self.assertEqual(search.typing_errors(word, right), errors)

    def test_nouns_that_lose_a_vowel(self):
        for word, stem, form in (
            ('замки', 'замк', 'замок'), ('замок', 'замок', 'замк'), ('катушек', 'катушек', 'катушк'), ('петли', 'петл', 'петел'), ('чехлы', 'чехл', 'чехол'),
            ('линейка', 'линейк', 'линеек'), ('линеек', 'линеек', 'линейк'), ('кольцо', 'кольц', 'колец'), ('колец', 'колец', 'кольц'),
            ('ремни', 'ремн', 'ремен'), ('ремень', 'ремен', 'ремн'),
        ):
            with self.subTest(word):
                self.assertIn(form, search.other_forms(word, stem))
        # no form of 'сложный' and 'сложение' is one of the other, and the rest have no such vowel
        for word, stem in (('сложных', 'сложн'), ('сложение', 'сложен'), ('игл', 'игла'), ('мел', 'мел'), ('sk840', 'sk840'), ('lock', 'lock')):
            with self.subTest(word):
                self.assertEqual(search.other_forms(word, stem), [])

    def test_part_numbers_of_a_product(self):
        for field, codes in (
            ('412 67 40-01', {'412674001'}),
            ('4125730-45 (920077-096)', {'412573045', '920077096'}),
            ('41682700 (Q6G0325000, Q6A0764000)', {'41682700', 'q6g0325000', 'q6a0764000'}),
            ('12494621/12450755', {'12494621', '12450755', '1249462112450755'}),
            ('40/365 101', {'40365101', '365101'}),
            ('Babylock D13-4-12E', {'d13412e', 'babylockd13412e'}),  # with the brand and without
            ('Janome797261002', {'797261002', 'janome797261002'}),
            ('413286545 кат.1-9', {'413286545kat19'}),
            ('В4471-02А', {'b447102a'}),  # in Cyrillic letters
            ("'; \\ 412'674", {'412674'}),
            ('A-12', set()), ('4082', set()), ('', set()),  # words will do
        ):
            with self.subTest(field):
                self.assertEqual(search.codes_of(field), codes)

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
        # ids of their own: one that the database gives may be 49, which products without a brand get
        self.singer = Manufacturer.objects.create(pk=1001, code='singer', name='Singer')
        self.janome = Manufacturer.objects.create(pk=1002, code='janome', name='Janome')
        self.gutermann = Manufacturer.objects.create(pk=1003, code='gutermann', name='Gutermann')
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
            ('ОВЕРЛОКИ', [4]),  # in another form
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

    def test_model_in_the_letters_of_the_other_alphabet(self):
        add_product(10, title='Пяльцы для Janome 500E', enabled=True, sites=[self.site])  # Latin
        add_product(11, title='Игловодитель Janome 500Е', enabled=True, sites=[self.site])  # Cyrillic
        add_product(12, title='Пяльцы 100х100', enabled=True, sites=[self.site])
        self.index()
        for text, ids in (('500e', [10, 11]), ('500е', [10, 11]), ('janome 500е', [10, 11]), ('пяльцы 500е', [10]), ('550е', [2]), ('100x100', [12])):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(sorted(product['id'] for product in data['results']), ids)
                self.assertNotIn('partial', data)

    def test_part_number_divided_in_any_way(self):
        for pk, partnumber in enumerate((
            '797261002 (2992499381668)', '200-347-008', '4125730-45 (920077-096)', 'B4471-02A', 'V901 4082 (415082)', '412026902s',
            '41682700 (Q6G0325000, Q6A0764000)', '12494621/12450755', 'Babylock D13-4-12E', '647121 Col.141', '200-200-105',
        ), 20):
            add_product(pk, title='Лапка', partnumber=partnumber, enabled=True, sites=[self.site])
        self.index()
        for pk, texts in (
            (20, ('797261002', '797-261-002', '2992499381668', '797261002 (2992499381668)')),
            (21, ('200347008', '200-347-008', '200 347 008', '200.347.008', '200–347–008', '200-347')),
            (22, ('412573045', '412 57 30-45', '4125730-45', '4125730', '920077096', '920077-096', '920077', '4125730-45 (920077-096)')),
            (23, ('B4471-02A', 'b447102a', 'B 4471 02 A', 'B4471', 'В4471-02А', 'и4471-02ф')),  # and in Cyrillic, and in the other layout
            (24, ('V9014082', 'V901 4082', 'v 901-4082', '415082', '415 082', 'V901 4082 (415082)')),
            (25, ('412026902', '412 02 69-02', '4120269-02', '4120269', '412026902s')),
            (26, ('41682700', 'Q6G0325000', 'q6a 0764 000', '41682700 (Q6G0325000, Q6A0764000)')),
            (27, ('12494621', '12450755', '12494621/12450755')),
            (28, ('D13-4-12E', 'D13412E', 'Babylock D13-4-12E')),
            (29, ('647121', '141', '647121 141', '647121 Col.141')),
            (30, ('200-200-105', '200200105')),  # with a word twice
        ):
            for text in (*texts, f'лапка {texts[1]}', f'{texts[1]} лапка'):
                with self.subTest(text):
                    data = self.get(text)
                    self.assertEqual([product['id'] for product in data['results']], [pk])
                    self.assertNotIn('partial', data)

    def test_numbers_that_are_no_part_number(self):
        add_product(20, title='Лапка', partnumber='200-203-104', enabled=True, sites=[self.site])
        add_product(21, title='Стол 200 203 см', enabled=True, sites=[self.site])
        add_product(22, title='Стол', partnumber='777-888-999', enabled=False, sites=[self.site])
        self.index()
        self.assertEqual(self.ids('2002'), [])  # a model, not the beginning of 200-203-104
        self.assertEqual(self.ids('200 203'), [20, 21])  # may be either
        self.assertEqual(self.ids('стол 203 200'), [21])
        self.assertEqual(self.ids('777-888-999', enabled=1), [])
        self.assertEqual(self.ids('777888999', enabled=1), [])

    def test_very_part_number_first(self):
        """ Though those that only begin so are ordered more and it is out of stock """
        for pk, partnumber, num in ((20, '744506-127', 5), (21, '744506-1', 0), (22, '744506-13', 5)):
            add_product(pk, title='Нитки', partnumber=partnumber, num=num, enabled=True, sites=[self.site])
        self.index()
        ProductSearchData.objects.filter(product__in=[20, 22]).update(popularity=500)
        for text in ('744506-1', '7445061', '744 506 1', 'нитки 744506-1'):
            with self.subTest(text):
                found = self.ids(text)
                self.assertEqual((found[0], set(found)), (21, {20, 21, 22}))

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
        self.assertEqual(self.ids('zinger'), [1])  # added to an earlier synonym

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
        for text, correction, first in (('аверлок', 'оверлок', 4), ('singre', 'singer', 1), ('шпулльки', 'шпульки', 7), ('швейная машына', 'швейная машина', 1),
                                        ('жданоме', 'джаноме', 2)):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(data['correction'], correction)
                self.assertIn(first, [product['id'] for product in data['results']])
                self.assertNotIn('partial', data)

    def test_other_forms_of_a_noun(self):
        """ 'замок' and 'замки': the stemmer, which only cuts endings off, takes them for two words """
        hooks = Category.objects.create(name='Крючки и спицы', slug='hooks', parent=self.machines.parent)
        for pk, title, fields in (
            (10, 'Рамочный замок 15см', {'type_prefix': 'Замок для сумки'}),
            (11, 'Набор ниток', {'type_prefix': 'Набор ниток', 'num': 5}),
            (12, 'Нитки швейные', {'type_prefix': 'Нитки швейные', 'num': 5}),
            (13, 'Крючок стальной', {'type_prefix': 'Крючок для вязания'}),
            (14, 'Спицы 7мм', {'type_prefix': 'Спицы для вязания', 'categories': [hooks]}),
            (15, 'Лапка для петли', {'type_prefix': 'Лапка для швейной машины'}),
            (16, 'Язычок для молнии', {}),
        ):
            add_product(pk, title=title, enabled=True, sites=[self.site], **fields)
        self.index()
        SearchSynonym.objects.create(words='бегунок', meanings='язычок для молнии')
        cache.clear()
        for text, ids in (('замки', [10]), ('лапки для петель', [15]), ('бегунки', [16])):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual([product['id'] for product in data['results']], ids)
                self.assertNotIn('correction', data)
                self.assertNotIn('partial', data)
        # the type that is one is ahead of the type that only mentions it in that form
        found = self.ids('нитки')
        self.assertLess(found.index(12), found.index(11))
        # needles are no hook, although they share a category with hooks
        self.assertEqual(self.ids('крючок 7мм'), [13])

    def test_words_typed_without_a_space(self):
        for text, correction, ids in (('сумкадля машины', 'сумка для машины', [3]), ('memorycraft', 'memory craft', [2]),
                                      ('singer4423', 'singer 4423', [1]), ('synger4423', 'singer 4423', [1])):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(data['correction'], correction)
                self.assertEqual([product['id'] for product in data['results']], ids)
                self.assertNotIn('partial', data)

    def test_the_rest_of_the_query_confirms_a_correction(self):
        """ One error in a short word may be any other word, unless a product has that and all the others """
        for text, correction, ids in (('singer heavu', 'singer heavy', [1]), ('ыглы schmetz', 'иглы schmetz', [5])):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual((data['correction'], [product['id'] for product in data['results']]), (correction, ids))
                self.assertNotIn('partial', data)
        for text in ('heavu', 'ыглы', 'janome heavu'):  # nothing confirms it: Janome has no such machine
            with self.subTest(text):
                self.assertNotIn('correction', self.get(text))

    def test_keyboard_layout(self):
        add_product(10, title='Юбка', enabled=True, sites=[self.site])
        search.update_index([10])
        for text, correction, found in (('l;fyjvt', 'джаноме', 2), ('jdthkjr', 'оверлок', 4), ('ыштпук', 'singer', 1), ('.,rf', 'юбка', 10)):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(data['correction'], correction)
                self.assertIn(found, [product['id'] for product in data['results']])

    def test_what_is_only_described(self):
        """ A machine for thick fabrics is no fabric, but the closest to it here """
        data = self.get('ткань')
        self.assertEqual([product['id'] for product in data['results']], [1])
        self.assertIs(data['partial'], True)
        add_product(10, title='Ткань хлопковая', enabled=True, sites=[self.site], descr='С толстыми нитками')
        search.update_index([10])
        data = self.get('ткань')
        self.assertEqual([product['id'] for product in data['results']], [10])
        self.assertNotIn('partial', data)
        self.assertEqual(self.ids('толстая ткань'), [10])  # one of the words that name the thing may be described
        self.assertEqual(sorted(self.ids('машина для толстой ткани')), [1])  # and what it is for

    def test_closest_keep_the_thing(self):
        """ When nothing is just that: the same thing for something else, not something else for the same """
        for pk, title in ((10, 'Пенал дорожный'), (11, 'Спицы круговые'), (12, 'Шнур эластичный'), (13, 'Лента атласная')):
            add_product(pk, title=title, enabled=True, sites=[self.site], descr='Атласный шнур' if pk == 10 else '')
        search.update_index()
        for text, ids in (('пенал для спиц', [10]), ('пенал для спиц brother', [10]), ('атласный шнур', [12, 13]), ('шнур janome 123', [12])):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(sorted(product['id'] for product in data['results']), ids)
                self.assertIs(data['partial'], True)

    def test_closest_have_the_whole_name_if_any_do(self):
        """ Not the threads for a machine beside the machines, when none of them is for leather """
        add_product(10, title='Нитки швейные', enabled=True, sites=[self.site], descr='Для любой машины')
        search.update_index([10])
        data = self.get('швейная машина для кожи brother')
        self.assertIn(1, [product['id'] for product in data['results']])
        self.assertNotIn(10, [product['id'] for product in data['results']])
        self.assertIs(data['partial'], True)

    def test_short_number_alone_is_not_close(self):
        self.assertEqual(self.ids('юки 1024'), [])
        self.assertEqual(self.ids('singer 1024'), [1])
        self.assertEqual(self.ids('1024'), [6])
        self.assertEqual(self.ids('юки 98402228'), [8])

    def test_mistyped_and_repeated_words(self):
        for text, first in (('сумка доя швейной машины', 3), ('машинка машинка', 1), ('машинка неизвестная', 1)):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual(data['results'][0]['id'], first)
                self.assertGreater(data['results'][0]['rank'], 0.1)
        self.assertNotIn('partial', self.get('сумка доя швейной машины'))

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

    def test_brand_alone_by_the_value_of_the_orders(self):
        """ Its machines before its needles, that are ordered more often """
        add_product(20, title='Иглы Singer 2020', enabled=True, sites=[self.site], manufacturer=self.singer, price=200, type_prefix='Иглы для швейных машин')
        Product.objects.filter(pk=1).update(price=30000)
        search.update_index()
        ProductSearchData.objects.filter(pk=20).update(popularity=300)
        ProductSearchData.objects.filter(pk=1).update(popularity=100)
        self.assertEqual(self.ids('singer'), [1, 20])
        self.assertEqual(self.ids('иглы singer'), [20])

    def test_type_of_more_words(self):
        """ 'Нитки швейные' are the thread asked for, scissors of its category are not """
        category = Category.objects.create(name='Нитки', slug='threads', parent=self.machines.parent)
        add_product(20, title='Ножницы для ниток', enabled=True, sites=[self.site], categories=[category], type_prefix='Ножницы для рукоделия')
        add_product(21, title='Dor Tak №40/2', enabled=True, sites=[self.site], type_prefix='Нитки швейные')
        search.update_index()
        self.assertEqual(self.ids('нитки')[-1], 20)

    def test_what_a_title_says_after_a_preposition_is_not_the_thing(self):
        add_product(10, title='Лапка для машин с вертикальным челноком', type_prefix='Лапка', enabled=True, sites=[self.site])
        add_product(11, title='Челнок LK150', type_prefix='Запчасть для вязальной машины', enabled=True, sites=[self.site])
        self.index()
        ProductSearchData.objects.filter(product=10).update(popularity=5)
        self.assertEqual(self.ids('челнок'), [11, 10])

    def test_short_description_does_not_name_the_product(self):
        Product.objects.filter(pk=4).update(shortdescr='<li>японская сборка</li><li>для тонкой ткани</li>')
        add_product(10, title='Ткань Blooms', enabled=True, sites=[self.site])
        self.index()
        answer = self.get('ткань японская')
        self.assertTrue(answer['partial'])
        self.assertEqual(answer['results'][0]['id'], 10)

    def test_types_take_turns_for_a_general_word(self):
        for pk, type_prefix in ((20, 'Нитки швейные'), (21, 'Нитки швейные'), (22, 'Нитки швейные'), (23, 'Нитки шпульные')):
            add_product(pk, title=f'Нитки цвет {pk}', type_prefix=type_prefix, manufacturer=self.gutermann, enabled=True, num=5, sites=[self.site])
        self.index()
        for pk, popularity in ((20, 90), (21, 80), (22, 70), (23, 20), (6, 0)):
            ProductSearchData.objects.filter(product=pk).update(popularity=popularity)
        self.assertEqual(self.ids('нитки'), [20, 23, 21, 22, 6])
        self.assertEqual(self.ids('нитки gutermann'), [20, 21, 22, 23, 6])  # one brand's: the best first
        # pages, filters, facets and titles go by the same order
        self.assertEqual([self.ids('нитки', page=page, page_size=2) for page in (1, 2, 3)], [[20, 23], [21, 22], [6]])
        Product.objects.filter(pk=20).update(num=0)
        self.assertEqual(self.ids('нитки', instock=1)[:2], [21, 23])
        answer = self.get('нитки', manufacturer=self.gutermann.pk, cost='1-100000')
        self.assertEqual(answer['count'], 5)
        self.assertEqual([choice[0] for choice in answer['filters']['manufacturer']['choices']], [self.gutermann.pk])
        self.assertEqual(self.get('нитки', ta=1)['results'][:2], ['Нитки цвет 21', 'Нитки цвет 23'])

    def test_pages_of_equal_products(self):
        for pk in range(30, 60):
            add_product(pk, title='Пуговица', type_prefix=f'Пуговицы {pk % 3}', enabled=True, sites=[self.site])
        self.index()
        Product.objects.filter(pk__in=range(30, 60, 4)).update(isnew=True)  # they are moved in the table
        everything = self.ids('пуговица', page_size=100)
        self.assertEqual(len(everything), 30)
        self.assertEqual([pk for page in range(1, 7) for pk in self.ids('пуговица', page=page, page_size=5)], everything)
        self.assertEqual(everything[:6], [30, 31, 32, 33, 34, 35])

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

    def test_words_that_are_not_close_enough(self):
        """ Another word is no typing error: a wrong product is worse than none """
        for pk in range(70, 95):
            add_product(pk, title=f'Гайка салатовая {pk}', enabled=True, sites=[self.site])
        self.index()
        for text in ('чайка', 'саратов', 'сингл', 'ро', 'иг'):
            with self.subTest(text):
                self.assertNotIn('correction', self.get(text))
        self.assertEqual(self.get('гафка')['correction'], 'гайка')
        self.assertEqual(self.get('салатавоя')['correction'], 'салатовая')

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
            call_command('evaluate_search', paths['queries'], site=self.site.domain, stdout=output, **options)
            rows = {}
            for name in ('sheet', 'key') if baseline is not None else ():
                with open(paths[name], encoding='utf-8-sig', newline='') as file:
                    rows[name] = list(csv.reader(file, delimiter=';'))[1:]
            return output.getvalue(), rows

    def test_report(self):
        output, _ = self.evaluate('аверлок', 'шпульки brother', 'бернина', '')
        self.assertIn('аверлок [1] → оверлок', output)
        self.assertIn('шпульки brother [1] closest', output)
        self.assertIn('3 queries: 1 found nothing (33%), 1 only the closest products, 1 corrected', output)

    def test_sheet_to_compare(self):
        """ The lists of both searches, and in another file which of them is ours """
        output, rows = self.evaluate('оверлок', 'singer', 'сумка', baseline={'оверлок': [4, 1], 'singer': [], 'сумка': [999]})
        self.assertIn('Baseline: 3 queries, 1 found nothing; 25% of its first 10 are among ours', output)
        ours = {query: row[int(number)] for (query, number), row in zip(rows['key'], rows['sheet'])}
        self.assertEqual(ours, {'оверлок': 'Family ML645D', 'singer': 'Singer Heavy Duty 4423', 'сумка': 'Сумка для швейных машин'})
        self.assertIn('ничего не найдено', rows['sheet'][1])
        self.assertIn('№ 999, нет в каталоге', rows['sheet'][2])
