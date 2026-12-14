from django.db.models import ImageField, Q
from django.conf import settings
from django.contrib import admin
from django.template.response import TemplateResponse
from django.urls import path

from adminsortable2.admin import SortableAdminBase, SortableInlineAdminMixin
from more_admin_filters import RelatedDropdownFilter

from shop.models import ShopUser, Store, StoreImage
from .widgets import ImageWidget
from .forms import StoreAdminForm
from .views import check_permission

SHOP_INFO = getattr(settings, 'SHOP_INFO', {})


class StoreImageInline(SortableInlineAdminMixin, admin.TabularInline):
    model = StoreImage
    exclude = ('image_width', 'image_height')
    formfield_overrides = {
        ImageField: {
            'widget': ImageWidget
        }
    }
    extra = 2


@admin.register(Store)
class StoreAdmin(SortableAdminBase, admin.ModelAdmin):
    list_display = ['city', 'address', 'name', 'site', 'supplier', 'enabled', 'latitude', 'longitude']
    list_display_links = ['address', 'name']
    list_filter = [('city', RelatedDropdownFilter), ('site', RelatedDropdownFilter), 'enabled', 'publish', 'marketplace', 'lottery']
    search_fields = ['name', 'address', 'address2', 'city__name', 'site__domain']
    ordering = ['city', 'address']
    form = StoreAdminForm
    inlines = [StoreImageInline]
    autocomplete_fields = ['supplier']
    filter_horizontal = ['assistants']

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == 'assistants':
            # Holders of the role, not every customer, and those already chosen, who would be dropped on save once
            # they lose it
            holders = Q(user_permissions__codename='store_assistant') | Q(groups__permissions__codename='store_assistant')
            object_id = str(request.resolver_match.kwargs.get('object_id', '')) if request.resolver_match else ''
            if object_id.isascii() and object_id.isdigit():
                holders |= Q(assisted_stores__pk=object_id)
            kwargs['queryset'] = ShopUser.objects.filter(
                pk__in=ShopUser.objects.filter(holders).values('pk')).order_by('name', 'phone')
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def view_on_site(self, obj):
        prefix = SHOP_INFO.get('url_prefix', '')
        return f'{prefix}/stores/{obj.id}/'

    def get_urls(self):
        urls = super().get_urls()
        my_urls = [
            path('yandexmapfeed/', self.admin_site.admin_view(self.yandex_map_feed_view), name='%s_%s_yandexmapfeed' % (self.model._meta.app_label, self.model._meta.model_name))
        ]
        return my_urls + urls

    def yandex_map_feed_view(self, request):
        check_permission(self, request)
        stores = Store.objects.filter(enabled=True, publish=True).select_related('city__country').prefetch_related('images')
        context = {
            'stores': stores,
            # the storefront's pages of the stores, as view_on_site() gives them
            'url_prefix': SHOP_INFO.get('url_prefix', ''),
            'cl': self,
            **self.admin_site.each_context(request)
        }
        return TemplateResponse(request, 'admin/shop/store/yandex_map_feed.xml', context, content_type='text/xml')
