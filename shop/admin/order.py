import copy
import logging
import datetime
from urllib.parse import quote, urlencode

from django import forms
from django.db import transaction
from django.db.models import TextField, PositiveSmallIntegerField, PositiveIntegerField, DecimalField
from django.contrib import admin, messages
from django.contrib.admin.options import IncorrectLookupParameters
from django.contrib.admin.utils import display_for_value
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect, JsonResponse, QueryDict
from django.template.loader import get_template
from django.template.response import TemplateResponse
from django.conf import settings
from django.db.models import Q, QuerySet
from django.db.models.constants import LOOKUP_SEP
from django.shortcuts import get_object_or_404, render
from django.urls import path, re_path, register_converter, reverse
from django.urls.converters import StringConverter
from django.utils import timezone
from django.utils.formats import date_format, number_format
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.text import smart_split, unescape_string_literal

from daterangefilter.filters import FutureDateRangeFilter, PastDateRangeFilter
from more_admin_filters import ChoicesDropdownFilter, RelatedDropdownFilter

from integrations.cdek.tracking import status_name
from shop import order_lock
from shop.models import ShopUserManager, ShopUser, Supplier, Order, OrderItem, Box, PosTerminal, Integration, Shipment
from shop.tasks.user_interaction import send_message

from .forms import WarrantyCardPrintForm, OrderAdminForm, OrderCombineForm, \
    OrderDiscountForm, SendSmsForm, SelectSupplierForm, \
    OrderItemInlineAdminForm, BoxInlineAdminForm, ChangedFieldsInlineFormSet
from .order_editing import apply_discount, combine_orders, confirm_buyer_email
from .order_filters import OrderStatusListFilter, OrderDeliveryListFilter, BooleanDropdownFilter, OrderOwnerFilter, \
    OrderIntegrationFilter
from .order_shipping import measure_boxes, fill_box, ym_order_labels, act_problems, make_act, missing_1c_data
from .order_supply import OWN_WAREHOUSE, DEFAULT_SUPPLIER, order_products, allocate_stock, stock_workbook, \
    products_workbook
from .views import action_selection, check_permission, join_html, permitted_object, product_stock_view


logger = logging.getLogger(__name__)


class WordConverter(StringConverter):
    """ Lowercase letters: the names of the order's document templates, and nothing that leads out of their directory """
    regex = '[a-z]+'


register_converter(WordConverter, 'word')


def parse_ids(values):
    """ Convert a list of strings into a list of integer IDs, skipping anything that is not one """
    ids = []
    for value in values:
        value = value.strip()
        if value.isascii() and value.isdigit():
            ids.append(int(value))
    return ids


def order_pk(object_id):
    """ The order's ID from the admin's URL, or None when it is not a number """
    object_id = str(object_id)
    return int(object_id) if object_id.isascii() and object_id.isdigit() else None


def close_popup(script='opener.dismissPopupAndReload(window);'):
    """ Response that closes the popup with the script, by default the page that opened it reloads """
    return HttpResponse('<!DOCTYPE html><html><head><title></title></head><body>'
                        '<script type="text/javascript">%s</script>'
                        '</body></html>' % script)


class OrderItemInline(admin.TabularInline):
    @admin.display(description='Ид/1С/PN', ordering='product__code')
    def product_codes(self, obj):
        product = obj.product
        return format_html(
            '<span{}><a href="{}">{}</a><br/>{}<br/>{}</span>',
            format_html(' title="{}" class="sw-product-state"', product.state) if product.state else '',
            reverse('admin:shop_product_change', args=[product.id]),
            product.code or '--', product.article or '--', product.partnumber or '--')

    @admin.display(description='склад')
    def product_stock(self, obj):
        return product_stock_view(obj.product, obj.order)

    @admin.display(description='стоимость')
    def item_cost(self, obj):
        return obj.cost

    model = OrderItem
    form = OrderItemInlineAdminForm
    formset = ChangedFieldsInlineFormSet
    extra = 0
    autocomplete_fields = ('product',)
    readonly_fields = ['product_codes', 'product_stock', 'item_cost']

    def get_fields(self, request, obj=None):
        fields = ['product_codes', 'product']
        if obj and obj.integration and obj.integration.uses_api:
            fields.extend(['val_discount', 'quantity', 'total', 'product_stock'])
        else:
            fields.extend(['product_price', 'pct_discount', 'val_discount', 'item_cost', 'quantity', 'total', 'product_stock'])
        if obj and obj.integration and obj.integration.uses_boxes:
            fields.append('box')
        return fields

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = [elem for elem in self.readonly_fields]
        if obj and obj.integration and obj.integration.uses_api:
            readonly_fields += ['val_discount', 'quantity']
        return readonly_fields

    def has_add_permission(self, request, obj=None):
        return not obj or not obj.integration or not obj.integration.uses_api

    def has_delete_permission(self, request, obj=None):
        return obj and not (obj.integration and obj.integration.uses_api)


class BoxInline(admin.TabularInline):
    @admin.display(description='№', ordering='id')
    def title(self, obj):
        if obj.pk:
            return "{:010d}".format(obj.pk)
        else:
            return '-'

    model = Box
    form = BoxInlineAdminForm
    extra = 0
    fields = ['title', 'weight', 'length', 'width', 'height']
    readonly_fields = ['title']
    ordering = ['id']


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    @admin.display(description='заказ', ordering='id')
    def order_name(self, obj):
        # Highlighted while it needs hurrying, not once it is complete or canceled
        express = obj.status not in (Order.STATUS_DONE, Order.STATUS_FINISHED, Order.STATUS_CANCELED) and (
            obj.delivery == Order.DELIVERY_EXPRESS or bool(
                obj.integration and obj.integration.uses_api and obj.integration.settings
                and obj.integration.settings.get('is_taxi', False)))
        return format_html(
            '<span style="white-space:nowrap"{}><b{}>{}</b>{}</span><br/><span style="white-space:nowrap">{}</span>',
            mark_safe(' class="is-express"') if express else '',
            format_html(' class="sw-c" style="--c: {}"', obj.manager.color) if obj.manager else '',
            obj.title,
            format_html('&nbsp;<i class="ti ti-lock" title="{}" style="font-weight: bold"></i>', obj.lock_holder) if obj.lock_holder else '',
            date_format(timezone.localtime(obj.created), "DATETIME_FORMAT"))

    @admin.display(description='Комментарии', ordering='manager_comment')
    def combined_comments(self, obj):
        comment = []
        if obj.alert:
            comment.append(format_html('<span style="color: var(--error-fg)">{}</span><br/>', obj.alert))
        if obj.integration_number:
            comment.append(format_html('<span class="sw-c" style="--c: #2121ba">№{}</span> ', obj.integration_number))
        if obj.delivery_tracking_number:
            comment.append(format_html('<span class="sw-c" style="--c: #21baba">{}</span> ', obj.delivery_tracking_number))
        comment.append(format_html('{}<br/><em>{}</em>', obj.delivery_info, obj.manager_comment))
        return join_html(comment)

    @admin.display(description='Доставка', ordering='delivery_dispatch_date')
    def combined_delivery(self, obj):
        dates = ''
        if obj.delivery_dispatch_date:
            dates = date_format(obj.delivery_dispatch_date, "d.m")
        if obj.delivery_handing_date:
            dates = format_html('{}<span class="sw-c" style="--c: #21baba">&#8594;{}</span>', dates, date_format(obj.delivery_handing_date, "d.m"))
        courier = ''
        if obj.courier:
            if obj.hidden_tracking_number:
                courier = format_html(': {} <i class="ti ti-check sw-c" style="--c: blue" title="{}"></i>', obj.courier.name, obj.hidden_tracking_number)
            else:
                courier = format_html(': {}', obj.courier.name)
        return format_html('{}<span style="white-space:nowrap">{}</span><br/>{}', obj.get_delivery_display(), courier, dates)

    @admin.display(description='Покупатель', ordering='phone')
    def name_and_phone(self, obj):
        # service accounts of marketplaces have phones without +
        phone = ShopUserManager.format_phone(obj.user.phone) if obj.user.phone.startswith('+') else '---'
        return format_html('{}<br/>{}', obj.name or '---', phone)

    @admin.display(description='статус', ordering='status')
    def colored_status(self, obj):
        return format_html('<span class="sw-c" style="--c: {}">{}</span>', obj.STATUS_COLORS[obj.status], obj.get_status_display())

    @admin.display(description='оплата', ordering='payment')
    def combined_payment(self, obj):
        style = ''
        checkmark = ''
        receipt_url = PosTerminal.order_receipt_url(obj)
        if receipt_url:
            style = '--c: green'
            checkmark = format_html('<a href="{}" target="_blank" class="sw-c" style="--c: green"><i class="ti ti-receipt"></i></a>', receipt_url)
        elif obj.paid:
            style = '--c: green'
            checkmark = mark_safe('<span class="sw-c" style="--c: green"><i class="ti ti-check"></i></span>')
        elif obj.payment in [Order.PAYMENT_CARD, Order.PAYMENT_TRANSFER, Order.PAYMENT_CREDIT]:
            style = '--c: red'
        return format_html('<span style="display: grid; grid-template-columns: min-content auto; column-gap: 5px"><span class="sw-c" style="{}">{}</span>{}</span>',
                           style, obj.get_payment_display(), checkmark)

    @admin.display(description='1С')
    def status1c(self, obj):
        if obj.status <= Order.STATUS_COLLECTED:
            return ''
        # the IDs, so that the list doesn't load the contractors and the warehouse of each order
        if not (obj.seller_id and obj.buyer_id and obj.wirehouse_id and obj.wiring_date):
            return mark_safe('<span class="sw-c" style="--c: orange" title="Нет данных для проводки"><i class="ti ti-calendar-question"></i></span>')
        if obj.wiring_date == timezone.now().date():
            return mark_safe('<span class="sw-c" style="--c: #2121ba" title="Проводка сегодня"><i class="ti ti-calendar-bolt"></i></span>')
        return mark_safe('<span class="sw-c" style="--c: green"><i class="ti ti-calendar-check"></i></span>')

    @admin.display(description='всего')
    def total_cost(self, obj):
        if obj.total == int(obj.total):
            return number_format(int(obj.total), force_grouping=True)
        else:
            return number_format(obj.total, force_grouping=True)

    @admin.display(description='несоответствие')
    def link_to_user(self, obj):
        if obj.name != obj.user.name or obj.phone != obj.user.phone or \
           obj.email != obj.user.email or obj.postcode != obj.user.postcode or \
           obj.address != obj.user.address:
            return mark_safe('<span class="sw-c" style="--c: red" title="Несоответствие данных!">&#10033;</span>')
        return '-'

    @admin.display(description='заказы')
    def link_to_orders(self, obj):
        orders = list(Order.objects.filter(user=obj.user_id).exclude(pk=obj.id).values_list('id', flat=True))
        if not orders:
            return mark_safe('<span>нет</span>')
        url = '%s?pk__in=%s&status=all' % (reverse("admin:shop_order_changelist"), ','.join(map(str, [obj.id] + orders)))
        return format_html('<span><a href="{}">{}</a></span>', url, len(orders))

    @admin.display(description='бонусы')
    def user_bonuses(self, obj):
        return format_html('<span>{}</span>', obj.user.bonuses)

    @admin.display(description='кредит')
    def credit_notice(self, obj):
        credit_allowed = False
        for item in obj.items.all():
            credit_allowed = credit_allowed or item.product.credit_allowed
        if credit_allowed:
            return format_html('''
                   <div id="yandex-credit"></div>
                   <script src="https://static.yandex.net/kassa/pay-in-parts/ui/v1"></script>
                   <script>
                   $(document).ready(function() {{
                     const $checkoutCreditUI = YandexCheckoutCreditUI({{ shopId: '42873', sum: '{}' }});
                     const checkoutCreditText = $checkoutCreditUI({{ type: 'info', domSelector: '#yandex-credit' }});
                   }});
                   </script>
                   ''', int(obj.total))
        else:
            return 'нет'

    @admin.display(description='штрих-код доставки')
    def delivery_barcode(self, obj):
        barcode = obj.meta.get('barcode') if obj.meta is not None else None
        if barcode:
            return format_html('<span>{}<b>{}</b></span>', barcode[:-4], barcode[-4:])
        else:
            return ''

    @admin.display(description='статус в СДЭК')
    def cdek_status(self, obj):
        """ CDEK's latest status of the order's shipment, which tracking moves the order on by (integrations/cdek) """
        shipment = obj.shipments.exclude(state=Shipment.STATE_CANCELLED).first() if obj and obj.pk else None
        if shipment is None:
            return 'не отслеживается'
        if shipment.state == Shipment.STATE_DRAFT:  # the buyer's choice at checkout, see delivery_info
            return format_html('{}: {}', shipment.get_state_display(), shipment.get_mode_display())
        if shipment.state == Shipment.STATE_FAILED:
            return format_html('<span class="sw-c" style="--c: red">{}</span>', shipment.get_state_display())
        if not shipment.status:
            return shipment.get_state_display()
        return format_html('{}, {}', status_name(shipment.status), date_format(timezone.localtime(shipment.status_at), 'SHORT_DATETIME_FORMAT'))

    @admin.display(description='касса')
    def pos_status(self, obj):
        if obj.hidden_tracking_number:
            return format_html('<span class="sw-c" style="--c: blue; font-weight: bold" title="{}">&#10003;</span>', obj.hidden_tracking_number)
        else:
            return ''

    list_display = ['order_name', 'name_and_phone', 'city', 'total_cost', 'combined_payment', 'combined_delivery',
                    'colored_status', 'status1c', 'combined_comments']
    # what the columns read of each order, the site's profile and the integration for its title, the terminals for its receipt;
    # the items for its total and the seller's terminals are prefetched
    list_select_related = ['site__profile', 'user', 'manager', 'owner', 'integration', 'courier__pos_terminal', 'seller']
    readonly_fields = ['id', 'reserve_supplier', 'shop_name', 'credit_notice', 'total', 'delivery_barcode', 'products_price', 'created', 'checkout_completed', 'link_to_user', 'link_to_orders', 'user_bonuses', 'pos_status', 'cdek_status',
                       'delivery_size_length', 'delivery_size_width', 'delivery_size_height']  # these fields are disabled for massadmin
    list_filter = [OrderStatusListFilter, ('site', RelatedDropdownFilter), ('integration', OrderIntegrationFilter), ('created', PastDateRangeFilter),
                   ('seller', RelatedDropdownFilter), ('payment', ChoicesDropdownFilter), ('paid', BooleanDropdownFilter), OrderDeliveryListFilter,
                   ('delivery_dispatch_date', FutureDateRangeFilter), ('delivery_handing_date', FutureDateRangeFilter),
                   ('manager', RelatedDropdownFilter), ('courier', RelatedDropdownFilter), OrderOwnerFilter]  # , ('owner', RelatedDropdownFilter)]
    search_fields = ['id', 'name', 'phone', 'email', 'address', 'city', 'comment', 'manager_comment', 'integration_number', 'delivery_tracking_number',
                     'delivery_info', 'user__name', 'user__phone', 'user__email', 'user__address', 'user__postcode',
                     'item__serial_number']
    inlines = [OrderItemInline, BoxInline]
    show_facets = admin.ShowFacets.NEVER
    form = OrderAdminForm
    autocomplete_fields = ('store', 'user')
    formfield_overrides = {
        TextField: {'widget': forms.Textarea(attrs={'style': 'width: 60%; height: 4em'})},
        PositiveSmallIntegerField: {'widget': forms.TextInput(attrs={'style': 'width: 4em'})},
        PositiveIntegerField: {'widget': forms.TextInput(attrs={'style': 'width: 6em'})},
        DecimalField: {'widget': forms.TextInput(attrs={'style': 'width: 6em'})},
    }
    actions = ['order_product_list_action', 'order_1c_action', 'order_stock_action',
               'order_products_action', 'order_ym_action', 'ym_labels', 'order_act_action']
    save_as = True
    save_on_top = True
    list_per_page = 50

    def get_fieldsets(self, request, obj=None):
        fieldsets = (
            (None, {'fields': [['status', 'manager', 'site', 'payment', 'paid'], ['delivery', 'delivery_price', 'delivery_tracking_number'],
                               'delivery_dispatch_date', [], 'delivery_info',
                               ['delivery_handing_date'], 'manager_comment', 'alert',
                               'products_price', 'total', 'id']}),
            ('1С', {'fields': (('buyer', 'seller'), ('wirehouse', 'wiring_date'))}),
            ('Покупатель', {'fields': []})
        )
        staff_integration = self.staff_integration_page(request, obj)
        if (obj and obj.integration) or staff_integration:
            fieldsets[0][1]['fields'][3].append('integration_number')
        if obj and obj.integration and obj.integration.uses_api:
            fieldsets[0][1]['fields'][0][2] = 'integration'
            fieldsets[2][1]['fields'].extend(obj.integration.admin_user_fields)
            if obj.meta is not None and obj.meta.get('barcode'):
                fieldsets[0][1]['fields'][3].append('delivery_barcode')
        else:
            if staff_integration:  # in place of the site, which follows it (OrderAdminForm.clean())
                fieldsets[0][1]['fields'][0][2] = 'integration'
            if obj and obj.status == Order.STATUS_RESERVED:  # the supplier whose stock the reservation holds
                fieldsets[0][1]['fields'].append(['store', 'reserve_supplier'])
            else:
                fieldsets[0][1]['fields'].append('store')
            fieldsets[0][1]['fields'][0].append('credit_notice')
            fieldsets[0][1]['fields'][1].append('courier')
            fieldsets[0][1]['fields'][5].extend(('delivery_time_from', 'delivery_time_till'))
            fieldsets[2][1]['fields'].extend((('name', 'user', 'link_to_user', 'link_to_orders', 'user_bonuses'), ('phone', 'phone_aux', 'email'),
                                              'address', ('city', 'postcode'), 'comment', ('firm_name', 'is_firm')))
            if obj and obj.checkout_completed:  # the buyer completed the storefront's checkout steps
                fieldsets[2][1]['fields'].append('checkout_completed')
            if obj and obj.hidden_tracking_number:
                fieldsets[0][1]['fields'][1].append('pos_status')
            if obj and obj.delivery == Order.DELIVERY_CDEK:
                fieldsets[0][1]['fields'][1].append('cdek_status')
            if obj is None or obj.is_firm:
                fieldsets[2][1]['fields'].extend(('firm_address', 'firm_details'))
        if self.paid_with_receipt(obj):
            fieldsets[0][1]['fields'][0][fieldsets[0][1]['fields'][0].index('paid')] = 'paid_receipt'
        if not fieldsets[0][1]['fields'][3]:  # the row of the integration's number, of an order without one
            del fieldsets[0][1]['fields'][3]
        return fieldsets

    @staticmethod
    def staff_integration_page(request, obj):
        """
        Whether the page is that of an order of an integration whose orders staff add (Integration.manual_orders):
        an order that has one, or a new one that the list's menu asked for (?integration=) or whose form posts one
        """
        if obj is not None:
            return bool(obj.integration_id and obj.integration.manual_orders)
        return 'integration' in request.GET or 'integration' in request.POST

    @staticmethod
    def paid_with_receipt(obj):
        """ A paid order with fiscal data: its payment can't be undone, the form shows paid_receipt in place of paid """
        return bool(obj and obj.paid and obj.has_fiscal)

    @admin.display(description='оплачен')
    def paid_receipt(self, obj):
        """ The receipt, as the list's payment column links to it, or the check mark while it has no link """
        receipt_url = PosTerminal.order_receipt_url(obj)
        if receipt_url:
            return format_html('<a href="{}" target="_blank" class="sw-c" style="--c: green" title="Кассовый чек"><i class="ti ti-receipt"></i></a>', receipt_url)
        return display_for_value(obj.paid, '', boolean=True)

    def get_formsets_with_inlines(self, request, obj=None):
        for inline in self.get_inline_instances(request, obj):
            # Box forms only for integrations that use boxes
            if not inline.model == Box or (obj and obj.integration and obj.integration.uses_boxes):
                yield inline.get_formset(request, obj), inline

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'owner':
            kwargs['queryset'] = ShopUser.objects.filter(is_staff=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def lookup_allowed(self, lookup, value, request):
        if lookup == 'item__product__pk':
            return True
        return super().lookup_allowed(lookup, value, request)

    def get_search_results(self, request, queryset, search_term):
        """
        Django's search: every word of the term in one of search_fields (all of them icontains, none with a prefix).
        Django looks in all of them in one query, over the orders joined with their users and items, which no index
        serves, so a search of all the orders read the three tables whole. Here the orders a word finds are the union
        of one query per relation, of the orders, the users and the items, so that each can use its fields' trigram
        indexes (migration 0308), or start from the list's filters when they leave few orders, as the default of the
        orders in work does. The union repeats no order.
        """
        lookups = {}  # relation: its fields' lookups
        for field in self.get_search_fields(request):
            lookups.setdefault(field.rpartition(LOOKUP_SEP)[0], []).append(f'{field}__icontains')
        filtered = queryset.order_by()
        for bit in smart_split(search_term):
            if bit.startswith(('"', "'")) and bit[0] == bit[-1]:
                bit = unescape_string_literal(bit)
            found = [filtered.filter(Q.create([(lookup, bit) for lookup in group], connector=Q.OR)).values('pk')
                     for group in lookups.values()]
            queryset = queryset.filter(pk__in=found[0].union(*found[1:]))
        return queryset, False

    def get_queryset(self, request):
        # the items make the total of the list and the documents of the actions; each one's order is the one prefetched
        qs = super().get_queryset(request).prefetch_related('items', 'seller__posterminal_set')
        # staff with the St Petersburg permission see the orders of its sites only
        if not request.user.is_superuser and request.user.has_perm('shop.change_order_spb'):
            qs = qs.filter(site__in=[6, 14])
        return qs

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = [elem for elem in self.readonly_fields]
        if obj and not request.user.is_superuser:
            readonly_fields += ['site']
            if obj.integration_id and obj.integration.manual_orders:
                readonly_fields += ['integration']  # which decides the site
        # if obj and obj.integration and obj.integration.uses_api:
        #     readonly_fields += ['delivery_handing_date']
        if self.paid_with_receipt(obj):
            readonly_fields += ['paid', 'paid_receipt']
        return readonly_fields

    def changelist_view(self, request, extra_context=None):
        if 'action' in request.POST and request.POST['action'] == 'order_product_list_action':
            if not request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME):
                # Nothing checked lists the products of the orders the list shows, as "select all" does: its filters,
                # active orders by default. The admin runs no action without an id checked, which this one ignores.
                post = request.POST.copy()
                post['select_across'] = '1'
                post.setlist(admin.helpers.ACTION_CHECKBOX_NAME, ['0'])
                request._set_post(post)
        # The menu of new orders: a plain one, or one of each integration whose orders staff add
        integrations = Integration.objects.filter(manual_orders=True, enabled=True) if self.has_add_permission(request) else []
        add_url = reverse('admin:shop_order_add')
        menu = [(f'{add_url}?{urlencode({"integration": integration.pk})}', integration.name) for integration in integrations]
        return super().changelist_view(request, {**(extra_context or {}), 'new_order_menu': menu})

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        # A new order of an integration that the list's menu asked for gets its user, and its 1C details as
        # Order.register() gives them
        pk = request.GET.get('integration', '')
        integration = Integration.objects.filter(pk=pk, manual_orders=True, enabled=True).first() if pk.isdigit() else None
        if integration is not None:
            for name in ('user', 'seller', 'buyer', 'wirehouse'):
                if getattr(integration, f'{name}_id') is not None:
                    initial[name] = getattr(integration, f'{name}_id')
        return initial

    def change_view(self, request, object_id, form_url='', extra_context=None):
        # The page that opens an order takes the lock on it unless another staff member's page holds it, see
        # shop/order_lock.py. Only the page with the lock saves. Every save but the main button, which is _continue
        # (the order's change_form.html swaps the buttons), gives the lock up.
        pk = order_pk(object_id)
        if pk is None:
            return super().change_view(request, object_id, form_url, extra_context)
        if request.method == 'POST':
            token = order_lock.parse_token(request.POST.get(order_lock.TOKEN_FIELD))
            # The order's row stays locked until the save commits, so that nobody takes the lock in between
            with transaction.atomic():
                lock_error = None if '_saveasnew' in request.POST else order_lock.save_error(pk, request.user, token)
                request.order_lock_error = lock_error
                lock = self.lock_context(pk, token if lock_error is None else None)
                response = super().change_view(request, object_id, form_url, {**(extra_context or {}), 'order_lock': lock})
                if response.status_code == 302 and '_continue' not in request.POST:
                    order_lock.release(pk, token)
            return response
        token = None
        order = self.get_object(request, object_id)
        # taken before the admin reads the order for the form, so that the form shows what the lock protects
        if order is not None and self.has_change_permission(request, order):
            token = order_lock.new_token()
            if not order_lock.acquire(pk, request.user, token):
                token = None
        return super().change_view(request, object_id, form_url, {**(extra_context or {}), 'order_lock': self.lock_context(pk, token)})

    def lock_context(self, pk, token):
        """ What the order's page needs to know of its lock, held when it has the token """
        if token is None:
            return {'held': False}
        return {
            'held': True,
            'token': str(token),
            'config': {
                'token': str(token),
                'field': order_lock.TOKEN_FIELD,
                'lock_url': reverse('admin:shop_order_lock', args=[pk]),
                'unlock_url': reverse('admin:shop_order_unlock', args=[pk]),
                **order_lock.page_config(),
            },
        }

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        lock_error = getattr(request, 'order_lock_error', None)
        if lock_error:  # change_view() found that the page has lost the lock: the form is not to be saved
            form = type(form.__name__, (form,), {'lock_error': lock_error})
        return form

    def save_model(self, request, obj, form, change):
        # A change saves only what the staff member changed on the page (ChangedFieldsFormMixin): what integrations
        # wrote in the meantime stays, and the lock is not the form's to save
        if change:
            fields = form.changed_model_fields()
            if 'integration' in fields and obj.integration and obj.integration.manual_orders:
                fields.append('site')  # which follows it, see OrderAdminForm.clean()
            if fields:
                obj.save(update_fields=fields)
        else:
            super().save_model(request, obj, form, change)
        if 'email' in form.changed_data and obj.email:
            self.confirm_user_email(request, obj)

    def confirm_user_email(self, request, order):
        message = confirm_buyer_email(order)
        if message is not None:
            messages.add_message(request, *message)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # Boxes of marketplace orders: the weight, and the dimensions of a box with one item, are taken from what is
        # packed in them where staff left zero
        if not (form.instance.integration and form.instance.integration.uses_api):
            return
        packed = []
        for formset in filter(lambda f: isinstance(f.empty_form.instance, OrderItem), formsets):
            for inline in formset:
                if inline.cleaned_data.get('box', None) is not None:
                    packed.append((inline.cleaned_data['box'], inline.cleaned_data['product'], inline.instance.quantity))
        boxes = measure_boxes(packed)
        for formset in filter(lambda f: isinstance(f.empty_form.instance, Box), formsets):
            for inline in formset:
                if inline.instance.pk is None:
                    continue
                contents = boxes.get(inline.instance)
                if contents is not None and fill_box(inline.instance, contents, inline.cleaned_data):
                    inline.instance.save()

    def get_urls(self):
        urls = super(OrderAdmin, self).get_urls()
        my_urls = [
            path('<int:id>/document/<word:template>/', self.admin_site.admin_view(self.document), name='shop_order_document'),
            path('products/', self.admin_site.admin_view(self.order_product_list), name='shop_order_product_list'),
            path('<int:order_id>/item/<int:item_id>/print_warranty_card/', self.admin_site.admin_view(self.print_warranty_card), name='print-warranty-card'),
            path('<int:id>/combine/', self.admin_site.admin_view(self.combine_form), name='shop_order_combine'),
            path('<int:id>/discount/', self.admin_site.admin_view(self.discount_form), name='shop_order_discount'),
            path('<int:arg>/ym_labels/', self.admin_site.admin_view(self.ym_labels), name='shop_order_ym_labels'),
            path('<int:id>/lock/', self.admin_site.admin_view(self.lock), name='shop_order_lock'),
            path('<int:id>/unlock/', self.admin_site.admin_view(self.unlock), name='shop_order_unlock'),
            path('<int:id>/take_over/', self.admin_site.admin_view(self.take_over), name='shop_order_take_over'),
            # the phone keeps its pattern: the SMS widget reverses the URL with '+0' and puts the number in its place
            re_path(r'^sms/(?P<phone>\+\d+)/$', self.admin_site.admin_view(self.send_sms_form), name='shop_order_send_sms'),
        ]
        return my_urls + urls

    def action_form_page(self, request, form, title, action_title, **context):
        """ Page with the form of a custom view or an action, see admin/shop/custom_action_form.html for more of its context """
        return TemplateResponse(request, 'admin/shop/custom_action_form.html', {
            **self.admin_site.each_context(request),
            'cl': self,
            'opts': self.model._meta,
            'form': form,
            'title': title,
            'action_title': action_title,
            **context,
        })

    def popup_form(self, request, form_class, apply, title, action_title, initial=None):
        """
        Custom view with a form in a popup. When the form is valid, apply(form) does the work and returns the response,
        a message to show over an empty form, or None to show the form again with the errors it added. An exception
        it raises becomes an error of the form.
        """
        notices = None  # instead of those queued for other pages
        if request.method != 'POST':
            form = form_class(initial=initial)
            is_popup = request.GET.get('_popup', 0)
        else:
            form = form_class(request.POST)
            is_popup = request.POST.get('_popup', 0)
            if form.is_valid():
                try:
                    result = apply(form)
                    if isinstance(result, str):
                        notices = [result]
                        form = form_class()
                    elif result is not None:
                        return result
                except Exception as e:
                    form.errors['__all__'] = form.error_class([str(e)])
        return self.action_form_page(request, form, title, action_title, is_popup=is_popup, messages=notices)

    def document(self, request, id, template):
        order = permitted_object(self, request, id)
        return render(request, 'shop/order/' + template + '.html', {
            'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
            'default_seller': Order.default_seller(),
            'order': order,
            'opts': self.model._meta,
        })

    @admin.action(description="Показать товары для выбранных заказов", permissions=['view'])
    def order_product_list_action(self, request, queryset):
        if request.POST.get('select_across') == '1':
            # the list's filters rather than the ids, which could make a URL longer than a request may have
            return HttpResponseRedirect(f"products/?{urlencode({'filters': request.GET.urlencode()})}")
        selected = request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME)
        return HttpResponseRedirect("products/?orders=%s" % ",".join(selected))

    def order_product_list(self, request):
        """
        Products of the orders the list of orders shows the staff member with the query string in 'filters' (its
        default without one), or of those with the ids in 'orders' that the list could show them
        """
        check_permission(self, request)
        filters = request.GET.get('filters')
        ids = request.GET.get('orders')
        if filters is None and ids is not None:
            order_ids = parse_ids(ids.split(','))
            orders = self.get_queryset(request).filter(pk__in=order_ids)
            query = f"orders={','.join(map(str, order_ids))}"
        else:
            orders = self.listed_orders(request, filters or '')
            query = urlencode({'filters': filters or ''})
        sort = request.GET.get('o')
        return render(request, 'admin/shop/order/products.html', {
            'title': 'Товары для заказов',
            'products': order_products(orders.values('pk'), sort),
            'query': query,  # of the page, which its sort links keep
            'o': sort,
            'cl': self,
            'opts': self.model._meta,
            **self.admin_site.each_context(request)
        })

    def listed_orders(self, request, query):
        """ The orders the list shows the staff member with the query string: its filters and search; none if it's wrong """
        list_request = copy.copy(request)
        list_request.GET = QueryDict(query)
        try:
            return self.get_changelist_instance(list_request).queryset
        except IncorrectLookupParameters:
            return Order.objects.none()

    def print_warranty_card(self, request, order_id, item_id):
        order = permitted_object(self, request, order_id, change=True)
        item = get_object_or_404(order.items, pk=item_id)

        if request.method != 'POST':
            form = WarrantyCardPrintForm({'serial_number': item.serial_number})
            is_popup = request.GET.get('_popup', 0)
        else:
            form = WarrantyCardPrintForm(request.POST)
            is_popup = request.POST.get('_popup', 0)
            if form.is_valid():
                try:
                    serial_number = form.cleaned_data['serial_number']
                    item.serial_number = serial_number
                    item.save()
                    context = {
                        'owner_info': getattr(settings, 'SHOP_OWNER_INFO', {}),
                        'default_seller': Order.default_seller(),
                        'order': order,
                        'product': item.product,
                        'serial_number': serial_number,
                        'admin': True,
                        'batched': False
                    }
                    return TemplateResponse(request, 'shop/warrantycard/index.html', context)

                except Exception:
                    # If save() raised, the form will a have a non
                    # field error containing an informative message.
                    pass

        context = self.admin_site.each_context(request)
        context['opts'] = self.model._meta
        context['form'] = form
        context['is_popup'] = is_popup
        context['title'] = "Печать гарантийного талона"

        return TemplateResponse(request, 'admin/shop/order/print_warranty_card.html', context)

    def combine_form(self, request, id):
        order = permitted_object(self, request, id, change=True)

        def combine(form):
            other_order = self.get_queryset(request).get(pk=form.cleaned_data['order_number'])
            if combine_orders(order, other_order):
                return close_popup()
            form.add_error('order_number', "Разные пользователи у заказов")
            return None

        return self.popup_form(request, OrderCombineForm, combine, "Укажите заказ для объединения", "Объеденить")

    def discount_form(self, request, id):
        order = permitted_object(self, request, id, change=True)

        def discount(form):
            apply_discount(order, form.cleaned_data['discount'], form.cleaned_data['unit'])
            return close_popup()

        return self.popup_form(request, OrderDiscountForm, discount, "Укажите скидку", "Применить")

    @admin.action(description="Печать наклеек Яндекс Маркета", permissions=['view'])
    def ym_labels(self, request, arg):
        context = self.admin_site.each_context(request)
        context['opts'] = self.model._meta
        context['is_popup'] = request.GET.get('_popup', 0)

        # this method is called both from order change form with single id argument and order list with selected orders queryset
        if isinstance(arg, QuerySet):
            orders = arg.all()
        else:
            orders = [permitted_object(self, request, arg)]

        context['orders'] = []
        try:
            context['orders'] = ym_order_labels(orders)
        except Exception as e:
            context['error'] = getattr(e, 'message', str(e))

        return TemplateResponse(request, 'shop/order/ym_labels.html', context)

    def send_sms_form(self, request, phone):
        check_permission(self, request, change=True)

        def send(form):
            message = form.cleaned_data['message']
            if message:
                send_message.delay(phone, message)
            return "Сообщение отправлено, закройте окно"

        return self.popup_form(request, SendSmsForm, send, "Укажите текст сообщения для %s" % str(phone), "Отправить")

    def lock(self, request, id):
        """ The heartbeat of the order's page, which renews its lease, see shop/order_lock.py """
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        order = permitted_object(self, request, id)
        return JsonResponse(order_lock.renew(order.pk, request.user, request.POST.get(order_lock.TOKEN_FIELD)))

    def unlock(self, request, id):
        """ The order's page gives its lock up: it is left unsaved, or idle """
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        order = permitted_object(self, request, id)
        order_lock.release(order.pk, request.POST.get(order_lock.TOKEN_FIELD))
        return HttpResponse(status=204)

    def take_over(self, request, id):
        """ «Разблокировать»: releases the lock whoever holds it, and the page opens again with the lock """
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        order = permitted_object(self, request, id, change=True)
        order_lock.force_release(order.pk, request.user)
        return HttpResponseRedirect(reverse('admin:shop_order_change', args=[order.pk]))

    @admin.action(description="Выгрузка в 1С", permissions=['view'])
    def order_1c_action(self, request, queryset):
        missing_contractors, missing_wirehouse, missing_wiring_date = missing_1c_data(queryset)
        if missing_contractors:
            self.message_user(request, "В заказах не указан контрагент: %s" % ', '.join(map(str, missing_contractors)), level=messages.ERROR)
        if missing_wirehouse:
            self.message_user(request, "В заказах не указан склад отгрузки: %s" % ', '.join(map(str, missing_wirehouse)), level=messages.ERROR)
        if missing_wiring_date:
            self.message_user(request, "В заказах не указана дата проводки: %s" % ', '.join(map(str, missing_wiring_date)), level=messages.ERROR)
        if not (missing_contractors or missing_wirehouse or missing_wiring_date):
            template = get_template('admin/shop/order/1c.txt')
            response = HttpResponse(template.render({'orders': queryset}).replace('\n', '\r\n'), content_type='text/xml; charset=utf8')
            response['Content-Disposition'] = 'attachment; filename=1C-{0}.xml'.format(datetime.date.today().isoformat())
            return response

    @admin.action(description="Выгрузка поставщику", permissions=['view'])
    def order_stock_action(self, request, queryset):
        if 'show_stock' in request.POST:
            form = SelectSupplierForm(request.POST)  # a supplier that isn't there shows the form again, with the error
            if form.is_valid():
                own = Supplier.objects.get(code=OWN_WAREHOUSE)
                supplier, aux_supplier = form.cleaned_data['supplier'], form.cleaned_data['aux_supplier']
                products = allocate_stock(queryset.values('pk'), own, supplier, aux_supplier)
                if not products:
                    self.message_user(request, "Нет товаров для отгрузки у этого поставщика", level=messages.WARNING)
                    return
                response = HttpResponse(stock_workbook(products, own, supplier, aux_supplier),
                                        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                response['Content-Disposition'] = 'attachment; filename={0}-{2}.xlsx; filename*=UTF-8\'\'{1}-{2}.xlsx'.format(
                    'stock',
                    quote(supplier.code),
                    datetime.date.today().isoformat())
                return response
        else:
            form = SelectSupplierForm(initial={'supplier': Supplier.objects.get(code=DEFAULT_SUPPLIER).pk})
        return self.action_form_page(request, form, "Выберите поставщика", "Сформировать выгрузку", **action_selection(request, queryset),
                                     is_popup=0, action='order_stock_action', action_name='show_stock')

    @admin.action(description="Выгрузка товаров", permissions=['view'])
    def order_products_action(self, request, queryset):
        response = HttpResponse(products_workbook(queryset.values('pk')), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename=products-{}.xlsx'.format(datetime.date.today().isoformat())
        return response

    @admin.action(description="Список заказов Яндекс Маркета", permissions=['view'])
    def order_ym_action(self, request, queryset):
        return TemplateResponse(request, 'admin/shop/order/ym.html', {'orders': queryset})

    @admin.action(description="Сформировать акт", permissions=['change'])
    def order_act_action(self, request, queryset):
        wrong_status, already_acted = act_problems(queryset)
        if wrong_status:
            self.message_user(request, "Нельзя выписать акт по несобранным заказам: %s" % ', '.join(map(str, wrong_status)), level=messages.ERROR)
        elif already_acted:
            self.message_user(request, "Некоторые заказы уже описаны в других актах: %s" % ', '.join(map(str, already_acted)), level=messages.ERROR)
        else:
            act = make_act(queryset)
            return HttpResponseRedirect(reverse('admin:shop_act_change', args=[act.pk]))
