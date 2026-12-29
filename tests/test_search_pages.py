"""
What a search finds besides products (shop/search_pages.py): the site's categories, stores and blog entries, in the product
list and in the suggestions of the search box. See settings.py on how to run.
"""
import datetime

from django.contrib.sites.models import Site
from django.core.cache import cache
from django.utils import timezone

from blog.models import Entry
from sewingworld.models import SiteProfile
from shop.models import Category, SearchSynonym, ShopUser, Store

from .clients import StorefrontClient
from .fixtures import add_catalog, add_city, add_product
from .test_search import Base


class PagesBase(Base):
    def pages(self, text, **params):
        return self.get(text, **params).get('pages', {})

    def suggested(self, text):
        response = self.client.get('/api/v0/products/suggestions/', {'text': text, 'enabled': 1})
        self.assertEqual(response.status_code, 200)
        return response.json()


class CategoryTests(PagesBase):
    def setUp(self):
        super().setUp()
        self.accessories = self.add('Аксессуары для швейных машин', self.machines.parent, 20)
        self.feet = self.add('Лапки для Janome', self.accessories, 21, 22, description='<p class="overlock">Подходят для моделей серии <b>Skyline</b>.</p>')
        self.zippers = self.add('Молнии', self.machines.parent, 23)
        self.length = self.add('Длина 40 см', self.zippers, 24)
        cache.clear()

    def add(self, name, parent, *products, **fields):
        category = Category.objects.create(name=name, slug=f'c{products[0] if products else 0}', parent=parent, **fields)
        for pk in products:
            add_product(pk, title=f'Деталь {pk}', enabled=True, sites=[self.site], categories=[category])
        return category

    def names(self, text):
        return [category['name'] for category in self.pages(text).get('categories', ())]

    def test_answer(self):
        self.assertEqual(self.pages('лапки'), {
            'categories': [{'id': self.feet.pk, 'name': 'Лапки для Janome', 'path': 'c20/c21', 'parents': ['Аксессуары для швейных машин']}],
            'entries': [],
        })

    def test_the_thing_comes_before_what_is_for_it(self):
        self.assertEqual(self.names('швейная машина'), ['Швейные машины', 'Аксессуары для швейных машин'])
        self.assertEqual(self.names('аксессуары для швейной машины'), ['Аксессуары для швейных машин'])

    def test_name_that_says_no_more_than_the_query_comes_first(self):
        self.add('Оверлоки', self.overlocks, 25)
        cache.clear()
        self.assertEqual(self.names('оверлок'), ['Оверлоки', 'Оверлоки и коверлоки'])

    def test_larger_ones_first(self):
        self.add('Лапки для Pfaff', self.accessories, 26, 27, 28)
        cache.clear()
        self.assertEqual(self.names('лапка'), ['Лапки для Pfaff', 'Лапки для Janome'])

    def test_with_the_names_of_the_parents(self):
        self.assertEqual(self.names('молнии 40 см'), ['Длина 40 см'])
        self.assertEqual(self.names('молния'), ['Молнии'])  # and not all that is in it
        self.assertEqual(self.names('швейная машина janome'), [])  # accessories are no machine

    def test_as_the_product_search_understands_the_words(self):
        SearchSynonym.objects.create(words='джаноме', meanings='janome')
        self.index()
        for text in ('аверлок', 'jdthkjr'):  # corrected, and typed in the other layout
            self.assertEqual(self.names(text), ['Оверлоки и коверлоки'])
        self.assertEqual(self.names('лапки джаноме'), ['Лапки для Janome'])

    def test_descriptions_come_after_names(self):
        self.assertEqual(self.names('skyline'), ['Лапки для Janome'])
        Category.objects.filter(pk=self.zippers.pk).update(brief='Лапка для молний продаётся отдельно')
        cache.clear()
        self.assertEqual(self.names('лапка'), ['Лапки для Janome', 'Молнии'])
        self.assertEqual(self.names('overlock'), [])  # a tag of the text is no word of it

    def test_only_those_that_the_catalog_leads_to(self):
        for name, fields, listed in (('Спрятанные шторы', {'hidden': True}, False), ('Выключенные шторы', {'active': False}, False), ('Шторы', {}, True)):
            category = self.add(name, self.machines.parent, **fields)
            add_product(category.pk + 100000, title='Штора', enabled=True, sites=[self.site], categories=[category])
            inner = self.add(f'Рулонные: {name}', category)
            add_product(inner.pk + 200000, title='Рулон', enabled=True, sites=[self.site], categories=[inner])
        empty = self.add('Пустые шторы', self.machines.parent)
        add_product(empty.pk + 100000, title='Старая штора', enabled=False, sites=[self.site], categories=[empty])
        cache.clear()
        self.assertEqual(self.names('шторы'), ['Шторы', 'Рулонные: Шторы'])

    def test_other_sites_have_their_own(self):
        other = Site.objects.create(domain='other.example.com', name='Другой')
        SiteProfile.objects.create(site=other, frontend_key='other-key')
        category = Category.objects.create(name='Лапки', slug='feet', parent=add_catalog(other))
        add_product(30, title='Лапка', enabled=True, sites=[other], categories=[category])
        self.assertEqual(self.names('лапки'), ['Лапки для Janome'])
        self.client = StorefrontClient(headers={'X-Frontend-Key': 'other-key'})
        self.assertEqual(self.names('лапки'), ['Лапки'])

    def test_unfinished_word(self):
        """ Of a name too, though no product has it """
        self.assertEqual([category['name'] for category in self.suggested('аксесс')['pages']['categories']], ['Аксессуары для швейных машин'])
        self.assertNotIn('pages', self.get('аксесс'))

    def test_only_the_first_page_has_them(self):
        self.assertIn('pages', self.get('машина', page=1, page_size=1))
        self.assertIn('pages', self.get('машина', instock=1))
        self.assertNotIn('pages', self.get('машина', page=2, page_size=1))
        self.assertNotIn('pages', self.client.get('/api/v0/products/', {'categories': self.machines.pk}).json())
        self.assertEqual(self.pages('шпульки'), {})


class StoreTests(PagesBase):
    def setUp(self):
        super().setUp()
        cities = {name: add_city(name) for name in ('Казань', 'Нижний Новгород', 'Омск', 'Санкт-Петербург', 'Орёл', 'Суздаль', 'Ростов-на-Дону')}
        other = Site.objects.create(domain='other.example.com', name='Другой')
        Store.objects.bulk_create(Store(**{'pk': pk, 'site': self.site, 'city': cities[city], 'address': address, 'name': 'Швейный Мир', **fields})
                                  for pk, city, address, fields in (
            (1, 'Казань', 'ул. Рихарда Зорге, д.37', {'hours': '10-19'}),
            (2, 'Казань', 'ул. Чистопольская, д.20/12', {'address2': 'м. "Козья слобода"'}),
            (3, 'Нижний Новгород', 'проспект Ленина, д. 49В', {'name': 'Надэль'}),
            (4, 'Омск', 'улица Красный Путь д.139', {}),
            (5, 'Санкт-Петербург', 'ул. Омская, д.5', {}),
            (6, 'Орёл', 'ул. Мира, д.26А', {}),
            (7, 'Казань', 'ул. Ленина, д.1', {'enabled': False}),
            (8, 'Суздаль', 'ул. Ленина, д.1', {'site': other}),
        ))
        cache.clear()

    def stores(self, text):
        return [store['id'] for store in self.pages(text).get('stores', {}).get('results', ())]

    def test_answer(self):
        data = self.get('рихарда зорге')
        self.assertEqual((data['count'], data['pages']), (0, {'categories': [], 'entries': [], 'stores': {
            'count': 1, 'city': {'id': Store.objects.get(pk=1).city_id, 'name': 'Казань'},
            'results': [{'id': 1, 'name': 'Швейный Мир', 'city': 'Казань', 'address': 'ул. Рихарда Зорге, д.37', 'address2': '', 'hours': '10-19'}],
        }}))

    def test_city_and_address(self):
        for text, ids in (
            ('Казань', [1, 2]), ('магазин казань', [1, 2]), ('магазины в Казани', [1, 2]), ('казань магазин', [1, 2]),
            ('нижний новгород', [3]), ('новгород', [3]), ('магазин в нижнем новгороде', [3]),
            ('санкт-петербург', [5]), ('в санкт петербурге', [5]),
            ('орел', [6]), ('Орёл', [6]), ('орле', []),
            ('чистопольская', [2]), ('на чистопольской 20', [2]), ('ул. Чистопольская, д. 20/12', [2]),
            ('козья слобода', [2]), ('казань зорге', [1]), ('казань, ул. Рихарда Зорге, 37', [1]),
            ('мира 26', [6]), ('мира 26а', [6]), ('улица мира 2', []),  # 26 is another house
            ('омск', [4]),  # though another city has Омская улица
            ('омская улица', [4]),
            ('казань ленина', []), ('суздаль', []),  # switched off, and another site's
            ('надэль', []), ('швейный мир', []), ('мир', [6]), ('37', []), ('улица', []),  # no address
            ('швейный мир казань', [1, 2]), ('надэль новгород', [3]),
        ):
            with self.subTest(text):
                self.assertEqual(self.stores(text), ids)

    def test_products_are_searched_for_first(self):
        """ A word of an address that products have is theirs, unless the text can only be an address """
        add_product(10, title='Нитки красные, цвет мира', enabled=True, sites=[self.site])
        self.index()
        self.assertEqual((self.ids('мира'), self.pages('мира')), ([10], {}))
        self.assertEqual((self.ids('улица мира'), self.stores('улица мира')), ([], [6]))
        self.assertEqual(self.stores('красный путь'), [4])
        self.assertEqual((self.ids('нитки мира'), self.stores('нитки мира')), ([10], []))

    def test_city_finds_no_products_that_look_like_it(self):
        add_product(10, title='Ткань Казанька', enabled=True, sites=[self.site])
        self.index()
        for text in ('казань', 'магазин казань'):
            data = self.get(text)
            self.assertEqual(data['count'], 0)
            self.assertNotIn('correction', data)
        add_product(11, title='Набор Казань', enabled=True, sites=[self.site])  # just what is asked for
        self.index()
        self.assertEqual((self.ids('казань'), self.stores('казань')), ([11], [1, 2]))

    def test_all_stores(self):
        for text in ('магазин', 'Магазины', 'адреса магазинов', 'наши магазины'):
            with self.subTest(text):
                self.assertEqual(self.pages(text), {'categories': [], 'entries': [], 'stores': {'count': 0, 'results': []}})

    def test_city_without_stores(self):
        for text, city in (('магазин в суздале', 'Суздаль'), ('магазины ростов-на-дону', 'Ростов-на-Дону'), ('магазин ростов на дону', 'Ростов-на-Дону')):
            with self.subTest(text):
                data = self.get(text)
                self.assertEqual((data['count'], data['pages']['stores']), (0, {'count': 0, 'results': [], 'city': {'name': city}}))
        self.assertEqual(self.pages('магазин урюпинск')['stores'], {'count': 0, 'results': []})  # unknown

    def test_store_asked_for_with_something_else(self):
        self.assertEqual(self.stores('магазин тканей казань'), [1, 2])
        self.assertEqual(self.stores('магазин казань ленина'), [1, 2])
        add_product(10, title='Каретка', descr='Есть в каждом магазине', enabled=True, sites=[self.site])
        self.index()
        for text in ('магазин ниток', 'Магазин: нитки'):
            data = self.get(text)
            self.assertEqual(data['pages']['stores'], {'count': 0, 'results': []})
            self.assertEqual([product['id'] for product in data['results']], [6])
            self.assertNotIn('partial', data)
        self.assertEqual(self.get('магазин урюпинск')['count'], 0)

    def test_synonyms(self):
        SearchSynonym.objects.create(words='спб, питер', meanings='санкт-петербург')
        for text in ('спб', 'магазины спб', 'магазин в питере'):
            self.assertEqual(self.stores(text), [5])

    def test_site_without_stores(self):
        Store.objects.filter(site=self.site).delete()
        cache.clear()
        for text in ('магазин', 'казань'):
            self.assertEqual(self.pages(text), {})

    def test_suggestions(self):
        for text, ids in (('каз', [1, 2]), ('казан', [1, 2]), ('магазин каз', [1, 2]), ('казань чист', [2]), ('ка', []), ('чистопольская 2', [2]),
                          ('магаз', []), ('маш', [])):
            with self.subTest(text):
                self.assertEqual([store['id'] for store in self.suggested(text).get('pages', {}).get('stores', {}).get('results', ())], ids)
        self.assertEqual(self.suggested('магаз')['pages']['stores'], {'count': 0, 'results': []})
        self.assertEqual(self.stores('каз'), [])  # the list takes words as they are

    def test_suggestions_tell_what_to_highlight(self):
        self.assertEqual(self.suggested('магазин в казани')['matched'], ['казань'])
        self.assertNotIn('matched', self.suggested('казань'))
        self.assertEqual(self.suggested('орле ')['queries'], [])

    def test_only_so_many(self):
        Store.objects.bulk_create(Store(pk=pk, site=self.site, city_id=Store.objects.get(pk=1).city_id, address=f'ул. Новая, д.{pk}', name='Швейный Мир')
                                  for pk in range(10, 23))
        cache.clear()
        for stores, number in ((self.pages('казань')['stores'], 12), (self.suggested('казань')['pages']['stores'], 3)):
            self.assertEqual((stores['count'], len(stores['results'])), (15, number))


class EntryTests(PagesBase):
    def setUp(self):
        super().setUp()
        author = ShopUser.objects.create(phone='+79160000001')
        for pk, title, fields in (
            (1, 'Как выбрать оверлок', {}),
            (2, 'Обзор оверлока PFAFF Hobbylock 2.0', {}),
            (3, 'О строчке «ёлочкой»', {'content': 'Оверлок'}),
            (4, 'Черновик про оверлок', {'status': Entry.DRAFT}),
            (5, 'Спрятанный оверлок', {'status': Entry.HIDDEN}),
        ):
            entry = Entry.objects.create(**{'pk': pk, 'title': title, 'slug': f'entry-{pk}', 'status': Entry.PUBLISHED, 'content': 'Текст', 'author': author,
                                            'publication_date': timezone.make_aware(datetime.datetime(2026, 12, pk, 12)), **fields})
            entry.sites.add(self.site)
        cache.clear()

    def entries(self, text):
        return [entry['id'] for entry in self.pages(text).get('entries', ())]

    def test_titles(self):
        self.assertEqual(self.pages('как выбрать оверлок')['entries'], [{'id': 1, 'title': 'Как выбрать оверлок', 'url': '/blog/2026/12/01/entry-1/'}])
        for text, ids in (('оверлок', [2, 1]), ('оверлог', [2, 1]), ('елочка', [3]), ('hobbylock', [2]), ('оверлок janome', []), ('текст', [])):
            with self.subTest(text):
                self.assertEqual(self.entries(text), ids)

    def test_suggestions(self):
        suggested = self.suggested('обзор оверлоков')
        self.assertEqual([entry['id'] for entry in suggested['pages']['entries']], [2])
        self.assertEqual(suggested['matched'], ['оверлока'])

    def test_of_another_site(self):
        Entry.objects.get(pk=2).sites.set([Site.objects.create(domain='other.example.com', name='Другой')])
        cache.clear()
        self.assertEqual(self.entries('оверлок'), [1])
