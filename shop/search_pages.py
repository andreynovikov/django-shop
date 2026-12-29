"""
The pages of a site that a customer's search finds besides its products: categories, stores and blog entries.

Categories are found by their names, with those of the categories they are in: '40 см' in «Молнии» for 'молнии 40 см'. Then
come those that have the words only in their descriptions. Blog entries are found by their titles. Both take the words as
the product search understood them, with its synonyms, other forms and corrections (Search.understood).

Stores are found by the city and the address, with or without 'магазин' before them. All the words must be of these, so that
no search for products brings stores up. The other way round, when a city is typed or stores are asked for, no products are
listed by words that merely look like it, see StoreSearch.certain.

These are few, so they are compared here and not in the database. load_pages() keeps what they are compared by, and all
that a found one is shown with, in the cache: a change is seen within PAGES_TIMEOUT.
"""
from collections import Counter
from itertools import chain

from django.core.cache import cache
from django.db import connection
from django.db.models import Count

from blog.models import Entry
from shop.models import City, Product, Store
from shop.search import CONFIG, MAX_WORDS, PREPOSITIONS, WORD, is_beginning, load_synonyms, normalize, split_words, stems_of, unmix

PAGES_TIMEOUT = 600

STORES = 'магазин'
MIN_ASKED = 4  # letters of it, while the customer is typing
MIN_BEGUN = 3  # letters of a city or a street
# Words around those of an address that tell no store from another. Single letters, such as 'г' and 'д', don't either.
ADDRESS_WORDS = ('адрес', 'ближайший', 'бульвар', 'город', 'гор', 'дом', 'корпус', 'метро', 'наш', 'пер', 'переулок', 'пл', 'площадь', 'пр',
                 'просп', 'проспект', 'станция', 'ст', 'стр', 'строение', 'ул', 'улица', 'шоссе')
CITY, ADDRESS, NAME = 'city', 'address', 'name'


def plain(text):
    """ Few write the letter ё, and the stemmer takes it for another one """
    return text.replace('ё', 'е')


def words_of(text):
    return split_words(plain(normalize(text)))


def load_pages(site):
    """ The categories, stores and blog entries of the site as lists of dictionaries: how they are shown and found """
    key = f'search:pages:{site.pk}'
    pages = cache.get(key)
    if pages is None:
        pages = {'categories': load_categories(site), 'stores': load_stores(site), 'entries': load_entries(site)}
        stems = stems_of([*ADDRESS_WORDS, *chain.from_iterable(words_of(page[name]) for page, name in named(pages))])
        pages['address_words'] = {stem for word in ADDRESS_WORDS for stem in stems[word]}
        for page, name in named(pages):
            words = words_of(page[name])
            # what follows a preposition is what the thing is for, see PREPOSITIONS
            end = next((index for index, word in enumerate(words) if index and word in PREPOSITIONS), len(words))
            page[f'{name}_words'] = words
            page[f'{name}_stems'] = {stem for word in words for stem in stems[word]}
            page[f'{name}_thing'] = {stem for word in words[:end] for stem in stems[word]}
        cache.set(key, pages, PAGES_TIMEOUT)
    return pages


def named(pages):
    """ The pages with each of the fields that they are found by """
    for page in chain(pages['categories'], pages['entries']):
        yield page, 'name'
    for page in pages['stores']:
        for name in (CITY, ADDRESS, NAME):
            yield page, name


def load_categories(site):
    """ Those that the site's catalog leads to: active and not hidden, as all that they are in, with products to list """
    root = site.profile.root_category
    if root is None:
        return []
    fields = ('id', 'parent_id', 'name', 'slug', 'active', 'hidden', 'brief', 'description')
    tree = {category['id']: category for category in root.get_descendants().order_by('lft').values(*fields)}
    products = Counter()  # those of its subcategories too, one that is in several of them counts as often
    for category, number in Product.categories.through.objects.filter(category__in=list(tree), product__enabled=True, product__sites=site) \
            .order_by().values('category_id').annotate(number=Count('pk')).values_list('category_id', 'number'):
        while category in tree and tree[category]['active']:
            products[category] += number
            category = tree[category]['parent_id']
    shown = {}
    for pk, category in tree.items():  # parents first
        parent = shown.get(category['parent_id'])
        if products[pk] and category['active'] and not category['hidden'] and (parent or category['parent_id'] == root.pk):
            shown[pk] = {
                'id': pk, 'name': category['name'], 'products': products[pk],
                'path': f"{parent['path']}/{category['slug']}" if parent else category['slug'],
                'parents': [*parent['parents'], parent['name']] if parent else [],
                'parent': parent,
                'text': set(),
            }
    texts = {pk: plain(' '.join((tree[pk]['brief'], tree[pk]['description']))) for pk in shown}
    with connection.cursor() as cursor:
        # unlike a word by itself, a text is parsed as HTML: its tags are no words
        cursor.execute('SELECT id, tsvector_to_array(to_tsvector(%s, text)) FROM unnest(%s::int[], %s::text[]) AS texts(id, text)',
                       [CONFIG, list(texts), list(texts.values())])
        for pk, stems in cursor.fetchall():
            shown[pk]['text'] = set(stems)
    return list(shown.values())


def load_stores(site):
    stores = Store.objects.filter(site=site, enabled=True).select_related('city').order_by('city__country__ename', 'city__name', 'address')
    return [{
        'id': store.pk, 'city_id': store.city_id, 'city': store.city.name, 'address': ' '.join(filter(None, (store.address, store.address2))),
        'name': store.name, 'street': store.address, 'landmark': store.address2, 'hours': store.hours,
    } for store in stores]


def load_entries(site):
    entries = Entry.objects.filter(sites=site, status=Entry.PUBLISHED).order_by('-publication_date').only('title', 'slug', 'publication_date')
    return [{'id': entry.pk, 'name': entry.title, 'url': entry.get_absolute_url()} for entry in entries]


class NameSearch:
    """
    The words of a query, as the product search understood them, looked up in the names of the pages, and with `texts` in
    the descriptions of the categories as well
    """
    def __init__(self, pages, found, typing=False, texts=True):
        self.pages = pages
        self.texts = texts
        self.segments = found.understood
        # what each segment is found by: sets of stems, all of one, with those that longer ones begin with
        self.options = {segment: [({stem for stem in stems if not is_beginning(stem)}, tuple(filter(is_beginning, stems)))
                                  for stems in (*segment.alternatives, *((form,) for form in segment.forms))] for segment in self.segments}
        # The last word may be unfinished. The product search completes it to the words of the products only.
        self.begun = plain(self.segments[-1].words[-1]) if typing and self.segments else None

    def is_in(self, stems, segment):
        """ Whether a text of these stems has the segment """
        return any(stems.issuperset(whole) and all(any(stem.startswith(begun) for stem in stems) for begun in beginnings)
                   for whole, beginnings in self.options[segment])

    def has(self, page, segment, part='stems'):
        """ Whether the page has the segment in its name, or in what the name says the page is """
        if self.is_in(page[f'name_{part}'], segment):
            return True
        return self.begun is not None and segment is self.segments[-1] and part == 'stems' \
            and any(word.startswith(self.begun) for word in page['name_words'])

    def categories(self, number):
        if not self.segments:
            return []
        ranked = [(rank, index, category) for index, category in enumerate(self.pages['categories']) if (rank := self.rank(category))]
        return [category for *_, category in sorted(ranked, key=lambda item: item[:2])[:number]]

    def rank(self, category):
        """ The place of a category among those found, the lowest first, None when it isn't what the query says """
        path = [category]
        while path[-1]['parent']:
            path.append(path[-1]['parent'])
        own = [self.has(category, segment) for segment in self.segments]
        things = [self.has(category, segment, 'thing') for segment in self.segments]
        extra = len(category['name_thing']) - sum(things)  # what the name says besides the query
        size = -category['products']
        if any(own) and all(any(self.has(page, segment, 'thing' if segment.names_thing else 'stems') for page in path) for segment in self.segments):
            return 0, own.count(False), extra, size
        if all(own):  # accessories for what is searched for
            return 1, things.count(False), extra, size
        if self.texts and not all(segment.is_short_number for segment in self.segments) \
                and all(named or self.is_in(category['text'], segment) for named, segment in zip(own, self.segments)):
            return 2, things.count(False), own.count(False), size
        return None

    def entries(self, number):
        """ The newest first """
        if not self.segments:
            return []
        return [entry for entry in self.pages['entries'] if all(self.has(entry, segment) for segment in self.segments)][:number]


class StoreSearch:
    """
    The stores of the site that a customer's text asks for. `typing` is as in Search. `asked` tells that it has the word
    'магазин', then a site with stores has something to offer even when none is found. `text` is the rest, which products
    are searched for by: 'магазин ткани' asks for fabrics, not for what has a store in its description.
    """
    def __init__(self, site, text, typing=False):
        self.text = text
        self.asked = False
        self.certain = False  # whether nothing but stores is meant
        self.stores = []
        self.city = None  # the only city of the stores found, or the one where there are none: its name and, of the former, its id
        self.options = {}  # what each word of the address is found by: tuples of stems
        self.pages = pages = load_pages(site)
        if not pages['stores']:
            return
        words = [word for word in words_of(text) if word not in PREPOSITIONS][:MAX_WORDS]
        self.begun = words[-1] if typing and words else None
        stems = stems_of(words)
        synonyms = load_synonyms()
        asking = {word for word in words if STORES in stems[word] or word == self.begun and len(word) >= MIN_ASKED and STORES.startswith(word)}
        if asking:
            self.asked = True
            self.text = WORD.sub(lambda word: ' ' if plain(unmix(word[0].lower())) in asking else word[0], text)
        for word in words:
            if word in asking:
                continue
            if stems[word] and not pages['address_words'].issuperset(stems[word]) and (len(word) > 1 or word.isdigit()):
                self.options[word] = [stems[word], *synonyms.get(stems[word], ())]
        if self.options:
            # 'красный путь' and 'улица мира' are addresses, 'красная' and 'мира' may be anything
            names = [word for word in words if stems[word] and len(word) > 1 and not word[0].isdigit() and word != self.begun]
            self.find(pages['stores'], is_address=len(names) > 1)
        else:
            self.certain = self.asked

    def find(self, stores, is_address):
        places = {store['id']: [self.place(word, store) for word in self.options] for store in stores}
        typed = {stem for stems, *_ in self.options.values() for stem in stems}
        # a number is no address by itself, nor is the name of a store: 'швейный мир' isn't улица Мира
        named = [store['name_stems'] != typed
                 and any(place in (CITY, ADDRESS) and not word[0].isdigit() for word, place in zip(self.options, places[store['id']])) for store in stores]
        found = [store for store, has_name in zip(stores, named) if has_name and all(places[store['id']])]
        if not found and self.asked:  # the rest may be anything: 'магазин тканей казань'
            found = [store for store in stores if self.is_in(store['city_stems'])]
        # 'омск' isn't Омская улица of another city
        self.stores = [store for store in found if CITY in places[store['id']]] or found
        if self.stores:
            if len({store['city_id'] for store in self.stores}) == 1:
                self.city = {'id': self.stores[0]['city_id'], 'name': self.stores[0]['city']}
            self.certain = self.asked or is_address or any(self.is_in(store['city_stems']) for store in self.stores)
        elif self.asked and (name := self.other_city()):
            self.city = {'name': name}
            self.certain = True

    def place(self, word, store):
        """ What of the store the word is: its city, its address, its name or nothing """
        for place in (CITY, ADDRESS, NAME):
            if any(store[f'{place}_stems'].issuperset(stems) for stems in self.options[word]):
                return place
            for other in store[f'{place}_words'] if place != NAME else ():
                if other.startswith(word) and (word == self.begun and len(word) >= (1 if word.isdigit() else MIN_BEGUN)
                                               or word.isdigit() and not other[len(word):len(word) + 1].isdigit()):  # 26 of 26А, not of 260
                    return place
        return None

    def is_in(self, city):
        """ Whether the customer typed the whole name of the city, given by its stems """
        return any(city.issubset(stems) for options in self.options.values() for stems in options) \
            or city.issubset(chain.from_iterable(options[0] for options in self.options.values()))

    def other_city(self):
        """ The name of the city that was typed, when it's one without a store """
        names = City.objects.values_list('name', flat=True)
        words = {word for options in self.options.values() for stems in options for word in stems}
        with connection.cursor() as cursor:
            cursor.execute("SELECT name, tsvector_to_array(to_tsvector(%s, translate(lower(name), 'ё-', 'е '))) FROM unnest(%s::text[]) AS name",
                           [CONFIG, list(names)])
            cities = [(name, set(stems)) for name, stems in cursor.fetchall() if stems and words.issuperset(stems)]
        # the longest: 'нижний новгород' has 'новгород' too
        return max(cities, key=lambda city: len(city[1]), default=(None,))[0]

    def matched_words(self):
        """ The words of the stores found that are other forms of those typed, 'казань' for 'в казани': see Search.matched_words() """
        typed = tuple(self.options)
        shown = dict.fromkeys(word for store in self.stores for place in (CITY, ADDRESS) for word in WORD.findall(normalize(store[place])))
        if not typed or not shown:
            return []
        stems = stems_of(map(plain, shown))
        meant = set(chain.from_iterable(chain.from_iterable(self.options.values())))
        return [word for word in shown if not plain(word).startswith(typed) and not meant.isdisjoint(stems[plain(word)])]


def found_pages(found, stores, categories, entries, places, typing=False):
    """
    What a search finds besides products, at most so many of each: `found` is the Search of its words and `stores` their
    StoreSearch. None when there is nothing.
    """
    # descriptions mention the stores and their cities too
    names = NameSearch(stores.pages, found, typing, texts=not stores.asked and not stores.stores)
    pages = {'categories': names.categories(categories), 'entries': names.entries(entries)}
    if stores.asked or stores.stores:
        pages['stores'] = {'count': len(stores.stores), 'results': stores.stores[:places]}
        if stores.city:
            pages['stores']['city'] = stores.city
    return pages if any(pages.values()) else None
