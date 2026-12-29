from django.contrib.postgres.fields import ArrayField
from django.contrib.sites.models import Site
from django.db import models

from .product import Product

__all__ = [
    'ProductSearchData', 'SearchQueryStat', 'SearchSynonym', 'SearchWord'
]


class ProductSearchData(models.Model):
    """
    What the product search (shop/search.py) knows of a product besides its own columns. A table of its own, so that
    writing it never saves the product, whose receivers recount stocks and tell the marketplaces. A product without a
    row is searched all the same, as one that has never been ordered.
    """
    product = models.OneToOneField(Product, verbose_name='товар', related_name='search_data', on_delete=models.CASCADE, primary_key=True)
    keywords = models.TextField('слова для поиска', blank=True, help_text='По каким ещё словам находить товар: синонимы, '
                                'разговорные названия, назначение. Покупатели их не видят')
    # Set once staff change the words: generated ones never replace them
    keywords_locked = models.BooleanField('слова изменены вручную', default=False, editable=False)
    # Both are counted by update_index()
    popularity = models.PositiveIntegerField('заказов за год', default=0, editable=False)
    type_words = ArrayField(models.TextField(), verbose_name='основы слов типа товара без назначения', default=list, editable=False)

    class Meta:
        verbose_name = 'данные для поиска'
        verbose_name_plural = 'данные для поиска'

    def __str__(self):
        return str(self.product)


class SearchSynonym(models.Model):
    """
    Other words to look for when a customer searches for these: Postgres keeps its synonym dictionaries in files of the
    server, out of reach on a hosted database. One way only: 'машинка' finds what 'машина' does, not the other way round.
    """
    CACHE_KEY = 'search:synonyms'  # dropped by a receiver in shop/signals.py

    words = models.CharField('что ищут', max_length=255, unique=True, help_text='Слова или фразы через запятую, '
                             'первым правильное написание: джаноме, жаноме')
    meanings = models.CharField('что искать', max_length=255, help_text='Слова или фразы через запятую, подходит любая: janome')

    class Meta:
        verbose_name = 'синоним для поиска'
        verbose_name_plural = 'синонимы для поиска'
        ordering = ['words']

    def __str__(self):
        return f'{self.words} → {self.meanings}'


class SearchWord(models.Model):
    """ A word of the catalog, as written there: what a mistyped word is corrected to. Filled by update_words(). """
    word = models.CharField(max_length=100, primary_key=True)
    products = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'слово каталога'
        verbose_name_plural = 'слова каталога'

    def __str__(self):
        return self.word


class SearchQueryStat(models.Model):
    """ What customers search for on a site, without who they are. Counted by shop/search_queries.py. """
    site = models.ForeignKey(Site, verbose_name='сайт', related_name='+', on_delete=models.CASCADE)
    query = models.CharField('запрос', max_length=100)
    count = models.PositiveIntegerField('сколько раз искали', default=0)
    days = models.PositiveIntegerField('в какое число дней', default=0)
    last_day = models.DateField('последний раз')
    # as the last customer saw it
    products = models.PositiveIntegerField('найдено товаров', default=0)
    partial = models.BooleanField('только похожие', default=False, help_text='Точно подходящих товаров нет, показаны самые близкие')
    pages = models.BooleanField('найдены разделы', default=False, db_default=False, help_text='Категории, магазины или записи блога')

    class Meta:
        verbose_name = 'поисковый запрос'
        verbose_name_plural = 'поисковые запросы'
        ordering = ['-count', 'query']
        constraints = [models.UniqueConstraint(fields=['site', 'query'], name='shop_searchquerystat_site_query')]

    def __str__(self):
        return self.query
