from django.core.management.base import BaseCommand

from shop import search


class Command(BaseCommand):
    help = 'Update the index of the product search, as shop.tasks.update_search_index does each night'

    def handle(self, *args, **options):
        changed = search.update_index()
        search.update_words()
        self.stdout.write(f'Updated the index of {changed} products')
