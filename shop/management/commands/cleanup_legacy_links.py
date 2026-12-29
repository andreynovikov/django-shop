"""
Links of the stored HTML to the old site's addresses, rewritten to the addresses they lead to: shop/legacy_links.py
has the rules and why.

Lists what would change: a line per field with the rules that apply, each value with -v 2, and the files that the
rewritten links name under media/ but the disk doesn't have, broken before as well. --apply saves the values in one
transaction. Products are saved by QuerySet.update(), which skips Product.save() and the marketplace and POS updates
of its signals, and then their pages are revalidated. The other objects are saved by save(update_fields=...), so that
their receivers revalidate the storefronts; the old forum has none. A value that someone changed since it was read is
skipped: run the command again for it.
"""
from collections import Counter
from functools import reduce
from operator import or_
from urllib.parse import unquote

from django.apps import apps
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.models import Q

from shop.legacy_links import article_urls, media_paths, rewrite
from shop.revalidation import revalidate_product_pages, revalidate_products

# The fields of HTML or text that the storefronts show
FIELDS = {
    'shop.Product': ['descr', 'spec', 'manuals', 'stitches', 'complect', 'dealertxt', 'shortdescr', 'state'],
    'shop.SalesAction': ['brief', 'description'],
    'shop.Category': ['brief', 'article', 'seoarticle'],
    'shop.Advert': ['content'],
    'shop.Store': ['description'],
    'shop.News': ['content'],
    'flatpages.FlatPage': ['content'],
    'blog.Entry': ['content'],
    'forum.Opinion': ['text'],
}
# The product fields that product lists show too, not only the product's page
LISTED_PRODUCT_FIELDS = {'shortdescr'}
# Every old link has one of these, a cheap filter for the rows to read
MARKERS = ('.html', '/images/', '/pictures/', '/i/b/', '/blog/wp-content/', '/articles/', '/extend_warranty/')


class Command(BaseCommand):
    help = "Rewrite the stored HTML's links to the old site's addresses; lists only, --apply saves."

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='save the rewritten values (default: list only)')

    def handle(self, *args, **options):
        articles = article_urls()
        changes = []
        missing = set()
        exists = {}  # path under media/ -> whether the file is there
        tables = set(connection.introspection.table_names())
        for label, names in FIELDS.items():
            model = apps.get_model(label)
            if model._meta.db_table not in tables:  # the old forum's tables are only where its data was imported
                continue
            for name in names:
                counts, values = Counter(), 0
                rows = model._default_manager.filter(reduce(or_, (Q(**{f'{name}__contains': m}) for m in MARKERS)))
                for pk, old in rows.values_list('pk', name).iterator():
                    new, found = rewrite(old, articles)
                    if new == old:
                        continue
                    values += 1
                    counts.update(found)
                    changes.append((label, model, pk, name, old, new))
                    for path in media_paths(new) - media_paths(old):
                        if path not in exists:
                            exists[path] = default_storage.exists(unquote(path))
                        if not exists[path]:
                            missing.add(path)
                    if options['verbosity'] > 1:
                        self.stdout.write(f'  {label} {pk} {name}: {describe(found)}')
                if values:
                    self.stdout.write(f'{label}.{name}: {values} values, {describe(counts)}')

        if missing:
            self.stdout.write(f'{len(missing)} rewritten links name files that media/ lacks (the old links were broken '
                              'too)' + (':' if options['verbosity'] > 1 else '; -v 2 lists them.'))
            if options['verbosity'] > 1:
                for path in sorted(missing):
                    self.stdout.write(f'  /media/{path}')
        if not options['apply']:
            self.stdout.write(f'Dry run: {len(changes)} values would change. Run with --apply to save them.')
            return

        saved, skipped, page_products, listed_products = 0, 0, set(), set()
        with transaction.atomic():
            for label, model, pk, name, old, new in changes:
                if label in ('shop.Product', 'forum.Opinion'):
                    # only if nobody changed it since it was read
                    if not model._default_manager.filter(pk=pk, **{name: old}).update(**{name: new}):
                        skipped += 1
                        continue
                    if label == 'shop.Product':
                        (listed_products if name in LISTED_PRODUCT_FIELDS else page_products).add(pk)
                else:
                    obj = model._default_manager.get(pk=pk)
                    if getattr(obj, name) != old:
                        skipped += 1
                        continue
                    setattr(obj, name, new)
                    obj.save(update_fields=[name])
                saved += 1
            revalidate_products(listed_products)
            revalidate_product_pages(page_products - listed_products)
        self.stdout.write(self.style.SUCCESS(f'Saved {saved} values.'))
        if skipped:
            self.stdout.write(self.style.WARNING(f'{skipped} values changed since they were read and were skipped: '
                                                 'run the command again for them.'))


def describe(counts):
    return ', '.join(f'{name} ×{count}' for name, count in counts.most_common())
