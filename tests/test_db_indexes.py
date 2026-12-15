"""
The queries that indexes were added for use them, so that a change to a query or to its index that makes them miss
each other fails here rather than in production's statistics. Sequential scans are turned off, as the test tables are
too small for the planner to choose an index otherwise. See settings.py on how to run.
"""
from django.db import connection
from django.test import TestCase

from shop.models import ShopUser


class UserIndexTests(TestCase):
    def plan(self, queryset):
        with connection.cursor() as cursor:
            cursor.execute('SET LOCAL enable_seqscan = off')  # undone with the test's savepoint
        return queryset.explain()

    def test_staff(self):
        # the order pages' owner filter and field
        self.assertIn('shop_shopuser_staff', self.plan(ShopUser.objects.filter(is_staff=True)))

    def test_email_in_any_case(self):
        # the checks that an email is taken
        self.assertIn('shop_shopuser_email_upper', self.plan(ShopUser.objects.filter(email__iexact='Someone@Example.com').exclude(pk=1)))
