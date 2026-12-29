"""
The product search: what the index of a product (Product.fts_vector) holds, and how a customer's words are looked up in it.

update_index() fills the index from the product's texts, its type, brand and categories, and from the words staff or a
language model gave it (ProductSearchData.keywords), together with how often it was ordered. A save in the admin does it for the
product, the nightly shop.tasks.update_search_index for all of them, which picks up what no save tells of: renamed
categories and brands, orders, products changed by an import.

Search finds the products that have every word of the query, in any form, or a synonym of it (SearchSynonym). What the
query names, such as 'лампа' in 'лампа для janome 550e', must be in the product's name, type, categories or given words: a
description that mentions a lamp doesn't make the machine one. What it is for, brands and models may be anywhere.
Part numbers are found however they are divided: '412 67 40-01', '4126740-01' and '412674001' are the same one, and its
beginning is enough. When there is no such product, the search goes on until something is found:
1. a query typed in the other keyboard layout is read in the right one ('l;fyjvt' is 'джаноме');
2. words that no product has are corrected to the closest ones of the catalog (SearchWord) or taken apart when a space is
   missing, see Search.correction;
3. a word that is still unknown is corrected with less certainty, when a product has it and all the others;
4. the closest products do, see Search.partial: the thing that the query names, for something else; then those with a
   part of its name ('шнур' for 'атласный шнур'); then those that only mention the words. In each case the more words,
   the better.

The best matches come first: by how well the texts match, by orders of the last year (by their value when the query is only a
brand or a model, whose machines matter more than the needles), with products of the very type asked for ahead of their
accessories, and those out of stock behind. What a title says after a preposition counts for less: a foot 'для машин с
вертикальным челноком' is no shuttle. When the query is one general word, the types of products take turns.
"""
import datetime
import re
import unicodedata
from functools import reduce
from itertools import chain, combinations
from operator import and_, or_

from django.contrib.postgres.search import SearchQuery, SearchRank, TrigramSimilarity, quote_lexeme
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Case, ExpressionWrapper, F, FloatField, Q, Value, When, Window
from django.db.models.functions import Cast, Coalesce, Ln, Power, RowNumber
from django.utils import timezone

from shop.models import Order, Product, ProductSearchData, SearchSynonym, SearchWord

CONFIG = 'russian'

# Longer queries are cut: nobody types them, and each word may cost a query of its own
MAX_LENGTH = 200
MAX_WORDS = 8

# Weights of ts_rank for the parts of the index: D, C, B, A
WEIGHTS = [0.05, 0.2, 0.4, 1.0]
NAMING = 'ABC'  # the parts that say what the product is, all but its descriptions
OWN_NAME = 'A'
IN_NAME = 'AB'  # the parts that have the product's name, with what it says after a preposition
ALL_NAMED, ONE_NAMED = 'all', 'one'  # how many of the words that name the thing must be there
POPULARITY = 0.5  # how much a product's orders lift it, on a logarithmic scale
TYPE_BOOST = 3.0  # of a product whose type the query names: machines before their accessories
OUT_OF_STOCK = 0.2
CODE_BOOST = 100.0  # of the very part number typed, ahead of the longer ones however popular, even out of stock
TAKE_TURNS = 0.5  # how much each next product of a type goes down when the query is one general word, the root of its number

# Typing errors that are corrected: two in a word of that many letters, one in a shorter one. The first letter is seldom
# wrong: when it is, only a longer word is corrected, and only that ('чайка' is no 'гайка').
MIN_CORRECTED = 4
TWO_ERRORS = 8
WRONG_START = 6
SHORT, COMMON = 5, 20  # words up to SHORT letters are close to many, so they are corrected only to those of COMMON products
SIMILAR = 0.15  # trigram similarity of the words compared letter by letter
CORRECTIONS = 3  # the closest words tried
COMPLETIONS = 20  # words that the last one of an unfinished query may become, the most common
MIN_PART = 3  # letters of each of two words typed without a space
MIN_OTHER_LAYOUT = 4  # letters and digits typed in the wrong layout: fewer make some sense in either
SHORT_NUMBER = 4  # digits of a number that finds colors and sizes as well: alone it isn't enough for a closest product
# A word that the catalog has is right, though this storefront sells nothing by it, unless another is that many times
# more common: titles have typing errors too
MORE_COMMON = 10

SYNONYMS_TIMEOUT = 600  # the admin that changes them drops them from the cache, this is for a cache that isn't shared
INDEX_CHUNK = 1000  # products updated by one statement, which locks their rows until it is done

WORD = re.compile(r'\d+(?:[.,]\d+)+|\w+')
# What follows them says what the thing is for, or has: a table for a sewing machine is no sewing machine
PREPOSITIONS = ('без', 'в', 'для', 'из', 'к', 'на', 'от', 'по', 'под', 'с', 'со')

EN_KEYS = "`qwertyuiop[]asdfghjkl;'zxcvbnm,."
RU_KEYS = 'ёйцукенгшщзхъфывапролджэячсмитьбю'
TO_RU = str.maketrans(EN_KEYS, RU_KEYS)
TO_EN = str.maketrans(RU_KEYS, EN_KEYS)
MISTYPED_FOR = ('доя', 'жля', 'лдя', 'доч')  # 'для', too short to be corrected as other words are

# Letters that look the same in both alphabets, small or capital: titles have words such as 'Мadeira' with a Cyrillic М
LATIN_LOOKALIKES = 'aeopcxykmtbh'
CYRILLIC_LOOKALIKES = 'аеорсхукмтвн'
TO_LATIN = str.maketrans(CYRILLIC_LOOKALIKES, LATIN_LOOKALIKES)
TO_CYRILLIC = str.maketrans(LATIN_LOOKALIKES, CYRILLIC_LOOKALIKES)
CYRILLIC = re.compile('[а-яё]')
# Stems of the nouns that have a vowel between the last two consonants in some forms and not in others, see other_forms()
VOWELS = 'аеёиоуыэюя'
VOWEL_LOST = re.compile(f'(?P<start>[а-я]+[^{VOWELS}])(?P<last>[кцнл])')
VOWEL_FOUND = re.compile('(?P<start>[а-я]{2,})[ое](?P<last>[кцнл])')
SOFT_NOUN = re.compile(f'ень$|[^{VOWELS}]н(?:и|я|ю|ей|ем|ям|ями|ях)$')
LATIN = re.compile('[a-z]')
MODEL = re.compile(r'[a-z\d]')
NAME_AND_NUMBER = re.compile(r'([^\W\d]{4,})(\d\w*)')
MIXED = '[a-zA-Z][а-яА-ЯёЁ]|[а-яА-ЯёЁ][a-zA-Z]'

# Part numbers have lexemes of their own, see codes_of(). The mark keeps words from finding them: 'janome 2002' is no
# beginning of 200-203-104.
CODE_MARK = '#'
CODE_LENGTH, CODE_DIGITS = 5, 3  # shorter ones are only looked up as words
JOINED_DIGITS = 6  # of a part number typed in parts, fewer may be anything: '40 100'
JOINED_PARTS = 6
CODE_LIST = re.compile('[(),;+]+')  # between the part numbers of a field
CODE_BRAND = re.compile(r'^\s*(?:[^\W\d]+[\W_]+|[^\W\d]{4,}(?=\d))+')  # before a number: 'Madeira 9431P', 'Janome797261002'
CODE_DIVIDER = re.compile(r'[\s./–—-]+')
CODE_PART = re.compile(r'\w*\d\w*|[^\W\d]{1,3}')


def unmix(word):
    """ The word in one alphabet when it mixes both and its stray letters look the same there, else as it is """
    cyrillic, latin = len(CYRILLIC.findall(word)), len(LATIN.findall(word))
    if cyrillic and latin:
        ways = [(TO_LATIN, CYRILLIC), (TO_CYRILLIC, LATIN)]
        for table, stray in ways if latin >= cyrillic else reversed(ways):
            fixed = word.translate(table)
            if not stray.search(fixed):
                return fixed
    return word


def look_alikes(word):
    """
    A model or a size in the letters of the other alphabet, when all of them look the same there: '500e' for '500е' and
    back. Customers and titles have either, and unlike a word such a number doesn't tell which one is right.
    """
    if not any(map(str.isdigit, word)):
        return []
    ways = ((word.translate(table), stray) for table, stray in ((TO_LATIN, CYRILLIC), (TO_CYRILLIC, LATIN)))
    return [other for other, stray in ways if other != word and not stray.search(other)]


def normalize(text):
    """ The text in lower case, without control characters and extra spaces """
    text = unicodedata.normalize('NFC', text[:MAX_LENGTH]).lower().replace('_', ' ')
    return ' '.join(''.join(char if char.isprintable() else ' ' for char in text).split())


def split_words(text):
    return [unmix(word) for word in WORD.findall(normalize(text))]


def query_words(text):
    """ The words of a query that are looked up, each once (see ranked_by), with the prepositions between them """
    words = []
    for word in split_words(text):
        if word in PREPOSITIONS or word in MISTYPED_FOR:
            words.append('для' if word in MISTYPED_FOR else word)
        elif word not in words:
            words.append(word)
        if sum(word not in PREPOSITIONS for word in words) == MAX_WORDS:
            break
    return words


def stems_of(words):
    """ The lexemes that the index has for each of the words or phrases, none for a stop word such as 'для' """
    words = list(dict.fromkeys(words))
    if not words:
        return {}
    with connection.cursor() as cursor:
        cursor.execute('SELECT word, tsvector_to_array(to_tsvector(%s, word)) FROM unnest(%s::text[]) AS word', [CONFIG, words])
        return {word: tuple(stems) for word, stems in cursor.fetchall()}


def other_forms(word, stem):
    """
    The stems of a noun's forms that have a vowel more or less, 'замок' for 'замки' and 'катушк' for 'катушек': the
    stemmer only cuts endings off. Not all of them are words, which does no harm: no product has those.
    """
    if not (match := VOWEL_LOST.fullmatch(stem) or VOWEL_FOUND.fullmatch(stem)):
        return []
    start, last = match['start'], match['last']
    if last == 'н' and not SOFT_NOUN.search(word):  # 'ремень' and 'ремни', but 'сложный' is no form of 'сложение'
        return []
    if match.re is VOWEL_LOST:
        if start[-1] in 'йь':  # 'линейка', 'кольцо'
            return [f'{start[:-1]}е{last}']
        return [f'{start}о{last}', f'{start}е{last}']
    if start[-1] in VOWELS:  # 'линеек'
        return [f'{start}й{last}']
    return [f'{start}{last}', f'{start}ь{last}']


def code_of(text):
    """
    A part number as the index has it, without what divides it and with Latin letters for the Cyrillic ones that look the
    same: 'b447102a' for 'В4471-02А'. Empty when it is too short to be told from other numbers.
    """
    code = ''.join(filter(str.isalnum, normalize(text))).translate(TO_LATIN)
    return code if len(code) >= CODE_LENGTH and sum(map(str.isdigit, code)) >= CODE_DIGITS else ''


def codes_of(*fields):
    """
    The part numbers in the fields of a product, each with and without the brand before it. '12494621/12450755' are two,
    but '40/365 101' is one, so what has a slash is taken both ways.
    """
    parts = {part for field in fields for piece in CODE_LIST.split(field) for part in (piece, *piece.split('/'))}
    return {code for part in parts for code in (code_of(part), code_of(CODE_BRAND.sub('', part, count=1))) if code}


def phrases(text):
    """ The phrases of a synonym's field, separated by commas, as the words that a query has """
    return [' '.join(words) for words in map(split_words, text.split(',')) if words]


def load_synonyms():
    """ The stems of each phrase that customers type, with those of the phrases to look for besides it """
    synonyms = cache.get(SearchSynonym.CACHE_KEY)
    if synonyms is None:
        rows = [(phrases(words), phrases(meanings)) for words, meanings in SearchSynonym.objects.values_list('words', 'meanings')]
        # word by word: the lexemes of a whole phrase come sorted, not in its order
        stems = stems_of(word for row in rows for column in row for phrase in column for word in phrase.split())

        def phrase_stems(phrase):
            return tuple(stem for word in phrase.split() for stem in stems[word])

        synonyms = {}
        for typed, meanings in rows:
            for phrase in filter(None, map(phrase_stems, typed)):
                synonyms.setdefault(phrase, []).extend(filter(None, map(phrase_stems, meanings)))
        cache.set(SearchSynonym.CACHE_KEY, synonyms, SYNONYMS_TIMEOUT)
    return synonyms


def is_beginning(stem):
    """ Whether longer ones are found by it too: the start of a model or part number is enough, '4423' for 4423S, 'sk840' for SK840N """
    digits = sum(char.isdigit() for char in stem)
    return stem.isalnum() and (digits >= 4 or 0 < digits < len(stem) and len(stem) > 2)


def term(stem, weights=''):
    """ A lexeme of a tsquery, in the parts of the index with these weights or in any """
    options = ('*' if is_beginning(stem) else '') + weights
    return quote_lexeme(stem) + (f':{options}' if options else '')


def code_term(code, whole=False):
    """ The lexeme of a part number, or of all that begin so """
    return quote_lexeme(CODE_MARK + code) + ('' if whole else ':*')


class ParsedQuery(SearchQuery):
    """ A tsquery of lexemes as the index has them, which a configuration would stem once more """
    template = '%(expressions)s::tsquery'


class Segment:
    """
    A word of the query, or several that a synonym takes as one, with all that it may be found by. The segments up to
    the first preposition name the thing itself.
    """
    def __init__(self, words, alternatives, forms, names_thing, unfinished=False):
        self.words = words
        self.unfinished = unfinished  # a number that may go on: '71' finds 710 too, in the products' names only
        self.alternatives = list(dict.fromkeys(alternatives))  # tuples of stems
        self.forms = [form for form in forms if (form,) not in self.alternatives]  # stems, see other_forms()
        self.codes = list(filter(None, map(code_of, words)))
        # Brands and models, which have Latin letters or digits here, say which thing or what it fits, not what it is
        self.names_thing = names_thing and not any(MODEL.search(stem) for stems in self.alternatives for stem in stems)

    def tsquery(self, weights='', form_weights=''):
        found = [' & '.join(term(stem, weights) for stem in stems) for stems in self.alternatives]
        found += [term(form, form_weights) for form in self.forms]
        if self.unfinished:
            found += [f'{quote_lexeme(stem)}:*{IN_NAME}' for stem in self.stems]
        found += map(code_term, self.codes)
        return f"({' | '.join(found)})"

    @property
    def is_short_number(self):
        return all(word.isdigit() and len(word) <= SHORT_NUMBER for word in self.words)

    @property
    def stems(self):
        return sorted({stem for stems in self.alternatives for stem in stems})


def completions(words):
    """ What the last word may become while the customer is typing: the words of the catalog that begin so, the most common first """
    # 'за' may become 'зажим', but in 'лапка для' the next word is to come
    if not words or not words[-1].isalpha() or len(words) > 1 and words[-1] in PREPOSITIONS:
        return []
    return list(SearchWord.objects.filter(word__startswith=words[-1]).exclude(word=words[-1]).order_by('-products', 'word')
                .values_list('word', flat=True)[:COMPLETIONS])


def segments_of(words, typing=False, codes=None):
    """
    The words that mean something to the search, each with its synonyms, the longest phrases first. While the customer is
    typing, the last word may be any that begins so, and the last number too: 'pfaff 71' is on the way to 'pfaff 710'.
    A number alone is taken as it is, too many begin with it. `codes` has the parts of the part numbers that were
    typed in parts, for products that have them as words.
    """
    codes = codes or {}
    endings = completions(words) if typing else []
    others = {word: look_alikes(word) for word in words}
    stems = stems_of([*words, *endings, *chain.from_iterable([*codes.values(), *others.values()])])
    synonyms = load_synonyms()
    longest = max(map(len, synonyms), default=1)
    endings = [found for ending in endings if stems[ending] for found in (stems[ending], *synonyms.get(stems[ending], ()))]
    last = words[-1] if endings else None
    preposition = next((index for index, word in enumerate(words) if index and word in PREPOSITIONS), len(words))
    named = sum(bool(stems[word]) or word == last for word in words[:preposition])
    words = [word for word in words if stems[word] or word == last]
    segments = []
    start = 0
    while start < len(words):
        for length in range(min(longest, len(words) - start), 0, -1):
            taken = words[start:start + length]
            typed = tuple(stem for word in taken for stem in stems[word])
            if length == 1 or typed in synonyms and all(stems[word] for word in taken):
                alternatives = [typed, *synonyms.get(typed, ())] if typed else []
                forms = other_forms(taken[0], typed[0]) if length == len(typed) == 1 else []
                alternatives += [found for form in forms for found in synonyms.get((form,), ())]
                if taken == [last]:
                    alternatives += endings
                if length == 1:
                    alternatives += [stems[other] for other in others[taken[0]] if stems[other]]
                if length == 1 and taken[0] in codes:
                    alternatives.append(tuple(stem for part in codes[taken[0]] for stem in stems[part]))
                unfinished = typing and 0 < start == len(words) - 1 and any(map(str.isdigit, words[-1]))
                segments.append(Segment(taken, alternatives, forms, names_thing=start < named, unfinished=unfinished))
                start += length
                break
    return segments


def typing_errors(word, right):
    """ Letters to change, add, drop or swap with the next one to get the right word """
    before, last = None, list(range(len(right) + 1))
    for row, letter in enumerate(word, 1):
        current = [row]
        for column, other in enumerate(right, 1):
            errors = min(last[column] + 1, current[-1] + 1, last[column - 1] + (letter != other))
            if before and column > 1 and letter == right[column - 2] and word[row - 2] == other:
                errors = min(errors, before[column - 2] + 1)
            current.append(errors)
        before, last = last, current
    return last[-1]


def closest_words(word, confirmed=False):
    """
    The words of the catalog that a mistyped one may be, the closest first, the most common of those equally close. When
    the rest of the query is to confirm them, also those with one error that are rare or start with another letter.
    """
    if len(word) < MIN_CORRECTED or any(char.isdigit() for char in word):
        return []
    products = SearchWord.objects.filter(word=word).values_list('products', flat=True).first() or 0
    common = max(products * MORE_COMMON, COMMON if len(word) <= SHORT and not confirmed else 0)
    similar = SearchWord.objects.exclude(word=word).filter(products__gte=common).annotate(similarity=TrigramSimilarity('word', word)).filter(
        similarity__gte=SIMILAR).order_by('-similarity', '-products').values_list('word', 'products')[:30]
    close = []
    for right, products in similar:
        errors = typing_errors(word, right)
        if errors == 1 and (word[0] == right[0] or len(word) >= WRONG_START or confirmed) \
                or errors == 2 and word[0] == right[0] and len(word) >= TWO_ERRORS:
            close.append((errors, -products, right))
    return [right for *_, right in sorted(close)[:CORRECTIONS]]


def taken_apart(word):
    """ The two words of the catalog that were typed without a space, or a name and its number: 'швейнаямашина', 'janome1523' """
    if match := NAME_AND_NUMBER.fullmatch(word):
        name, number = match.groups()
        names = [name] if SearchWord.objects.filter(word=name).exists() else closest_words(name)
        return [names[0], number] if names else []
    ways = [(word[:index], word[index:]) for index in range(MIN_PART, len(word) - MIN_PART + 1)] if word.isalpha() else []
    known = dict(SearchWord.objects.filter(word__in={part for way in ways for part in way}).values_list('word', 'products'))
    ways = [way for way in ways if all(part in known for part in way)]
    return list(max(ways, key=lambda way: min(known[part] for part in way), default=()))


class Search:
    """
    A customer's query looked up in the given products: those the storefront lists, whatever filters are picked, so that
    picking one doesn't change what the words mean. `query` is what finds the products, None when nothing does.
    `typing` is for suggestions, when the customer may not have finished the last word. `exact` is for a text that means
    something else, a city: only products that are just what it says are found, and no word is corrected.
    """
    def __init__(self, text, products, typing=False, exact=False):
        self.products = products.order_by()
        self.typing = typing
        self.correction = None  # the query as it was understood, when some words were corrected
        self.partial = False  # no product is just what the query says, those found are the closest
        self.query = self.ranked_by = None
        self.segments = []  # what the products are found by
        self.understood = []  # all the segments of the query, the words corrected, whether products are found by them or not
        self.thing = []  # what the query names, without brands, models and what it is for: segments
        self.general = False  # the query is one word that names many things, such as 'нитки'
        self.codes = {}  # part numbers that were typed in parts, with these

        words = query_words(self.join_codes(text))
        self.understood = typed_segments = segments = self.segments_of(words)
        if not segments or self.find(segments) or exact:
            return
        known = self.known(segments)
        if len(known) < len(segments) and (typed := self.other_layout(text)):
            words, segments = typed
            self.understood = segments
            if self.find(segments):
                return
            known = segments
        if corrected := self.correct(words, segments, known):
            words = corrected
            self.understood = segments = self.segments_of(words)
            if self.find(segments):
                return
            known = self.known(segments)
        if self.guess(words, segments, known):
            return
        self.partial = self.find_closest(segments, known)
        if not self.partial:
            self.correction = None
            self.understood = typed_segments

    def segments_of(self, words):
        return segments_of(words, self.typing, self.codes)

    def join_codes(self, text):
        """ The text with each part number of these products that is typed in parts, such as '412 67 40-01', as one word """
        text = normalize(text)
        parts = list(re.finditer(r'\w+', text))[:MAX_WORDS * 2]
        ways = {}
        for start in range(len(parts)):
            for end in range(start, min(start + JOINED_PARTS, len(parts))):
                part = parts[end].group()
                if not CODE_PART.fullmatch(part) or part in PREPOSITIONS \
                        or end > start and not CODE_DIVIDER.fullmatch(text, parts[end - 1].end(), parts[end].start()):
                    break
                code = code_of(text[parts[start].start():parts[end].end()])
                if end > start and sum(map(str.isdigit, code)) >= JOINED_DIGITS:
                    ways[start, end] = code
        if not ways or not self.has_code(*ways.values()):
            return text
        joined = []
        for start, end in sorted(ways, key=lambda way: (way[0] - way[1], way)):  # the longest first
            if all(end < other_start or start > other_end for other_start, other_end in joined) and self.has_code(ways[start, end]):
                joined.append((start, end))
        for start, end in sorted(joined, reverse=True):
            code = ways[start, end]
            self.codes[code] = [unmix(part.group()) for part in parts[start:end + 1]]
            text = f'{text[:parts[start].start()]}{code}{text[parts[end].end():]}'
        return text

    def has_code(self, *codes):
        return self.products.filter(fts_vector=ParsedQuery(' | '.join(map(code_term, codes)))).exists()

    def find(self, segments):
        """ Whether any products are just what the query says """
        return self.find_named([segments], [segment for segment in segments if segment.names_thing])

    def find_named(self, ways, thing):
        """ Whether any products are the thing that each of the ways has: by all of its words, or else by one of them """
        # 'нитки полиэстер': the material is only described
        return self.search(ways, ALL_NAMED) or len(thing) > 1 and self.search(ways, ONE_NAMED)

    def find_closest(self, segments, known):
        """ Whether there are products that the query may mean, although none is just what it says """
        thing = [segment for segment in segments if segment.names_thing]
        others = [segment for segment in known if not segment.names_thing]
        tried = len(known) == len(segments)  # all of them together, by find()

        def some_of(segments, but=0):
            """ The ways to take some of the segments, all but so many at most, the most of them first """
            return (list(combinations(segments, number)) for number in range(len(segments) - but, -1, -1))

        # the thing itself, for something else
        if thing and all(segment in known for segment in thing) and any(
                self.find_named([[*thing, *some] for some in ways], thing) for ways in some_of(others, but=tried)):
            return True
        # something of that name: a cord for 'атласный шнур'
        if len(thing) > 1 and any(self.search([some for some in ways if any(segment.names_thing for segment in some)], ONE_NAMED)
                                  for ways in some_of(known, but=tried)):
            return True
        # what mentions the words, more than a color or a size of that number
        return any(self.search([some for some in ways if not all(segment.is_short_number for segment in some)]) for ways in some_of(known))

    def search(self, ways, named=None):
        """
        Whether any products have all the segments of one of the ways, and all or one of those that name the thing in
        the parts that say what the product is; the search is for them then
        """
        def anywhere(segment):
            # Another form names a thing only in its own name: 'крючок' isn't the needles of the category 'Крючки и спицы'
            return segment.tsquery(form_weights=OWN_NAME if named and segment.names_thing else '')

        def terms(segments):
            naming = [segment.tsquery(NAMING, OWN_NAME) for segment in segments if segment.names_thing]
            if named == ALL_NAMED:
                return naming + [anywhere(segment) for segment in segments if not segment.names_thing]
            return [anywhere(segment) for segment in segments] + ([f"({' | '.join(naming)})"] if named and naming else [])

        query = ' | '.join(' & '.join(terms(segments)) for segments in ways)
        if not query or not self.products.filter(fts_vector=ParsedQuery(query)).exists():
            return False
        self.query = query
        # In an AND ts_rank counts pairs of different words, so it must not have the terms of the thing twice: a product
        # with one of the synonyms has no pair and ranks at zero
        self.ranked_by = ' | '.join(' & '.join(map(anywhere, segments)) for segments in ways)
        self.segments = list({segment: None for segments in ways for segment in segments})
        self.thing = [segment for segment in self.segments if segment.names_thing]
        self.general = len(ways) == 1 and list(ways[0]) == self.thing and len(self.thing) == 1
        return True

    def is_known(self, segment):
        return self.products.filter(fts_vector=ParsedQuery(segment.tsquery())).exists()

    def known(self, segments):
        return list(filter(self.is_known, segments))

    def other_layout(self, text):
        """ The query typed without switching the keyboard: when all its words make sense in the other layout, else None """
        text = normalize(text)
        for table in (TO_RU, TO_EN):
            typed = text.translate(table)
            # counted as they were meant: 'юбка' is typed as '.,rf'
            if typed == text or sum(char.isalnum() for char in typed) < MIN_OTHER_LAYOUT:
                continue
            words = query_words(self.join_codes(typed))
            segments = self.segments_of(words)
            if segments and all(map(self.is_known, segments)):
                self.correction = ' '.join(words)
                return words, segments
        return None

    def correct(self, words, segments, known):
        """
        The words with the unknown ones corrected, each to a word that finds products here, or None when there is nothing
        to correct. Words with synonyms are right: somebody wrote them down.
        """
        corrections = {}
        for segment in segments:
            if segment in known or len(segment.alternatives) > 1:
                continue
            for word in segment.words:
                right = next((closest for closest in closest_words(word) if any(map(self.is_known, segments_of([closest])))), None)
                if right is not None:
                    corrections[word] = [right]
                elif parts := taken_apart(word):
                    corrections[word] = parts
        if not corrections:
            return None
        words = [right for word in words for right in corrections.get(word, [word])]
        self.correction = ' '.join(words)
        return words

    def guess(self, words, segments, known):
        """
        Whether products have all the words when the only unknown one is corrected with less certainty: they confirm it,
        as Heavy Duty does for 'heavu duty', where 'heavu' alone could be anything
        """
        unknown = [segment for segment in segments if segment not in known]
        if len(unknown) != 1 or not known or len(unknown[0].alternatives) > 1:
            return False
        mistyped, = unknown[0].words
        for right in closest_words(mistyped, confirmed=True):
            guessed = [right if word == mistyped else word for word in words]
            guessed_segments = self.segments_of(guessed)
            if self.find(guessed_segments):
                self.understood = guessed_segments
                self.correction = ' '.join(guessed)
                return True
        return False

    def apply(self, queryset):
        """ The products of the queryset that are found, the best matches first, with their rank """
        if self.query is None:
            return queryset.none().annotate(rank=Value(0.0, output_field=FloatField()))
        query = ParsedQuery(self.query)
        orders = Coalesce(F('search_data__popularity'), 0)
        if not self.thing:  # only a brand or a model: by the value of the orders, in thousands
            orders = ExpressionWrapper(orders * F('price') / Value(1000), output_field=FloatField())
        rank = ExpressionWrapper(
            SearchRank(F('fts_vector'), ParsedQuery(self.ranked_by), weights=WEIGHTS)
            * (Value(1.0) + Value(POPULARITY) * Ln(Value(1.0) + orders))
            # its stock counted already as none, not one below zero that waits to be counted
            * Case(When(num=0, then=Value(OUT_OF_STOCK)), default=Value(1.0), output_field=FloatField())
            * Case(When(self.is_the_thing(), then=Value(TYPE_BOOST)), default=Value(1.0), output_field=FloatField()),
            output_field=FloatField())
        if codes := [code_term(code, whole=True) for segment in self.segments for code in segment.codes]:
            typed = Case(When(fts_vector=ParsedQuery(' | '.join(codes)), then=Value(CODE_BOOST)), default=Value(1.0), output_field=FloatField())
            rank = ExpressionWrapper(rank * typed, output_field=FloatField())
        found = queryset.filter(fts_vector=query)
        if self.general and not self.partial:
            # 'нитки' shows sewing, overlock and bobbin threads, and not the many colors of the most popular ones
            # by id when equal, as the list goes: else the pages of it could repeat or skip products
            turn = Window(RowNumber(), partition_by=F('type_prefix'), order_by=[rank.desc(), 'pk'])
            rank = ExpressionWrapper(rank / Power(Cast(turn, FloatField()), Value(TAKE_TURNS)), output_field=FloatField())
        return found.annotate(rank=rank).order_by('-enabled', '-rank')

    def matched_words(self, titles):
        """
        The words of the titles that the query means and doesn't begin itself: other forms of its words, 'лапка' for
        'лапки', and synonyms, 'janome' for 'джаноме'
        """
        titles = [WORD.findall(normalize(title)) for title in titles]
        stems = stems_of(unmix(word) for words in titles for word in words)
        typed = tuple(word for segment in self.understood for word in segment.words)
        meant = [set(found) for segment in self.understood for found in [*segment.alternatives, *((form,) for form in segment.forms)]]
        matched = {}
        for words in titles:
            have = {word: stems[unmix(word)] for word in words}
            found = {stem for phrase in meant if phrase.issubset(chain.from_iterable(have.values())) for stem in phrase}
            matched.update({word: None for word in words if not found.isdisjoint(have[word]) and not word.startswith(typed)})
        return list(matched)

    def is_the_thing(self):
        """ Whether a product's type says no more than the query, or all that it names: 'нитки' for 'нитки швейные' """
        stems = {stem for segment in self.thing for stem in [*segment.stems, *segment.forms]}
        condition = Q(search_data__type_words__len__gt=0, search_data__type_words__contained_by=sorted(stems))
        if self.thing:
            condition |= reduce(and_, map(self.names_type, self.thing))
        return condition

    @staticmethod
    def names_type(segment):
        """ Whether the segment is in a product's type. Its other forms are only as the first word: 'набор ниток' is no 'нитки'. """
        return reduce(or_, (Q(type_prefix__istartswith=form) for form in segment.forms), Q(search_data__type_words__overlap=segment.stems))


# The index of the products. A: what names the product; B: its type and what its title says after a preposition; C: the
# words given to it and its categories; D: its descriptions, the short one too: 'японская сборка' names no machine. Customers write codes and models with spaces, hyphens or neither, so those of the name
# are there in each way: 'SK840/SRP-60N' also as sk840 and srp60n, and taken apart into sk, 840, srp, 60 and n. Part numbers
# are there once more as a whole, see codes_of().
UPDATE_VECTORS = r"""
WITH paths AS (
    SELECT category.id, string_agg(parent.name, ' ' ORDER BY parent.level) AS names
    FROM shop_category category
    JOIN shop_category parent ON parent.tree_id = category.tree_id AND parent.lft <= category.lft AND parent.rght >= category.rght
    WHERE category.active AND parent.active AND parent.level > 0
    GROUP BY category.id
), categories AS (
    SELECT link.product_id, string_agg(paths.names, ' ' ORDER BY paths.id) AS names
    FROM shop_product_categories link JOIN paths ON paths.id = link.category_id
    WHERE link.product_id = ANY(%(ids)s)
    GROUP BY link.product_id
), vectors AS (
    SELECT product.id,
        setweight(to_tsvector(%(config)s, concat_ws(' ', regexp_replace(product.title, %(preposition)s, '', 'i'),
                                                    regexp_replace(unmixed.title, %(preposition)s, '', 'i'), product.code, product.article,
                                                    product.partnumber, manufacturer.name, product.whatisit)), 'A')
        || setweight(to_tsvector(%(config)s, concat_ws(' ', product.title, unmixed.title, product.type_prefix, product.whatis, product.runame,
            regexp_replace(regexp_replace(names.title, '(?<=[[:alpha:]])-(?=\d)', '', 'g'), '[/\\_-]+', ' ', 'g'),
            regexp_replace(names.title, '[/\\_-]+|\.(?!\d)|(?<!\d)\.|(?<=[[:alpha:]])(?=\d)|(?<=\d)(?=[[:alpha:]])', ' ', 'g'))), 'B')
        || setweight(to_tsvector(%(config)s, concat_ws(' ', data.keywords, categories.names)), 'C')
        || setweight(to_tsvector(%(config)s, concat_ws(' ', product.shortdescr, product.descr, product.spec)), 'D')
        || COALESCE(codes.vector, '')::tsvector AS vector
    FROM shop_product product
    CROSS JOIN LATERAL (SELECT concat_ws(' ', product.title, product.partnumber) AS title) AS names
    JOIN shop_manufacturer manufacturer ON manufacturer.id = product.manufacturer_id
    LEFT JOIN shop_productsearchdata data ON data.product_id = product.id
    LEFT JOIN categories ON categories.product_id = product.id
    LEFT JOIN unnest(%(unmixed_ids)s::int[], %(unmixed_titles)s::text[]) AS unmixed(id, title) ON unmixed.id = product.id
    LEFT JOIN unnest(%(code_ids)s::int[], %(code_vectors)s::text[]) AS codes(id, vector) ON codes.id = product.id
    WHERE product.id = ANY(%(ids)s)
)
UPDATE shop_product SET fts_vector = vectors.vector
FROM vectors
WHERE vectors.id = shop_product.id AND shop_product.fts_vector IS DISTINCT FROM vectors.vector
"""

UPDATE_DATA = """
INSERT INTO shop_productsearchdata AS data (product_id, keywords, keywords_locked, popularity, type_words)
SELECT product.id, '', false, COALESCE(orders.number, 0),
    tsvector_to_array(to_tsvector(%(config)s, regexp_replace(COALESCE(NULLIF(product.whatisit, ''), product.type_prefix),
                                                             %(preposition)s, '', 'i')))
FROM shop_product product
LEFT JOIN (
    SELECT item.product_id, count(DISTINCT item.order_id) AS number
    FROM shop_orderitem item JOIN shop_order ON shop_order.id = item.order_id
    WHERE item.product_id = ANY(%(ids)s) AND shop_order.created > %(since)s AND shop_order.status <> %(canceled)s
    GROUP BY item.product_id
) orders ON orders.product_id = product.id
WHERE product.id = ANY(%(ids)s)
ON CONFLICT (product_id) DO UPDATE SET popularity = EXCLUDED.popularity, type_words = EXCLUDED.type_words
WHERE (data.popularity, data.type_words) IS DISTINCT FROM (EXCLUDED.popularity, EXCLUDED.type_words)
"""

# Words in the products' names, not of their descriptions: those have typing errors of their own
UPDATE_WORDS = """
WITH words AS (
    SELECT word, ndoc FROM ts_stat($$
        SELECT to_tsvector('simple', concat_ws(' ', product.title, product.whatisit, product.type_prefix, product.runame, manufacturer.name))
        FROM shop_product product JOIN shop_manufacturer manufacturer ON manufacturer.id = product.manufacturer_id
        WHERE product.enabled
    $$)
    WHERE word ~ '^[[:alpha:]]{3,100}$'
    UNION ALL
    SELECT word, 0 FROM unnest(%(typed)s::text[]) AS word
), counted AS (
    SELECT word, max(ndoc) AS products FROM words GROUP BY word
), gone AS (
    DELETE FROM shop_searchword WHERE word NOT IN (SELECT word FROM counted)
)
INSERT INTO shop_searchword AS known (word, products) SELECT word, products FROM counted
ON CONFLICT (word) DO UPDATE SET products = EXCLUDED.products WHERE known.products <> EXCLUDED.products
"""


def update_index(ids=None):
    """ The index and the orders of these products, or of all of them; returns how many products it changed """
    products = Product.objects.order_by('pk')
    if ids is not None:
        products = products.filter(pk__in=ids)
    codes = {pk: codes_of(*fields) for pk, *fields in products.values_list('pk', 'code', 'article', 'partnumber')}
    ids = list(codes)
    unmixed = [(pk, ' '.join(split_words(title))) for pk, title in products.filter(title__regex=MIXED).values_list('pk', 'title')]
    params = {'config': CONFIG, 'preposition': rf"\s({'|'.join(PREPOSITIONS)})\s.*$",
              'since': timezone.now() - datetime.timedelta(days=365), 'canceled': Order.STATUS_CANCELED,
              'unmixed_ids': [pk for pk, _ in unmixed], 'unmixed_titles': [title for _, title in unmixed]}
    changed = 0
    for start in range(0, len(ids), INDEX_CHUNK):
        params['ids'] = params['code_ids'] = ids[start:start + INDEX_CHUNK]
        # as a tsvector is written: codes have letters and digits only
        params['code_vectors'] = [' '.join(f"'{CODE_MARK}{code}':1A" for code in sorted(codes[pk])) for pk in params['ids']]
        with connection.cursor() as cursor:
            cursor.execute(UPDATE_DATA, params)
            cursor.execute(UPDATE_VECTORS, params)
            changed += cursor.rowcount
    return changed


def update_words():
    """
    The words that mistyped ones are corrected to: those of the names of products on sale, and of the synonyms, the
    first spelling of each, as customers see the correction
    """
    typed = {word for words in SearchSynonym.objects.values_list('words', flat=True)
             for word in split_words(words.partition(',')[0]) if word.isalpha()}
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(UPDATE_WORDS, {'typed': sorted(typed)})


def set_keywords(product, keywords):
    """ Words that staff gave the product, which generated ones no longer replace """
    ProductSearchData.objects.update_or_create(product=product, defaults={'keywords': keywords, 'keywords_locked': True})
