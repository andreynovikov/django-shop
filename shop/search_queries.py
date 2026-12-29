"""
What customers search for (SearchQueryStat): the staff's list of what the shops lack or call otherwise, and the
suggestions of popular queries.

count_query() counts a search in Redis, so that searching writes nothing to the database, and save_queries() saves the
finished days each night (shop.tasks.update_search_index). Nothing tells who searched, and what looks like a phone number
or an e-mail address isn't counted. The counts are a convenience: without Redis they are lost, and the search works.
"""
import datetime
import logging
import re
from urllib.parse import urlsplit

import redis

from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from sewingworld import notifications

from shop.models import SearchQueryStat
from shop.search import normalize, split_words, stems_of

log = logging.getLogger(__name__)

# Hashes of a day by 'site id:query': how many times it was searched for, and what it found, '12' or '~12' for the closest,
# '12+' with pages of the site
COUNTS_KEY = 'sw:search:counts:{:%Y-%m-%d}'
FOUND_KEY = 'sw:search:found:{:%Y-%m-%d}'
KEPT_DAYS = 7  # in Redis, should the nightly task fail to run
MAX_QUERIES = 5000  # different ones a day, more is no customers' work
MAX_LENGTH = SearchQueryStat._meta.get_field('query').max_length
PERSONAL = re.compile(r'@|\d(?:[\s().+-]*\d){9}')

FORGOTTEN_DAYS = 365  # queries that nobody searches for any longer
# Popular ones are searched for on several days, so not by one customer trying, and find just what they say
POPULAR_DAYS = 3
POPULAR_SINCE = 90
POPULAR_NUMBER = 2000
POPULAR_TIMEOUT = 3600


def from_page_of(site, referer):
    """
    Whether a request was made by a page of the site itself. The storefronts' tests, their stage and local copies use the
    site's key and the same API, but nobody there is a customer.
    """
    try:
        return urlsplit(referer).hostname == site.domain
    except ValueError:  # no URL at all
        return False


def count_query(site, text, found, number, pages=False):
    """
    Counts a customer's search for the text on the site: the Search that looked it up, how many products it found and
    whether it found any pages, see shop/search_pages.py
    """
    query = normalize(text).strip(' .,;:!?"\'')
    if found.correction and not found.partial:
        query = found.correction  # one query, however it was mistyped
    if not query or len(query) > MAX_LENGTH or PERSONAL.search(query):
        return
    client = notifications.client()
    if client is None:
        return
    today = timezone.localdate()
    counts, results, field = COUNTS_KEY.format(today), FOUND_KEY.format(today), f'{site.pk}:{query}'
    try:
        pipeline = client.pipeline()
        pipeline.hincrby(counts, field, 1)
        pipeline.hset(results, field, f"{'~' if found.partial else ''}{number}{'+' if pages else ''}")
        pipeline.expire(counts, KEPT_DAYS * 86400)
        pipeline.expire(results, KEPT_DAYS * 86400)
        pipeline.hlen(counts)
        times, *_, queries = pipeline.execute()
        if times == 1 and queries > MAX_QUERIES:
            client.hdel(counts, field)
            client.hdel(results, field)
    except redis.RedisError as e:
        log.warning('Search query not counted: %s', e)


# A day is added once, whatever number of times it is saved
SAVE_DAY = """
INSERT INTO shop_searchquerystat AS known (site_id, query, count, days, last_day, products, partial, pages)
SELECT site_id, query, count, 1, %(day)s, products, partial, pages
FROM unnest(%(sites)s::int[], %(queries)s::text[], %(counts)s::int[], %(products)s::int[], %(partial)s::bool[], %(pages)s::bool[])
    AS counted(site_id, query, count, products, partial, pages)
WHERE site_id IN (SELECT id FROM django_site)
ON CONFLICT (site_id, query) DO UPDATE SET count = known.count + EXCLUDED.count, days = known.days + 1,
    last_day = EXCLUDED.last_day, products = EXCLUDED.products, partial = EXCLUDED.partial, pages = EXCLUDED.pages
WHERE known.last_day < EXCLUDED.last_day
"""


def save_queries():
    """ Moves the counts of the finished days from Redis to the database, and drops the queries of long ago """
    today = timezone.localdate()
    SearchQueryStat.objects.filter(last_day__lt=today - datetime.timedelta(days=FORGOTTEN_DAYS)).delete()
    client = notifications.client()
    if client is None:
        return
    for ago in range(KEPT_DAYS, 0, -1):  # the oldest first
        day = today - datetime.timedelta(days=ago)
        counts, found = COUNTS_KEY.format(day), FOUND_KEY.format(day)
        try:
            counted = client.hgetall(counts)
            results = client.hgetall(found) if counted else {}
        except redis.RedisError as e:
            log.warning('Search queries of %s not saved: %s', day, e)
            return
        if counted:
            save_day(day, counted, results)
            client.delete(counts, found)


def save_day(day, counted, results):
    rows = {'day': day, 'sites': [], 'queries': [], 'counts': [], 'products': [], 'partial': [], 'pages': []}
    for field, count in counted.items():
        site, _, query = field.decode().partition(':')
        result = results.get(field, b'0').decode()
        rows['sites'].append(int(site))
        rows['queries'].append(query)
        rows['counts'].append(int(count))
        rows['products'].append(int(result.strip('~+')))
        rows['partial'].append(result.startswith('~'))
        rows['pages'].append(result.endswith('+'))
    with connection.cursor() as cursor:
        cursor.execute(SAVE_DAY, rows)


def popular_queries(site):
    """
    What the site's customers search for again and again and find, with the words of each query, the most popular first:
    of those that differ only by the endings or the order of their words, the most popular one
    """
    key = f'search:popular:{site.pk}'
    popular = cache.get(key)
    if popular is None:
        since = timezone.localdate() - datetime.timedelta(days=POPULAR_SINCE)
        queries = SearchQueryStat.objects.filter(site=site, products__gt=0, partial=False, days__gte=POPULAR_DAYS, last_day__gte=since) \
            .order_by('-count', 'query').values_list('query', flat=True)[:POPULAR_NUMBER]
        words = {query: split_words(query) for query in queries}
        stems = stems_of(word for query in words.values() for word in query)
        different = {}
        for query, have in words.items():
            different.setdefault(frozenset(stem for word in have for stem in stems[word]), (query, have))
        popular = list(different.values())
        cache.set(key, popular, POPULAR_TIMEOUT)
    return popular


def suggest_queries(site, text, number):
    """ Popular queries that have the words typed so far, or words that begin so: first those that begin with the text """
    words = split_words(text)
    if not words:
        return []
    text = normalize(text)
    suggested = [query for query, have in popular_queries(site)
                 if query != text and all(any(word.startswith(begun) for word in have) for begun in words)]
    return sorted(suggested, key=lambda query: not query.startswith(text))[:number]
