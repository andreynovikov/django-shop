"""
How the product search (shop/search.py) answers real queries: which find nothing, what the first products are and how
long it takes. The file has a query a line. Lists only, changes nothing.

With --baseline, a JSON file {"query": [product ids, best first]} of another search's answers, it also tells how many
of that search's first products are among ours, and --sheet writes both lists of each query to a CSV file for people to
compare. It names them 1 and 2, in an order that differs from query to query, and --key tells which is which.

The files have what customers searched for. Keep them out of the repository, which is public: logs/ is ignored.
"""
import csv
import json
import time
import zlib

from django.contrib.sites.models import Site
from django.core.management.base import BaseCommand, CommandError

from shop.models import Product
from shop.search import Search


class Command(BaseCommand):
    help = 'Shows how the product search answers the queries of a file, a query a line. Changes nothing.'

    def add_arguments(self, parser):
        parser.add_argument('queries', help='file with the queries')
        parser.add_argument('--site', default='www.sewing-world.ru', help='domain of the site whose products to search')
        parser.add_argument('--all', action='store_true', help='also the products that sewing-world.ru does not list (show_on_sw)')
        parser.add_argument('--top', type=int, default=10, help='how many first products to compare (default 10)')
        parser.add_argument('--show', type=int, default=3, help='how many first products to print for a query (default 3)')
        parser.add_argument('--baseline', help='JSON file with the answers of another search')
        parser.add_argument('--sheet', help='CSV file to write for people to compare the two searches')
        parser.add_argument('--key', help='CSV file to write with which list of the sheet is ours')

    def handle(self, *args, queries, site, top, show, baseline, sheet, key, **options):
        if sheet and not (baseline and key):
            raise CommandError('--sheet needs --baseline and --key')
        try:
            site = Site.objects.get(domain=site)
        except Site.DoesNotExist:
            raise CommandError(f'No site {site}')
        products = Product.objects.filter(sites=site, enabled=True)
        if not options['all'] and site.domain == 'www.sewing-world.ru':
            products = products.filter(show_on_sw=True)
        with open(queries, encoding='utf-8') as lines:
            queries = list(dict.fromkeys(line.strip() for line in lines if line.strip()))
        if not queries:
            raise CommandError('No queries')
        other = {}
        if baseline:
            with open(baseline, encoding='utf-8') as file:
                other = json.load(file)

        answers, times = {}, []
        empty = partial = corrected = 0
        for query in queries:
            started = time.perf_counter()
            search = Search(query, products)
            found = search.apply(products)
            count = found.count()
            first = list(found.order_by(*found.query.order_by, 'pk').values_list('pk', 'title', 'rank')[:max(top, show)])
            times.append((time.perf_counter() - started) * 1000)
            answers[query] = [pk for pk, _, _ in first[:top]]
            empty += not count
            partial += search.partial
            corrected += search.correction is not None
            notes = [f'→ {search.correction}'] if search.correction else []
            notes += ['closest'] if search.partial else []
            self.stdout.write(f'{query} [{count}] {", ".join(notes)}'.rstrip())
            for _, title, rank in first[:show]:
                self.stdout.write(f'    {rank:7.3f}  {title[:90]}')

        times.sort()
        self.stdout.write(f'\n{len(queries)} queries: {empty} found nothing ({empty / len(queries):.0%}), {partial} only the closest products, '
                          f'{corrected} corrected; {times[len(times) // 2]:.0f} ms median, {times[int(len(times) * .95)]:.0f} ms 95%, {times[-1]:.0f} ms at most')
        if baseline:
            compared = [query for query in queries if query in other]
            shared = [len(set(answers[query]) & set(other[query][:top])) / len(other[query][:top]) for query in compared if other[query]]
            nothing = sum(not other[query] for query in compared)
            self.stdout.write(f'Baseline: {len(compared)} queries, {nothing} found nothing; '
                              f'{sum(shared) / max(len(shared), 1):.0%} of its first {top} are among ours')
        if sheet:
            self.write_sheet(sheet, key, answers, other, top)

    def write_sheet(self, sheet, key, answers, other, top):
        compared = [query for query in answers if query in other]
        titles = dict(Product.objects.filter(pk__in={pk for query in compared for pk in (*answers[query], *other[query][:top])}).values_list('pk', 'title'))
        with open(sheet, 'w', encoding='utf-8-sig', newline='') as sheet, open(key, 'w', encoding='utf-8-sig', newline='') as key:
            sheet, key = csv.writer(sheet, delimiter=';'), csv.writer(key, delimiter=';')
            sheet.writerow(['Запрос', 'Поиск 1', 'Поиск 2', 'Какой лучше: 1, 2 или 0, если одинаково'])
            key.writerow(['Запрос', 'Наш поиск'])
            for query in compared:
                lists = ['\n'.join(titles.get(pk, f'№ {pk}, нет в каталоге') for pk in pks) or 'ничего не найдено'
                         for pks in (answers[query], other[query][:top])]
                ours = zlib.crc32(query.encode()) % 2  # looks random, and is the same in each run
                sheet.writerow([query, *(lists[::-1] if ours else lists), ''])
                key.writerow([query, ours + 1])
