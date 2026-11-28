"""
Blog entries by their short link (the base36 pk) and by their full link. See settings.py on how to run.
"""
from datetime import datetime, timezone

from django.contrib.sites.models import Site
from django.test import TestCase

from blog.models import Entry, base36
from shop.models import ShopUser

from .clients import StorefrontClient, add_storefront_key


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
