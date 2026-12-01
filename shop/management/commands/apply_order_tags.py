"""
Gives the buyers of past orders the tags of the products they ordered, as accepting an order does
(Order.append_product_tags in shop/signals.py). That went undone for years while tagging was switched off. Orders still
new or canceled are skipped, and so are marketplace orders (integrations with uses_api), as acceptance skips them.
Products give the tags they have now, not those they had when ordered.

It lists the tags it would add, with the number of buyers for each, unless --apply is given. Tags the buyers have
stay, and a buyer who has a tag already isn't counted, so it can be run again.
"""
from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction

from shop.models import Order, OrderItem, ShopUser, Tag

BATCH = 5000


def missing_tags():
    """ Pairs (buyer id, tag id) of the orders' products that the buyers lack """
    orders = Order.objects.exclude(status__in=(Order.STATUS_NEW, Order.STATUS_CANCELED)).exclude(integration__uses_api=True)
    ordered = set(OrderItem.objects.filter(order__in=orders, product__tags__isnull=False)
                  .values_list('order__user_id', 'product__tags').distinct())
    through = ShopUser.tags.through
    return ordered - set(through.objects.values_list('shopuser_id', 'tag_id'))


class Command(BaseCommand):
    help = 'Gives the buyers of past orders the tags of the ordered products. Lists them only, unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='add the tags')

    def handle(self, *args, apply=False, **options):
        pairs = missing_tags()
        buyers = Counter(tag_id for _, tag_id in pairs)
        names = dict(Tag.objects.filter(pk__in=buyers).values_list('pk', 'name'))
        for tag_id, count in sorted(buyers.items(), key=lambda item: (-item[1], names[item[0]])):
            self.stdout.write(f'{names[tag_id]}: {count}')
        summary = f'{len(pairs)} tags for {len({user_id for user_id, _ in pairs})} buyers'

        if not apply:
            self.stdout.write(f'{summary}; run with --apply to add them')
            return
        through = ShopUser.tags.through
        with transaction.atomic():
            through.objects.bulk_create([through(shopuser_id=user_id, tag_id=tag_id) for user_id, tag_id in pairs],
                                        batch_size=BATCH, ignore_conflicts=True)
            Tag.recount(list(buyers))
        self.stdout.write(f'Added {summary}')
