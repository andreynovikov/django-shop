from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from shop.models import CdekPayout


@admin.register(CdekPayout)
class CdekPayoutAdmin(admin.ModelAdmin):
    """
    The cash on delivery that CDEK paid out, read only, see CdekPayout. A payout without an order takes the one that
    gets its CDEK number, for as long as integrations.cdek.tasks.queue_payouts() looks for it.
    """
    list_display = ['payment_date', 'registry_number', 'payment_order_number', 'cdek_number', 'order_link', 'paid', 'payment_sum', 'transfer_sum']
    list_filter = [('order', admin.EmptyFieldListFilter), 'account']
    list_select_related = ['order']
    search_fields = ['=cdek_number', '=registry_number', '=payment_order_number', '=order__id']
    search_help_text = 'номер СДЭК, реестр, платёжное поручение или номер заказа'
    date_hierarchy = 'payment_date'
    fields = ['account', 'payment_date', 'registry_number', 'payment_order_number', 'cdek_number', 'order_link', 'payment_sum',
              'transfer_sum', 'applied', 'created']
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='заказ', ordering='order')
    def order_link(self, obj):
        if obj.order_id is None:
            return '—'
        return format_html('<a href="{}">{}</a>', reverse('admin:shop_order_change', args=[obj.order_id]), obj.order_id)

    @admin.display(description='оплачен', boolean=True)
    def paid(self, obj):
        return obj.order.paid if obj.order is not None else None
