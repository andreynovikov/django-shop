import logging
import os

from collections import defaultdict

from urllib.parse import quote

from django.forms import TextInput
from django.db import transaction
from django.db.models import PositiveSmallIntegerField, PositiveIntegerField, \
    DecimalField, FloatField, ImageField, Prefetch, Q
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.admin.views.main import ChangeList
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.contrib.sites.models import Site
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse, HttpResponse
from django.template.response import TemplateResponse
from django.urls import path
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from adminsortable2.admin import SortableInlineAdminMixin, SortableAdminBase
from django_better_admin_arrayfield.admin.mixins import DynamicArrayMixin
from more_admin_filters import DropdownFilter, RelatedDropdownFilter, SimpleDropdownFilter
from reviews.admin import ReviewAdmin, ReviewAdminForm, REVIEW_ADMIN_LINK_SYMBOL

from import_export import resources
from import_export.admin import ImportExportMixin


from shop.models import Category, Product, ProductImage, ProductPrice, ProductRelation, ProductSearchData, ProductSet, ProductKind, \
    ProductReview, Stock, Integration, ProductIntegration, Order, ImportRun
from shop.revalidation import product_tag, revalidate_products
from shop.tasks.workflow import post_update_product
from .forms import ProductImportForm, ProductConfirmImportForm, ProductExportForm, \
    ProductAdminForm, ProductListAdminForm, ProductKindForm, IntegrationInlineForm, \
    ProductCloneForm, OneSImportForm, StockCorrectionFormSet, NewStockForm, ProductIntegrationsForm, ProductSetFormSet
from .decorators import admin_changelist_link
from .views import STOCK_PREFETCH, action_selection, check_permission, filter_number, join_html, permitted_object, \
    product_stock_view
from .widgets import ImageWidget

SHOP_INFO = getattr(settings, 'SHOP_INFO', {})

logger = logging.getLogger(__name__)


@admin.register(ProductRelation)
class ProductRelationAdmin(admin.ModelAdmin):
    # Methods rather than 'parent_product__title' in list_display, which would give both columns the same header
    @admin.display(description='товар', ordering='parent_product')
    def parent_product_link(self, obj):
        return obj.parent_product.title

    @admin.display(description='связанный товар', ordering='child_product')
    def child_product_link(self, obj):
        return obj.child_product.title

    list_display = ['parent_product_link', 'child_product_link', 'kind']
    list_select_related = ['parent_product', 'child_product']
    list_display_links = ['parent_product_link', 'child_product_link']
    list_filter = ['kind']
    search_fields = ['parent_product__title', 'parent_product__code', 'parent_product__article', 'parent_product__partnumber',
                     'child_product__title', 'child_product__code', 'child_product__article', 'child_product__partnumber']
    autocomplete_fields = ('parent_product', 'child_product')


class ProductImageInline(SortableInlineAdminMixin, admin.TabularInline):
    model = ProductImage
    extra = 0
    formfield_overrides = {
        ImageField: {
            'widget': ImageWidget
        }
    }
    verbose_name = "дополнительное изображение"
    verbose_name_plural = "дополнительные изображения"


class ProductPriceInline(admin.TabularInline):
    model = ProductPrice
    fields = ['site', 'cur_price', 'price', 'pct_discount', 'val_discount']
    readonly_fields = ['price']
    ordering = ['site__name']
    extra = 0
    formfield_overrides = {
        PositiveSmallIntegerField: {'widget': TextInput(attrs={'style': 'width: 4em'})},
        DecimalField: {'widget': TextInput(attrs={'style': 'width: 8em'})},
    }
    verbose_name = "цена на сайте"
    verbose_name_plural = "цены на сайтах"


class IntegrationInline(admin.TabularInline):
    model = Integration.products.through
    form = IntegrationInlineForm
    fields = ['integration', 'price', 'notify_stock']
    ordering = ['integration__name']
    extra = 0
    verbose_name = "внешняя интеграция"
    verbose_name_plural = "внешние интеграции"


class ProductSetInline(admin.TabularInline):
    model = ProductSet
    formset = ProductSetFormSet
    fk_name = 'declaration'
    ordering = ('constituent__title',)
    autocomplete_fields = ('constituent',)
    extra = 0
    verbose_name = "составляющая"
    verbose_name_plural = "составляющие"


class ProductRelationInline(admin.TabularInline):
    model = ProductRelation
    fk_name = 'parent_product'
    ordering = ('kind',)
    autocomplete_fields = ('child_product',)
    extra = 0
    verbose_name = "связанный товар"
    verbose_name_plural = "связанные товары"
    classes = ['collapse']


class ProductResource(resources.ModelResource):
    def __init__(self, **kwargs):
        super().__init__()
        self.id_field = kwargs.get('id_field', 'id')
        self.product_fields = kwargs.get('product_fields')

    def get_import_id_fields(self):
        return (self.id_field,)

    def get_instance(self, instance_loader, row):
        # article, partnumber and gtin may be blank: a row without a value would match a product whose field is blank
        field = self.fields[self.id_field]
        if self.id_field != 'id' and field.column_name in row and not field.clean(row):
            raise ValueError(f'В строке нет значения поля {self.id_field}, по которому ищутся товары')
        return super().get_instance(instance_loader, row)

    def export(self, queryset=None, **kwargs):
        kwargs.update(export_fields=self.product_fields)
        return super().export(queryset, **kwargs)

    def after_save_instance(self, instance, row, **kwargs):
        super().after_save_instance(instance, row, **kwargs)
        # sent once the import commits, a dry run rolls it back
        revalidate_products([instance.pk])

    class Meta:
        model = Product
        exclude = ('categories', 'stock', 'num', 'sales_actions', 'related', 'constituents', 'images', 'fts_vector')


class IntegrationsFilter(SimpleDropdownFilter):
    title = _('интеграции')
    parameter_name = 'integration'

    def lookups(self, request, model_admin):
        return [(integration.pk, integration.name) for integration in Integration.objects.select_related('target_site')]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(integration__exact=filter_number(self.value()))
        else:
            return queryset


class InStockFilter(admin.SimpleListFilter):
    """ Products by the stock the list shows, as the API's instock filter finds them """
    title = 'наличие'
    parameter_name = 'instock'

    def lookups(self, request, model_admin):
        return (
            ('1', 'в наличии'),
            ('0', 'нет в наличии'),
        )

    def queryset(self, request, queryset):
        if self.value() not in ('0', '1'):
            return queryset
        # those whose stock is reset are counted first, or they would be in neither
        Product.count_reset_stocks(queryset)
        return queryset.filter(num__gt=0) if self.value() == '1' else queryset.filter(num=0)


class CategoryDropdownFilter(RelatedDropdownFilter):
    """ Categories by their full paths, which tell those of the same name apart """
    def field_choices(self, field, request, model_admin):
        paths = Category.paths()
        ordering = self.field_admin_ordering(field, request, model_admin)
        if ordering:
            ids = Category._default_manager.order_by(*ordering).values_list('pk', flat=True)
            return [(pk, paths[pk]) for pk in ids]
        return list(paths.items())


class OzonLinkFilter(admin.SimpleListFilter):
    title = 'ссылка Озон'
    parameter_name = 'ozon_link'

    def lookups(self, request, model_admin):
        return (
            ('blank', 'нет'),
            ('not_blank', 'есть'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'blank':
            return queryset.filter(ozon_link='')
        if self.value() == 'not_blank':
            return queryset.exclude(ozon_link='')
        return queryset


class WBLinkFilter(admin.SimpleListFilter):
    title = 'ссылка WB'
    parameter_name = 'wb_link'

    def lookups(self, request, model_admin):
        return (
            ('blank', 'нет'),
            ('not_blank', 'есть'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'blank':
            return queryset.filter(wb_link='')
        if self.value() == 'not_blank':
            return queryset.exclude(wb_link='')
        return queryset


class ProductChangeList(ChangeList):
    """
    The list of products. What its stock column and the form of each row read is prefetched for the page shown,
    not in get_queryset(), whose products the export also reads.
    """
    def get_results(self, request):
        super().get_results(request)
        self.result_list = self.result_list.prefetch_related(
            *STOCK_PREFETCH, Prefetch('integrations', queryset=Integration.objects.only('id')))


# The columns of the stock correction page that its links sort by
STOCK_CORRECTION_SORT = ('product__id', 'product__article', 'product__partnumber', 'product__title', 'quantity',
                         'correction', 'reason', 'supplier__name')


@admin.register(Product)
class ProductAdmin(ImportExportMixin, SortableAdminBase, admin.ModelAdmin, DynamicArrayMixin):
    @admin.display(description='Ид/1С/PN', ordering='code')
    def product_codes(self, obj):
        return join_html([obj.code or '--', obj.article or '--', obj.partnumber or '--'], '<br/>')

    @admin.display(description='цена', ordering='price')
    def combined_price(self, obj):
        result = format_html('{}&nbsp;руб', obj.price)
        if obj.forbid_price_import:
            result += mark_safe('&nbsp;<span style="color: var(--error-fg)">&#10004;</span>')
        # the currency's code is its key: rouble prices don't load it
        if obj.cur_code_id != 643:
            result += format_html('<br/>{}&nbsp;{}', obj.cur_price, obj.cur_code)
        return result

    @admin.display(description='скидка')
    def combined_discount(self, obj):
        def color(discount):
            return 'var(--body-fg)' if discount > 0 else 'var(--sw-quiet-fg)'
        return format_html('<span style="color: {}">{}&nbsp;руб</span><br/><span style="color: {}">{}%</span>',
                           color(obj.val_discount), obj.val_discount, color(obj.pct_discount), obj.pct_discount)

    @admin.display(description='склад')
    def product_stock(self, obj):
        return product_stock_view(obj)

    @admin_changelist_link(None, 'з', model=Order, query_string=lambda p: 'item__product__pk={}'.format(p.pk))
    def orders_link(self, orders):
        return '<i class="ti ti-basket"></i>'

    @admin.display(description='о')
    def product_link(self, obj):
        return format_html('<a href="{}" target="_blank"><i class="ti ti-external-link"></i></a>', self.view_on_site(obj))

    # An empty column: the list renders ProductListAdminForm's integrations field in it, which every row's form has
    @admin.display(description='внешние интеграции')
    def integrations(self, obj):
        pass

    # The form's field of this name, for those who only view products
    @admin.display(description=ProductSearchData._meta.get_field('keywords').verbose_name)
    def search_keywords(self, obj):
        return ProductSearchData.objects.filter(product=obj.pk).values_list('keywords', flat=True).first()

    form = ProductAdminForm
    # change_list_template = 'admin/shop/product/change_list.html'
    import_export_change_list_template = 'admin/shop/product/change_list.html'
    resource_classes = [ProductResource]
    import_form_class = ProductImportForm
    confirm_form_class = ProductConfirmImportForm
    export_form_class = ProductExportForm
    list_display = ['product_codes', 'title', 'combined_price', 'combined_discount', 'enabled', 'show_on_sw',
                    'integrations', 'product_stock', 'orders_link', 'product_link']
    list_display_links = ['title']
    list_editable = ['enabled', 'show_on_sw']
    list_filter = ['enabled', InStockFilter, 'preorder', 'show_on_sw', OzonLinkFilter, WBLinkFilter, IntegrationsFilter,
                   'isnew', 'recomended',
                   'forbid_price_import', 'cur_code', ('pct_discount', DropdownFilter), ('val_discount', DropdownFilter),
                   ('categories', CategoryDropdownFilter), ('manufacturer', RelatedDropdownFilter)]
    list_per_page = 50
    actions = ['add_integrations_action', 'remove_integrations_action']
    list_select_related = ['cur_code']
    search_fields = ['code', 'article', 'partnumber', 'title', 'gtin', 'gtins']
    search_help_text = 'Ид, код 1С, PN, название или GTIN товара'
    readonly_fields = ['price', 'ws_price', 'sp_price']
    ordering = ('-id',)
    save_on_top = True
    inlines = (ProductImageInline, ProductPriceInline, ProductSetInline, ProductRelationInline, IntegrationInline)
    show_facets = admin.ShowFacets.NEVER
    filter_vertical = ('categories',)
    autocomplete_fields = ('manufacturer',)
    formfield_overrides = {
        PositiveSmallIntegerField: {'widget': TextInput(attrs={'style': 'width: 4em'})},
        PositiveIntegerField: {'widget': TextInput(attrs={'style': 'width: 8em'})},
        DecimalField: {'widget': TextInput(attrs={'style': 'width: 8em'})},
        FloatField: {'widget': TextInput(attrs={'style': 'width: 4em'})},
    }
    fieldsets = (
        ('Основное', {
            'classes': ('collapse',),
            'fields': (('code', 'article'), ('partnumber', 'tnved'), 'title', 'runame', 'whatis', 'whatisit', 'type_prefix', 'kind', 'categories',
                       'manufacturer', ('gtin', 'gtins'), ('country', 'developer_country'), 'variations', 'search_keywords', 'certificate', 'spec', 'shortdescr',
                       'seodescr', 'yandexdescr', 'descr', 'manuals', 'state', 'complect', 'dealertxt')
        }),
        ('Деньги', {
            'classes': ('collapse',),
            'fields': (('cur_price', 'cur_code', 'price'), ('pct_discount', 'val_discount', 'max_discount', 'max_val_discount'),
                       ('ws_cur_price', 'ws_cur_code', 'ws_price'), 'ws_pack_only', ('ws_pct_discount', 'ws_max_discount'),
                       ('sp_cur_price', 'sp_cur_code', 'sp_price'), 'consultant_delivery_price',
                       ('forbid_price_import', 'forbid_ws_price_import'))
        }),
        ('Маркетинг', {
            'classes': ('collapse',),
            'fields': (('enabled', 'show_on_sw', 'firstpage'), ('preorder', 'isnew', 'recomended', 'gift'), 'credit_allowed', 'deshevle',
                       'sales_notes', 'present', 'delivery', 'sales_actions')
        }),
        ('Размеры', {
            'classes': ('collapse',),
            'fields': (('measure', 'pack_factor'), ('weight', 'prom_weight'), ('length', 'width', 'height'))
        }),
        ('Вязальные машины', {
            'classes': ('collapse',),
            'fields': ('km_class', 'km_needles', 'km_font', 'km_prog', 'km_rapport')
        }),
        ('Швейные машины', {
            'classes': ('collapse',),
            'fields': ('stitches', 'fabric_verylite', 'fabric_lite', 'fabric_medium', 'fabric_hard', 'fabric_veryhard', 'fabric_stretch',
                       'fabric_leather', 'sm_shuttletype', 'sm_stitchwidth', 'sm_stitchlenght', 'sm_stitchquantity', 'sm_buttonhole', 'sm_dualtransporter',
                       'sm_platformlenght', 'sm_freearm', 'ov_freearm', 'sm_feedwidth', 'sm_footheight', 'sm_constant', 'sm_speedcontrol', 'sm_needleupdown',
                       'sm_threader',
                       'sm_spool',
                       'sm_presscontrol',
                       'sm_power',
                       'sm_light',
                       'sm_organizer',
                       'sm_autostop',
                       'sm_ruler',
                       'sm_wastebin',
                       'sm_cover',
                       'sm_startstop',
                       'sm_kneelift',
                       'sm_display',
                       'sm_advisor',
                       'sm_memory',
                       'sm_mirror',
                       'sm_fix',
                       'sm_alphabet',
                       'sm_diffeed',
                       'sm_easythreading',
                       'sm_needles',
                       'sm_software',
                       'sm_autocutter',
                       'sm_maxi',
                       'sm_autobuttonhole_bool',
                       'sm_threader_bool',
                       'sm_dualtransporter_bool',
                       'sm_alphabet_bool',
                       'sm_maxi_bool',
                       'sm_patterncreation_bool',
                       'sm_advisor_bool',
                       'sw_datalink',
                       'sw_hoopsize')
        }),
        ('Гарантия', {
            'classes': ('collapse',),
            'fields': ('warranty', 'extended_warranty', 'manufacturer_warranty', 'comment_warranty', 'service_life')
        }),
        ('Остальное', {
            'classes': ('collapse',),
            'fields': (
                'video_url',
                'comment_packer',
                'order',
                'swcode',
                'coupon',
                'not_for_sale',
                'absent',
                'suspend',
                'opinion',
                'allow_reviews',
                ('bid', 'cbid'),
            )
        }),
        ('Промышленные машины', {
            'classes': ('collapse',),
            'fields': (
                'prom_transporter_type',
                'prom_shuttle_type',
                'prom_speed',
                'prom_needle_type',
                'prom_stitch_lenght',
                'prom_foot_lift',
                'prom_fabric_type',
                'prom_oil_type',
                'prom_cutting',
                'prom_threads_num',
                'prom_power',
                'prom_bhlenght',
                'prom_overstitch_lenght',
                'prom_overstitch_width',
                'prom_stitch_width',
                'prom_needle_width',
                'prom_needle_num',
                'prom_platform_type',
                'prom_button_diaouter',
                'prom_button_diainner',
                'prom_needle_height',
                'prom_stitch_type',
                'prom_autothread'
            )
        }),
        ('Комплект', {
            'classes': ('collapse',),
            'fields': ('recalculate_price', 'hide_contents')
        }),
        ('Изображения товара', {
            'classes': ('collapse',),
            'fields': ('image', 'big_image')
        }),
        ('Интеграции', {
            'classes': ('collapse',),
            'fields': ('ozon_link', 'wb_link')
        }),
    )

    """
    def get_formsets_with_inlines(self, request, obj=None):
        for inline in self.get_inline_instances(request, obj):
            if request.user.is_superuser or not request.user.has_perm('shop.change_order_spb'):
                yield inline.get_formset(request, obj), inline
    """

    def get_search_results(self, request, queryset, search_term):
        found, use_distinct = super().get_search_results(request, queryset, search_term)
        if search_term:
            # within the queryset given, which the list has filtered and autocomplete limited
            found |= queryset.filter(gtins__contains=[search_term])
        return found, use_distinct

    def view_on_site(self, obj):
        prefix = SHOP_INFO.get('url_prefix', '')
        return f'{prefix}/products/{quote(obj.code)}/'

    def get_changelist(self, request, **kwargs):
        return ProductChangeList

    def get_changelist_form(self, request, **kwargs):
        # The integrations to check in each row, read once for the page rather than by the form of each row
        choices = list(ProductListAdminForm.base_fields['integrations'].choices)

        class ProductListForm(ProductListAdminForm):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.fields['integrations'].choices = choices

        return ProductListForm

    @admin.action(description='Добавить в интеграции', permissions=['change'])
    def add_integrations_action(self, request, queryset):
        """ A dialog with the integrations of the list's checkboxes, which puts the selected products in those checked """
        return self.integrations_dialog(request, queryset, 'add_integrations_action', 'Добавить в интеграции', 'Добавить',
                                        self.add_integrations, 'Добавлено в интеграции')

    @admin.action(description='Убрать из интеграций', permissions=['change'])
    def remove_integrations_action(self, request, queryset):
        """ The same dialog, which takes the selected products out of the integrations checked """
        return self.integrations_dialog(request, queryset, 'remove_integrations_action', 'Убрать из интеграций', 'Убрать',
                                        self.remove_integrations, 'Убрано из интеграций')

    def integrations_dialog(self, request, queryset, action, title, action_title, apply, done):
        """
        The dialog of an action on the selected products with the integrations of the list's checkboxes. Its button
        has apply(request, products, integrations) change the products, which returns how many it changed.
        """
        form = ProductIntegrationsForm(request.POST if 'apply' in request.POST else None)
        if form.is_valid():
            integrations = form.cleaned_data['integrations']
            count = apply(request, queryset, integrations)
            names = ', '.join(integration.name for integration in integrations)
            self.message_user(request, f'{done} ({names}) товаров: {count}.', messages.SUCCESS)
            return None  # back to the list
        return TemplateResponse(request, 'admin/shop/custom_action_form.html', {
            **self.admin_site.each_context(request),
            'cl': self,
            'opts': self.model._meta,
            'form': form,
            'title': f'{title} товаров: {queryset.count()}',
            'action_title': action_title,
            'action': action,
            'action_name': 'apply',
            **action_selection(request, queryset),
        })

    def add_integrations(self, request, products, integrations):
        """
        Puts the products in the integrations they aren't in yet at price 0, as the list's checkboxes do, logs that
        and resets their stock: as the save of a row does, so that the marketplaces' receivers mark the stock to send.
        Returns how many products were added to any of them.
        """
        ids = set(products.values_list('pk', flat=True))
        linked = set(ProductIntegration.objects.filter(product__in=ids, integration__in=integrations).values_list('product', 'integration'))
        added = defaultdict(list)  # product id: the integrations it was added to
        with transaction.atomic():
            for integration in integrations:
                new = [pk for pk in ids if (pk, integration.pk) not in linked]
                if new:
                    # from the integration's side, a single change of the relation for all the products
                    integration.products.add(*new, through_defaults={'price': 0})
                    for pk in new:
                        added[pk].append(integration)
            self.log_integration_changes(request, 'added', added)
        # after the commit: saving the stock gives up a product whose row is locked, which would abort a transaction
        for product in Product.objects.filter(pk__in=added).only('num'):
            product.save_stock(-1)
        return len(added)

    def remove_integrations(self, request, products, integrations):
        """
        Takes the products out of the integrations they are in, with their prices there, and logs that; Wildberries'
        receiver zeroes their stock there. Returns how many products were taken out of any of them.
        """
        linked = defaultdict(list)  # integration id: the products in it
        links = ProductIntegration.objects.filter(product__in=products.values('pk'), integration__in=integrations)
        for integration_id, product_id in links.values_list('integration', 'product'):
            linked[integration_id].append(product_id)
        removed = defaultdict(list)  # product id: the integrations it was taken out of
        with transaction.atomic():
            for integration in integrations:
                pks = linked.get(integration.pk)
                if pks:
                    integration.products.remove(*pks)
                    for pk in pks:
                        removed[pk].append(integration)
            self.log_integration_changes(request, 'deleted', removed)
        return len(removed)

    def log_integration_changes(self, request, kind, changes):
        """ Logs {product id: integrations} that the products were 'added' to or 'deleted' from, once for each change """
        by_change = defaultdict(list)
        for pk, product_integrations in changes.items():
            by_change[tuple(product_integrations)].append(pk)
        for product_integrations, pks in by_change.items():
            LogEntry.objects.log_actions(request.user.pk, Product.objects.filter(pk__in=pks).only('title'), CHANGE, [
                {kind: {'name': IntegrationInline.verbose_name, 'object': str(integration)}} for integration in product_integrations])

    def get_confirm_form_initial(self, request, import_form):
        initial = super().get_confirm_form_initial(request, import_form)
        if import_form is not None:
            initial['id_field'] = import_form.cleaned_data['id_field']
        return initial

    def get_import_resource_kwargs(self, request, **kwargs):
        """
        The field chosen in the import form, and carried by the confirmation, to match the file's rows to products.
        When the import page opens, the form is unbound and has no cleaned_data: the page lists the fields of a
        resource matching by id.
        """
        kwargs = super().get_import_resource_kwargs(request, **kwargs)
        id_field = getattr(kwargs.get('form'), 'cleaned_data', {}).get('id_field')
        if id_field:
            kwargs['id_field'] = id_field
        return kwargs

    def get_export_resource_kwargs(self, request, *args, **kwargs):
        export_form = kwargs.get('export_form')
        if export_form:
            kwargs.update(product_fields=export_form.cleaned_data['product_fields'])
        return kwargs

    def save_model(self, request, obj, form, change):
        before = Product.objects.filter(pk=obj.pk).values('code', 'firstpage').first() if change else None
        # Mark cached stock for recount.
        obj.num = -1
        if change:
            # What the staff member changed, with the prices in roubles save() works out: what the 1C import wrote
            # meanwhile stays, see ProductAdminForm
            obj.save(update_fields={*form.changed_model_fields(), 'num', *Product.CONVERTED_FIELDS})
        else:
            super().save_model(request, obj, form, change)
        if isinstance(form, ProductAdminForm):  # not a row of the list
            form.save_search_keywords(obj)
        # Rebuild the search vector after commit so the worker sees the saved product.
        post_update_product.delay_on_commit(obj.pk, 'admin')
        # Revalidation runs after save_related() updates site assignments. Include pages that used to show the product.
        tags = set()
        if before is not None and before['code'] != obj.code:
            tags.add(product_tag(before['code']))
        if before is not None and before['firstpage']:
            tags.add('firstpage')
        revalidate_products([obj.pk], tags=tags)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance
        # The product is on the sites whose catalogs have its categories: the root of each category's tree is a
        # site's root category. A tree that is no site's catalog puts it on none.
        trees = {category.tree_id for category in obj.categories.all()}
        obj.sites.set(Site.objects.filter(profile__root_category__tree_id__in=trees, profile__root_category__parent__isnull=True))

    def get_urls(self):
        urls = super().get_urls()
        info = self.get_model_info()
        my_urls = [
            path('<int:id>/stock/', self.admin_site.admin_view(self.stock_view), name='%s_%s_stock' % info),
            path('<int:id>/clone/', self.admin_site.admin_view(self.clone_form), name='%s_%s_clone' % info),
            path('stock/correction/', self.admin_site.admin_view(self.stock_correction_view), name='%s_%s_stock_correction' % info),
            path('import1c/', self.admin_site.admin_view(self.import_1c_view), name='%s_%s_import_1c' % info),
            path('import1c/status/', self.admin_site.admin_view(self.import_1c_status_view), name='%s_%s_import_1c_status' % info),
        ]
        return my_urls + urls

    def stock_view(self, request, id):
        """
        The product's stock at each supplier, a popup of its page and of orders. Staff who may change stock correct
        it here, and add a supplier with a correction, but not while the 1C import runs: it replaces the stock
        table, keeping the corrections that were there when it started. The quantities are the import's.
        """
        product = permitted_object(self, request, id)
        rows = {stock.supplier_id: stock for stock in product.stock_items.select_related('supplier').order_by('supplier__order', 'supplier__code')}
        can_change = self.has_change_permission(request, product) and request.user.has_perm('shop.change_stock')
        can_add = can_change and request.user.has_perm('shop.add_stock')
        running = ImportRun.running() is not None

        def stock_of(form):
            """ The row's stock as it is now, by the supplier the form has """
            try:
                return rows.get(int(form['supplier'].value()))
            except (TypeError, ValueError):
                return None

        if request.method == 'POST':
            if not can_change:
                raise PermissionDenied
            formset = StockCorrectionFormSet(request.POST, prefix='stock')
            new = NewStockForm(request.POST, product=product, prefix='new') if can_add else None
            if running:
                messages.error(request, 'Коррекция невозможна во время импорта склада, попробуйте позже.')
            elif formset.is_valid() and (new is None or new.is_valid()):
                missing = [form for form in formset if form.cleaned_data['supplier'] not in rows]
                for form in missing:  # gone since the page opened, which only an import does
                    form.add_error(None, 'Запаса у этого поставщика больше нет, откройте страницу заново.')
                if not missing:
                    self.save_stock_corrections(request, product, rows, formset, new)
                    return HttpResponseRedirect(request.get_full_path())
        else:
            formset = StockCorrectionFormSet(prefix='stock', initial=[
                {'supplier': stock.supplier_id, 'correction': stock.correction, 'reason': stock.reason} for stock in rows.values()])
            new = NewStockForm(product=product, prefix='new') if can_add else None
        context = {
            **self.admin_site.each_context(request),  # first, as its is_popup is always False
            'title': f'Запасы {product}',
            'product': product,
            # each row's stock as it is now and its form, a posted one by the supplier it posted
            'rows': [(stock_of(form), form) for form in formset],
            'formset': formset,
            'new': new,
            'can_change': can_change,
            'running': running,
            'cl': self,
            'is_popup': request.GET.get('_popup', 0),
        }
        return TemplateResponse(request, 'admin/shop/product/stock.html', context)

    def save_stock_corrections(self, request, product, rows, formset, new):
        """ Saves the corrections that differ from the stored ones and the new supplier's, then has the stock recounted """
        changes = []
        with transaction.atomic():
            for form in formset:
                stock = rows[form.cleaned_data['supplier']]
                changed = {field: form.cleaned_data[field] for field in ('correction', 'reason') if form.cleaned_data[field] != getattr(stock, field)}
                if changed:
                    Stock.objects.filter(pk=stock.pk).update(**changed)
                    changes.append({'changed': {'name': Stock._meta.verbose_name, 'object': stock.supplier.code,
                                                'fields': [Stock._meta.get_field(field).verbose_name for field in changed]}})
            if new is not None and new.cleaned_data['supplier'] is not None:
                supplier = new.cleaned_data['supplier']
                Stock.objects.update_or_create(product=product, supplier=supplier, defaults={
                    'correction': new.cleaned_data['correction'], 'reason': new.cleaned_data['reason']})
                changes.append({'added': {'name': Stock._meta.verbose_name, 'object': supplier.code}})
            if changes:
                product.num = -1  # counted again, and the marketplaces sent the new stock
                product.save(update_fields=['num'])
                self.log_change(request, product, changes)
        if changes:
            revalidate_products([product.pk])
            messages.success(request, 'Коррекция сохранена.')

    def stock_correction_view(self, request):
        check_permission(self, request)
        sort = request.GET.get('o')
        if sort not in STOCK_CORRECTION_SORT:
            sort = 'product__title'
        stock = Stock.objects.filter(~Q(correction=0)).select_related('product', 'supplier').order_by(sort, 'pk')
        context = {
            'title': 'Коррекция склада',
            'stock': stock,
            'o': sort,
            'cl': self,
            **self.admin_site.each_context(request)
        }
        return TemplateResponse(request, 'admin/shop/product/stock_correction.html', context)

    @staticmethod
    def clone_product(product, code):
        """ Makes the product a copy of itself under the code, with its relations and the images it has """
        # remember relations
        old_kind = product.kind.all()
        old_categories = product.categories.all()
        old_sales_actions = product.sales_actions.all()
        # with what their rows tell, which set() would give the defaults of: the kind of a relation, a part's quantity
        # and discount
        old_relations = list(ProductRelation.objects.filter(parent_product=product).values_list('child_product', 'kind'))
        old_parts = list(ProductSet.objects.filter(declaration=product).values_list('constituent', 'quantity', 'discount'))
        old_image = product.image
        old_big_image = product.big_image
        old_images = list(product.images.all())
        # clone object
        product.image = None
        product.big_image = None
        product.pk = None
        product._state.adding = True
        product.code = code
        product.save()
        product.kind.set(old_kind)
        product.categories.set(old_categories)
        product.sales_actions.set(old_sales_actions)
        ProductRelation.objects.bulk_create(ProductRelation(parent_product=product, child_product_id=child, kind=kind)
                                            for child, kind in old_relations)
        ProductSet.objects.bulk_create(ProductSet(declaration=product, constituent_id=part, quantity=quantity, discount=discount)
                                       for part, quantity, discount in old_parts)
        if product.recalculate_price:  # a set priced from its parts, which bulk_create() adds without their receivers
            product.save(update_fields=Product.CONVERTED_FIELDS)
        # copy the images there are: a field may be empty, or name a file that is gone
        for field, old in (('image', old_image), ('big_image', old_big_image)):
            if old and old.storage.exists(old.name):
                getattr(product, field).save(os.path.basename(old.name), old)
        for image in old_images:
            if image.image and image.image.storage.exists(image.image.name):
                product_image = ProductImage(product=product, order=image.order)
                product_image.image.save(os.path.basename(image.image.name), image.image)
                product_image.save()
        return product

    def clone_form(self, request, id):
        product = permitted_object(self, request, id)
        if not self.has_add_permission(request):
            raise PermissionDenied
        messages = None
        if request.method != 'POST':
            form = ProductCloneForm()
            is_popup = request.GET.get('_popup', 0)
        else:
            form = ProductCloneForm(request.POST)
            is_popup = request.POST.get('_popup', 0)
            if form.is_valid():
                try:
                    product_code = form.cleaned_data['product_code']
                    other_product = Product.objects.filter(code=product_code).first()
                    if other_product:
                        form.add_error('product_code', "Товар с таким кодом уже существует")
                    else:
                        # The copy is whole or not made at all. Image files it saved before a failure stay, for
                        # cleanup_product_images to delete.
                        with transaction.atomic():
                            self.clone_product(product, product_code)

                        return HttpResponse('<!DOCTYPE html><html><head><title></title></head><body>'
                                            '<script type="text/javascript">opener.dismissPopupAndReload(window);</script>'
                                            '</body></html>')
                except Exception as e:
                    form.errors['__all__'] = form.error_class([str(e)])

        context = self.admin_site.each_context(request)
        context['cl'] = self
        context['opts'] = self.model._meta
        context['form'] = form
        context['is_popup'] = is_popup
        context['messages'] = messages
        context['title'] = "Укажите новый код товара"
        context['action_title'] = "Клонировать"

        return TemplateResponse(request, 'admin/shop/custom_action_form.html', context)

    def import_1c_view(self, request):
        # the import changes the stock and prices of products
        check_permission(self, request, change=True)
        context = {
            'title': "Импорт 1С",
            'cl': self,
            **self.admin_site.each_context(request)
        }
        if request.method == 'POST':
            form = OneSImportForm(request.POST, request.FILES)
            if form.is_valid():
                result = form.save()
                context['result'] = result
            else:
                context['form'] = form
            context['is_popup'] = request.POST.get('_popup', 0)
        else:
            form = OneSImportForm()
            context['form'] = form
            context['is_popup'] = request.GET.get('_popup', 0)
        return TemplateResponse(request, 'admin/shop/import_1c.html', context)

    def import_1c_status_view(self, request):
        check_permission(self, request)
        return JsonResponse(ImportRun.status())


@admin.register(ProductKind)
class ProductKindAdmin(admin.ModelAdmin):
    form = ProductKindForm
    list_display = ['name']
    list_display_links = ['name']
    search_fields = ['name']
    ordering = ['name']


class ProductReviewAdminForm(ReviewAdminForm):
    class Meta(ReviewAdminForm.Meta):
        model = ProductReview


class ProductReviewChangeList(ChangeList):
    """
    The list of reviews. Their products, which the label of a row's checkbox names (see Review.__str__) and its link
    leads to, are read for the page at once.
    """
    def get_results(self, request):
        super().get_results(request)
        self.result_list = self.result_list.prefetch_related(
            GenericPrefetch('content_object', [Product.objects.only('code', 'title')]))


class ProductReviewAdmin(ReviewAdmin):
    form = ProductReviewAdminForm
    fieldsets = (
        (
            None,
            {'fields': ('content_type', 'object_pk', 'site')}
        ),
        (
            _('Content'),
            {'fields': ('user', 'rating', 'weight', 'comment')}
        ),
        (
            'Дополнительно',
            {'fields': ('advantage', 'disadvantage', 'reviewer_name', 'reviewer_avatar'),
             'classes': ('collapse',)}
        ),
        (
            _('Metadata'),
            {'fields': ('submit_date', 'ip_address', 'is_public')}
        ),
    )

    @admin.display(description=_('link'))
    def link(self, obj):
        product = obj.content_object  # none when deleted since
        if obj.is_public and product is not None:
            prefix = SHOP_INFO.get('url_prefix', '')
            # the symbol is HTML from the settings
            return format_html('<a href="{}/products/{}/#r{}">{}</a>', prefix, quote(product.code), obj.id,
                               mark_safe(REVIEW_ADMIN_LINK_SYMBOL))
        else:
            return ''

    list_select_related = ('content_type', 'user')

    def get_changelist(self, request, **kwargs):
        return ProductReviewChangeList


admin.site.register(ProductReview, ProductReviewAdmin)
