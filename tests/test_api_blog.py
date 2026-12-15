"""
Blog entries: the list with their previews, and an entry by its short link (the base36 pk) or by its full link. See
settings.py on how to run.
"""
from datetime import datetime, timezone

from django.contrib.sites.models import Site
from django.test import TestCase

from blog.models import Category, Entry, base36
from shop.models import ShopUser

from .clients import StorefrontClient, add_storefront_key, count_queries


class EntryLookupTests(TestCase):
    def setUp(self):
        add_storefront_key()
        self.client = StorefrontClient()
        author = ShopUser.objects.create(phone='+79160000001')
        site = Site.objects.get_current()
        for pk in (12, 38):  # 38 is "12" in base36
            entry = Entry.objects.create(pk=pk, title=f'Запись {pk}', slug=f'entry-{pk}', status=Entry.PUBLISHED, content='<p>Текст</p>',
                                         author=author, publication_date=datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
            entry.sites.add(site)

    def get(self, key):
        return self.client.get(f'/api/v0/blog/entries/{key}/')

    def test_short_link(self):
        self.assertEqual(self.get(base36(12)).json()['id'], 12)
        self.assertEqual(self.get('12').json()['id'], 38)

    def test_digits_are_never_a_pk(self):
        Entry.objects.filter(pk=38).delete()
        self.assertEqual(self.get('12').status_code, 404)

    def test_full_link(self):
        self.assertEqual(self.get('2026/11/01/entry-12').json()['id'], 12)

    def test_any_other_key_finds_none(self):
        for key in ('2026/11/02/entry-12', '2026/11/01', 'a/b/c/d/e', '2026/13/01/entry-12', '9999/12/31/entry-12', 'записи'):
            with self.subTest(key):
                self.assertEqual(self.get(key).status_code, 404)


class EntryListTests(TestCase):
    """ The list previews each entry: up to its more marker, else its first words, then a link that the storefronts make
    of the <!--more--> comment """
    def setUp(self):
        add_storefront_key()
        self.client = StorefrontClient()
        self.author = ShopUser.objects.create(phone='+79160000001')
        self.site = Site.objects.get_current()
        self.category = Category.objects.create(title='Новости', slug='news')

    def add(self, pk, content):
        entry = Entry.objects.create(pk=pk, title=f'Запись {pk}', slug=f'entry-{pk}', status=Entry.PUBLISHED, content=content,
                                     author=self.author, publication_date=datetime(2026, 11, pk, 12, tzinfo=timezone.utc))
        entry.sites.add(self.site)
        return entry

    def list(self, **params):
        response = self.client.get('/api/v0/blog/entries/', params)
        self.assertEqual(response.status_code, 200, response.content)
        return {entry['id']: entry['content'] for entry in response.json()['results']}

    def test_previews(self):
        self.add(1, '<p>Раз <b>два</b></p>\n<!-- more -->\n<p>три четыре</p>')
        self.add(2, '<p><img src="/media/blog/1.jpg"></p>\n<!--more-->\n<p>Текст</p>')
        self.add(3, '<p>' + ' '.join(['слово'] * 60) + '</p>')
        self.add(4, '<p>Коротко</p>')
        self.add(5, '')

        def preview(content):
            return (content['preview'], content['total_words'], content['remaining_words'], content['remaining_percent'])

        contents = self.list()
        self.assertEqual(preview(contents[1]), ('<p>Раз <b>два...<!--more--></b></p>\n', 4, 2, 50))
        self.assertEqual(preview(contents[2]), ('<p><img src="/media/blog/1.jpg"/></p>\n...<!--more-->', 1, 1, 100))
        self.assertEqual(preview(contents[3]), ('<p>' + ' '.join(['слово'] * 55) + '...<!--more--></p>', 60, 5, 8))
        self.assertEqual(preview(contents[4]), ('<p>Коротко</p>', 1, 0, 0))
        self.assertEqual(preview(contents[5]), ('', 0, 0, 0))

    def test_by_category(self):
        self.add(1, '<p>Текст</p>').categories.add(self.category)
        self.add(2, '<p>Текст</p>')
        self.assertEqual(sorted(self.list()), [1, 2])
        self.assertEqual(sorted(self.list(categories=self.category.pk)), [1])
        self.assertEqual(sorted(self.list(categories='abc')), [])
        self.assertEqual(sorted(self.list(categories=['abc', self.category.pk])), [1])

    def test_an_entry_of_several_tags_or_categories_once(self):
        other = Category.objects.create(title='Обзоры', slug='reviews')
        entry = self.add(1, '<p>Текст</p>')
        entry.categories.add(self.category, other)
        entry.tags = ['шитьё', 'вышивка']
        entry.save()
        self.add(2, '<p>Текст</p>')
        for params in ({'categories': [self.category.pk, other.pk]}, {'tags': ['шитьё', 'вышивка']}, {'tags': 'шитьё', 'categories': other.pk}):
            with self.subTest(params):
                response = self.client.get('/api/v0/blog/entries/', params).json()
                self.assertEqual(([entry['id'] for entry in response['results']], response['count']), ([1], 1))

    def test_list_in_queries_that_dont_grow_with_it(self):
        def entries():
            return self.client.get('/api/v0/blog/entries/')

        def add(pk):
            entry = self.add(pk, '<p>Текст</p>')
            entry.categories.add(self.category)
            entry.tags = ['шитьё']
            entry.save()
            if pk > 1:
                entry.related.add(pk - 1)

        add(1)
        few = count_queries(entries)
        for pk in (2, 3, 4):
            add(pk)
        self.assertEqual(count_queries(entries), few)
