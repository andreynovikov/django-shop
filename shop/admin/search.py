from urllib.parse import urlencode

from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from shop.models import SearchQueryStat, SearchSynonym
from shop.models.order import has_storefront


@admin.register(SearchSynonym)
class SearchSynonymAdmin(admin.ModelAdmin):
    """ What customers type that the catalog calls otherwise, see shop/search.py; a change works at once """
    list_display = ['words', 'meanings']
    search_fields = ['words', 'meanings']


class FoundFilter(admin.SimpleListFilter):
    title = 'найдено'
    parameter_name = 'found'

    RESULTS = {
        'nothing': ('ничего', {'products': 0, 'pages': False}),
        'pages': ('только разделы, магазины или блог', {'products': 0, 'pages': True}),
        'closest': ('только похожие товары', {'products__gt': 0, 'partial': True}),
        'exact': ('то, что искали', {'products__gt': 0, 'partial': False}),
    }

    def lookups(self, request, model_admin):
        return [(value, title) for value, (title, _) in self.RESULTS.items()]

    def queryset(self, request, queryset):
        if self.value() in self.RESULTS:
            return queryset.filter(**self.RESULTS[self.value()][1])
        return queryset


class CatalogSiteFilter(admin.RelatedFieldListFilter):
    """ The sites with a catalog to search in, not those that only orders belong to, as the marketplaces' """
    def field_choices(self, field, request, model_admin):
        return field.get_choices(include_blank=False, limit_choices_to={'profile__root_category__isnull': False},
                                 ordering=self.field_admin_ordering(field, request, model_admin))


@admin.register(SearchQueryStat)
class SearchQueryStatAdmin(admin.ModelAdmin):
    """
    What customers search for, see shop/search_queries.py: a query that finds nothing is something the shop lacks, or
    calls otherwise, which a synonym mends. One that finds a category, a store or a blog entry has its answer. What it
    finds is as of its last search, saved the night after.
    """
    list_display = ['query', 'count', 'days', 'last_day', 'found', 'site', 'actions_with_query']
    list_display_links = None
    list_filter = [FoundFilter, ('site', CatalogSiteFilter), 'last_day']
    list_select_related = ['site__profile']
    search_fields = ['query']
    search_help_text = 'Сегодняшние запросы появятся здесь завтра: они добавляются ночью, когда день закончится'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description='найдено', ordering='products')
    def found(self, obj):
        if not obj.products:
            if obj.pages:
                return 'только разделы'
            return format_html('<span style="color: var(--error-fg)">{}</span>', 'ничего')
        return f'{obj.products}, только похожие' if obj.partial else obj.products

    @admin.display(description='')
    def actions_with_query(self, obj):
        synonym = reverse('admin:shop_searchsynonym_add') + '?' + urlencode({'words': obj.query})
        links = format_html('<a href="{}">добавить синоним</a>', synonym)
        if has_storefront(obj.site):
            links += format_html(' · <a href="https://{}/search/?{}" target="_blank">искать на сайте</a>', obj.site.domain, urlencode({'text': obj.query}))
        return links
