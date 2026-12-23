from django.contrib import admin

from shop.models import SearchSynonym


@admin.register(SearchSynonym)
class SearchSynonymAdmin(admin.ModelAdmin):
    """ What customers type that the catalog calls otherwise, see shop/search.py; a change works at once """
    list_display = ['words', 'meanings']
    search_fields = ['words', 'meanings']
