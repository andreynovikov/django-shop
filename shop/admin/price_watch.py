from django.contrib import admin
from django.db.models import Count

from more_admin_filters.filters import RelatedOnlyDropdownFilter

from shop.models import PriceWatch


class WatchedProductFilter(RelatedOnlyDropdownFilter):
    """ The products that customers wait to get cheaper, each with how many do, those in the greatest demand first """
    def field_choices(self, field, request, model_admin):
        watched = model_admin.get_queryset(request).order_by().values('product', 'product__title').annotate(watches=Count('pk')) \
            .order_by('-watches', 'product__title', 'product')
        return [(row['product'], f"{row['product__title']} ({row['watches']})") for row in watched]


@admin.register(PriceWatch)
class PriceWatchAdmin(admin.ModelAdmin):
    """ What customers want cheaper: they start the watches themselves, staff can only see and delete them """
    list_display = ['product', 'site', 'customer', 'cost', 'created', 'expires']
    list_filter = [('product', WatchedProductFilter), ('site', RelatedOnlyDropdownFilter)]
    list_select_related = ['product', 'site', 'user']
    search_fields = ['product__title', 'product__code', 'product__article', 'user__phone', 'user__name']
    search_help_text = 'Название, код 1С или артикул товара, телефон или имя покупателя'
    fields = ['product', 'site', 'customer', 'cost', 'created', 'expires']
    readonly_fields = fields
    # A facet adds a column to the query for each product, and PostgreSQL takes 1664; the product filter counts them itself
    show_facets = admin.ShowFacets.NEVER

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description='покупатель', ordering='user__name')
    def customer(self, obj):
        return obj.user.related_label()
