"""
What customers search for (shop/search_queries.py): which searches are counted and how they get to the staff's list, and
the suggestions of the search box (products/suggestions/). See settings.py on how to run.
"""
import datetime
from unittest import mock
from urllib.parse import urlencode

import redis

from django.contrib.admin.sites import site as admin_site
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings
from django.urls import path, reverse
from django.utils import timezone

from sewingworld.models import SiteProfile
from shop.admin.search import CatalogSiteFilter
from shop.models import Category, SearchQueryStat, SearchSynonym
from shop.search_queries import COUNTS_KEY, count_query, save_queries, suggest_queries
from shop.tasks.workflow import update_search_index

from .clients import StorefrontClient, add_storefront_key
from .fixtures import add_catalog, add_product
from .test_product_admin import AdminPageTests
from .test_search import Base

# The admin is served by a process of its own (ADMIN=True), its views and templates need its URLs
urlpatterns = [path('admin/', admin_site.urls)]


class Hashes:
    """ As much of Redis as the counts take; a pipeline is the client itself, which keeps the answers for execute() """
    def __init__(self):
        self.hashes = {}
        self.answers = []

    def answer(self, value):
        self.answers.append(value)
        return value

    def pipeline(self):
        self.answers = []
        return self

    def execute(self):
        return self.answers

    def hincrby(self, key, field, number):
        counts = self.hashes.setdefault(key, {})
        counts[field.encode()] = b'%d' % (int(counts.get(field.encode(), 0)) + number)
        return self.answer(int(counts[field.encode()]))

    def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field.encode()] = value.encode()
        return self.answer(1)

    def expire(self, key, seconds):
        return self.answer(True)

    def hlen(self, key):
        return self.answer(len(self.hashes.get(key, {})))

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def hdel(self, key, field):
        self.hashes[key].pop(field.encode(), None)

    def delete(self, *keys):
        for key in keys:
            self.hashes.pop(key, None)


class Counted(Base):
    def setUp(self):
        super().setUp()
        self.client = self.on_page(f'https://{self.site.domain}/search/?text=')
        self.redis = Hashes()
        self.enterContext(mock.patch('shop.search_queries.notifications.client', return_value=self.redis))

    @staticmethod
    def on_page(url):
        """ A client whose requests are made by the page """
        return StorefrontClient(headers={'Referer': url})

    def counted(self, day=None):
        """ The queries of the day, today unless given, with how many times each was searched for """
        counts = self.redis.hashes.get(COUNTS_KEY.format(day or timezone.localdate()), {})
        return {field.decode().partition(':')[2]: int(count) for field, count in counts.items()}

    def on(self, days_ago):
        """ Another day, as the code tells it """
        return mock.patch('shop.search_queries.timezone.localdate', return_value=self.today - datetime.timedelta(days=days_ago))

    today = datetime.date(2026, 12, 23)


class CountTests(Counted):
    def test_searches(self):
        self.get('Швейная  Машина', enabled=1)
        self.get('швейная машина?')
        self.get('джинсы')
        self.assertEqual(self.counted(), {'швейная машина': 2, 'джинсы': 1})

    def test_the_same_search_goes_on(self):
        for params in ({'page': 1, 'page_size': 1, 'ordering': ''}, {'page': 2, 'page_size': 1}, {'instock': 1}, {'cost': '1-100000'},
                       {'manufacturer': self.singer.pk}, {'ordering': 'title'}, {'ta': 1}):
            self.get('машина', **params)
        self.assertEqual(self.counted(), {'машина': 1})
        self.client.get('/api/v0/products/', {'enabled': 1})  # no search at all
        self.client.get('/api/v0/products/suggestions/', {'text': 'нитки'})
        self.assertEqual(self.counted(), {'машина': 1})

    def test_only_customers_count(self):
        for url in ('http://127.0.0.1:4004/search/?text=', f'https://stage.{self.site.domain}/search/', f'https://example.org/?{self.site.domain}', 'https://[', ''):
            with self.subTest(url):
                self.client = self.on_page(url)
                self.assertEqual(self.ids('оверлок'), [4])
        self.client = StorefrontClient()  # tells no page at all
        self.get('оверлок')
        self.assertEqual(self.counted(), {})

    def test_mistyped_query_counts_as_the_right_one(self):
        self.assertEqual(self.get('оверлог')['correction'], 'оверлок')
        self.get('оверлок')
        self.assertEqual(self.counted(), {'оверлок': 2})

    def test_personal_data_is_not_kept(self):
        for text in ('someone@example.com', '+7 (916) 123-45-67', 'машина 89161234567', '916.123.45.67', 'а' * 101, '?!'):
            self.get(text)
        self.assertEqual(self.counted(), {})
        self.get('98402228')
        self.assertEqual(self.counted(), {'98402228': 1})

    def test_only_so_many_a_day(self):
        with mock.patch('shop.search_queries.MAX_QUERIES', 2):
            for text in ('машина', 'оверлок', 'нитки', 'машина'):
                self.get(text)
        self.assertEqual(self.counted(), {'машина': 2, 'оверлок': 1})
        self.assertEqual({len(hash) for hash in self.redis.hashes.values()}, {2})

    def test_search_works_without_redis(self):
        self.redis.pipeline = mock.Mock(side_effect=redis.ConnectionError)
        with self.assertLogs('shop.search_queries', 'WARNING'):
            self.assertEqual(self.ids('оверлок'), [4])
        with mock.patch('shop.search_queries.notifications.client', return_value=None):
            self.assertEqual(self.ids('оверлок'), [4])


class SaveTests(Counted):
    def search(self, days_ago, *texts):
        with self.on(days_ago):
            for text in texts:
                self.get(text)

    def saved(self):
        return list(SearchQueryStat.objects.values_list('query', 'count', 'days', 'last_day', 'products', 'partial'))

    def test_finished_days(self):
        self.search(2, 'оверлок', 'оверлок', 'бернина')
        self.search(1, 'оверлок', 'атласный оверлок')
        self.search(0, 'оверлок')
        with self.on(0):
            save_queries()
            save_queries()
        before, yesterday = self.today - datetime.timedelta(days=2), self.today - datetime.timedelta(days=1)
        self.assertEqual(self.saved(), [
            ('оверлок', 3, 2, yesterday, 1, False),
            ('атласный оверлок', 1, 1, yesterday, 1, True),
            ('бернина', 1, 1, before, 0, False),
        ])
        self.assertEqual({key[-10:] for key in self.redis.hashes}, {f'{self.today}'})  # which isn't over
        with self.on(-1):
            save_queries()
        self.assertEqual(self.saved()[0][:4], ('оверлок', 4, 3, self.today))

    def test_pages_found(self):
        """ With products and without: 'оверлоки' is a category too, 'каталоги' is only that """
        category = Category.objects.create(name='Каталоги', slug='catalogs', parent=self.machines.parent)
        add_product(10, title='Журнал', enabled=True, sites=[self.site], categories=[category])
        cache.clear()
        self.search(1, 'оверлоки', 'каталоги', 'бернина', 'шпульки')
        with self.on(0):
            save_queries()
        self.assertEqual(set(SearchQueryStat.objects.values_list('query', 'products', 'pages')),
                         {('оверлоки', 1, True), ('каталоги', 0, True), ('бернина', 0, False), ('шпульки', 1, False)})

    def test_day_is_added_once(self):
        self.search(1, 'оверлок')
        with self.on(0), mock.patch.object(self.redis, 'delete'):  # as when the task dies before it
            save_queries()
            save_queries()
        self.assertEqual([row[:3] for row in self.saved()], [('оверлок', 1, 1)])

    def test_site_that_is_gone(self):
        with self.on(1):
            count_query(mock.Mock(pk=987), 'оверлок', mock.Mock(correction=None, partial=False), 1)
            count_query(self.site, 'оверлок', mock.Mock(correction=None, partial=False), 1)
        with self.on(0):
            save_queries()
        self.assertEqual(SearchQueryStat.objects.get().site, self.site)

    def test_forgotten(self):
        for query, days in (('давно', 366), ('недавно', 300)):
            SearchQueryStat.objects.create(site=self.site, query=query, count=5, days=5, last_day=self.today - datetime.timedelta(days=days))
        with self.on(0):
            save_queries()
        self.assertEqual([row[0] for row in self.saved()], ['недавно'])

    def test_nightly_task(self):
        with self.on(1):
            self.get('оверлок')
        with self.on(0):
            update_search_index()
        self.assertEqual([row[:3] for row in self.saved()], [('оверлок', 1, 1)])

    def test_without_redis(self):
        with mock.patch.object(self.redis, 'hgetall', side_effect=redis.ConnectionError), self.assertLogs('shop.search_queries', 'WARNING'):
            save_queries()
        with mock.patch('shop.search_queries.notifications.client', return_value=None):
            save_queries()


def add_query(site, query, count=10, **fields):
    SearchQueryStat.objects.create(site=site, query=query, count=count, **{'days': 5, 'last_day': timezone.localdate(), 'products': 3, **fields})


class PopularQueriesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = Site.objects.get_current()

    def suggest(self, text, number=5):
        return suggest_queries(self.site, text, number)

    def test_words_typed_so_far(self):
        for count, query in enumerate(('машинка швейная', 'нитки швейные', 'швейная машина janome', 'швейное масло', 'оверлок'), 10):
            add_query(self.site, query, count)
        self.assertEqual(self.suggest('Швей'), ['швейное масло', 'швейная машина janome', 'нитки швейные', 'машинка швейная'])
        self.assertEqual(self.suggest('швей', 2), ['швейное масло', 'швейная машина janome'])
        self.assertEqual(self.suggest('швейная маш'), ['швейная машина janome', 'машинка швейная'])
        self.assertEqual(self.suggest('janome швейная'), ['швейная машина janome'])
        self.assertEqual(self.suggest('оверлок'), [])  # typed already
        for text in ('', '?', 'коверлок'):
            self.assertEqual(self.suggest(text), [])

    def test_only_what_many_search_for_and_find(self):
        today = timezone.localdate()
        add_query(self.site, 'лапка верхняя', days=2)
        add_query(self.site, 'лапка атласная', partial=True)
        add_query(self.site, 'лапка бернина', products=0)
        add_query(self.site, 'лапка старая', last_day=today - datetime.timedelta(days=91))
        add_query(Site.objects.create(domain='other.example.com', name='Другой'), 'лапка чужая')
        add_query(self.site, 'лапка тефлоновая', days=3, last_day=today - datetime.timedelta(days=89))
        self.assertEqual(self.suggest('лапка'), ['лапка тефлоновая'])

    def test_one_of_the_same_words(self):
        for count, query in enumerate(('машина швейная', 'швейные машины', 'швейная машина'), 10):
            add_query(self.site, query, count)
        self.assertEqual(self.suggest('швей'), ['швейная машина'])

    def test_read_once_an_hour(self):
        add_query(self.site, 'оверлок')
        self.assertEqual(self.suggest('ове'), ['оверлок'])
        with self.assertNumQueries(0):
            self.assertEqual(self.suggest('овер'), ['оверлок'])


class SuggestionsTests(Base):
    def suggestions(self, text, **params):
        response = self.client.get('/api/v0/products/suggestions/', {'text': text, 'enabled': 1, **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def found(self, text, **params):
        return [product['id'] for product in self.suggestions(text, **params)['products']]

    def test_answer(self):
        add_query(self.site, 'оверлок family')
        answer = self.suggestions('оверл')
        self.assertEqual(answer['queries'], ['оверлок family'])
        self.assertEqual([product['title'] for product in answer['products']], ['Family ML645D'])
        self.assertLessEqual(set(answer['products'][0]), {'id', 'code', 'title', 'image', 'cost'})
        self.assertLessEqual({'id', 'code', 'title', 'cost'}, set(answer['products'][0]))
        self.assertEqual(set(answer), {'queries', 'products', 'pages'})
        self.assertEqual(set(self.suggestions('шпульк')), {'queries', 'products'})  # the rest only when there is any

    def test_unfinished_word(self):
        self.assertEqual(self.found('швейная маши')[0], 1)
        self.assertEqual(self.found('вышив')[0], 2)
        self.assertEqual(self.found('иглы для дж'), [5])
        self.assertEqual(self.found('шпульки jan'), [7])
        self.assertNotIn(5, self.ids('дж'))  # the list takes words as they are

    def test_unfinished_number(self):
        add_product(10, title='Pfaff Expression 710', enabled=True, sites=[self.site])
        add_product(11, title='Pfaff Expression 720', enabled=True, sites=[self.site])
        add_product(12, title='Pfaff Ambition 610', descr='Длина стола 71 см, высота 725 мм', enabled=True, sites=[self.site])
        add_product(13, title='Нитки, цвет 71', enabled=True, sites=[self.site])
        self.index()
        self.assertEqual(set(self.found('pfaff 7')), {10, 11})
        self.assertEqual(self.found('pfaff 71'), [10, 12])  # named so before what is only described
        self.assertEqual(self.found('pfaff 72'), [11])
        self.assertNotIn('partial', self.suggestions('pfaff 72'))
        self.assertEqual(self.found('71 pfaff'), [12])  # the customer went on to the next word
        self.assertEqual(set(self.found('71')), {12, 13})  # too many products have a number that begins so
        self.assertEqual(self.ids('pfaff 71'), [12])  # the list takes numbers as they are

    def test_unfinished_synonym(self):
        SearchSynonym.objects.create(words='джаноме', meanings='janome')
        self.index()
        self.assertEqual(set(self.found('джано')), {2, 7})
        self.assertEqual(set(self.found('l;fyj')), {2, 7})
        self.assertEqual(self.suggestions('l;fyj')['correction'], 'джано')

    def test_matched_words(self):
        SearchSynonym.objects.create(words='джаноме', meanings='janome')
        SearchSynonym.objects.create(words='строчилка', meanings='швейная машина')
        add_product(10, title='Стенд, швейная МАШИНА', enabled=True, sites=[self.site])
        add_product(11, title='Стол, машина большая', type_prefix='Швейная машина', enabled=True, sites=[self.site])
        add_product(12, title='Замок для сумки', enabled=True, sites=[self.site])
        self.index()
        for text, matched in (
            ('игла', {'иглы'}),
            ('игла джинсы', {'иглы'}),  # the storefront has the words typed
            ('шпулька джаноме', {'шпульки', 'janome'}),
            ('шпульку janomr', {'шпульки'}),  # those of the corrected text too
            ('замки', {'замок'}),
            ('стенд строчилка', {'швейная', 'машина'}),
        ):
            with self.subTest(text):
                self.assertEqual(set(self.suggestions(text)['matched']), matched)
        for text in ('шпульки', 'шпул', 'family', 'стол строчилка', 'щщщщщ'):  # 'машина' alone is no 'швейная машина'
            with self.subTest(text):
                self.assertNotIn('matched', self.suggestions(text))

    def test_unfinished_word_that_looks_like_a_stop_word(self):
        add_product(10, title='Ножницы портновские', enabled=True, sites=[self.site])
        add_product(11, title='Лапка для молнии', enabled=True, sites=[self.site])
        self.index()
        self.assertEqual(self.found('но'), [10])
        self.assertEqual(self.found('лапка для'), [11])  # not one more word to come
        self.assertEqual(self.found('портновские но'), [10])

    def test_corrected(self):
        add_query(self.site, 'оверлок family')
        answer = self.suggestions('оверлог')
        self.assertEqual((answer['correction'], answer['queries']), ('оверлок', ['оверлок family']))
        self.assertEqual([product['id'] for product in answer['products']], [4])

    def test_closest(self):
        answer = self.suggestions('атласный оверлок')
        self.assertTrue(answer['partial'])
        self.assertEqual([product['id'] for product in answer['products']], [4])

    def test_nothing(self):
        nothing = {'queries': [], 'products': []}
        self.assertEqual(self.suggestions('щщщщщ'), nothing)
        with mock.patch('sewingworld.filters.Search') as search:
            for text in ('', ' ', 'о'):
                self.assertEqual(self.suggestions(text), nothing)
            self.assertEqual(self.client.get('/api/v0/products/suggestions/').json(), nothing)
        search.assert_not_called()

    def test_products_that_the_storefront_lists(self):
        add_product(10, title='Оверлок снятый', enabled=False, sites=[self.site])
        add_product(11, title='Оверлок чужой', enabled=True, sites=[Site.objects.create(domain='other.example.com', name='Другой')])
        self.index()
        self.assertEqual(self.found('оверлок'), [4])

    def test_so_many(self):
        for pk in range(20, 30):
            add_product(pk, title=f'Лапка {pk}', enabled=True, sites=[self.site])
            add_query(self.site, f'лапка {pk}')
        self.index()
        answer = self.suggestions('лапка')
        self.assertEqual((len(answer['products']), len(answer['queries'])), (6, 5))


@override_settings(ROOT_URLCONF=__name__)
class QueryAdminTests(AdminPageTests):
    def setUp(self):
        super().setUp()
        self.site = Site.objects.get_current()
        add_storefront_key()
        add_query(self.site, 'бернина & co', products=0)
        add_query(self.site, 'казань', products=0, pages=True)
        add_query(self.site, 'атласный шнур', partial=True)
        add_query(self.site, 'оверлок')

    def page(self, **params):
        return admin_site._registry[SearchQueryStat].changelist_view(self.request(path=f'/?{urlencode(params)}'))

    def test_list(self):
        page = self.page().render()
        self.assertContains(page, f"{reverse('admin:shop_searchsynonym_add')}?{urlencode({'words': 'бернина & co'})}")
        self.assertContains(page, f"https://{self.site.domain}/search/?{urlencode({'text': 'оверлок'})}")
        self.assertContains(page, '3, только похожие')
        self.assertContains(page, 'только разделы</td>')

    def test_filter(self):
        for found, query in (('nothing', 'бернина & co'), ('pages', 'казань'), ('closest', 'атласный шнур'), ('exact', 'оверлок')):
            self.assertEqual([stat.query for stat in self.page(found=found).context_data['cl'].result_list], [query])

    def test_sites_with_a_catalog(self):
        other = Site.objects.create(domain='other.example.com', name='Другой')
        SiteProfile.objects.create(site=other, root_category=add_catalog())
        SiteProfile.objects.create(site=Site.objects.create(domain='orders.example.com', name='Только заказы'))
        add_query(other, 'иглы')
        # ozon.ru and wildberries.ru have no profile at all
        sites = next(spec for spec in self.page().context_data['cl'].filter_specs if isinstance(spec, CatalogSiteFilter))
        self.assertEqual(sorted(sites.lookup_choices), sorted((site.pk, str(site)) for site in (self.site, other)))
        self.assertEqual([stat.query for stat in self.page(site__id__exact=other.pk).context_data['cl'].result_list], ['иглы'])

    def test_empty_list_tells_when_searches_appear(self):
        SearchQueryStat.objects.all().delete()
        self.assertContains(self.page().render(), 'Сегодняшние запросы появятся здесь завтра')

    def test_synonym_starts_with_the_query(self):
        page = admin_site._registry[SearchSynonym].add_view(self.request(path=f"/?{urlencode({'words': 'бернина & co'})}"))
        self.assertContains(page.render(), 'бернина &amp; co')

    def test_is_only_read(self):
        with self.assertRaises(PermissionDenied):
            admin_site._registry[SearchQueryStat].add_view(self.request())
