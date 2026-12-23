from django.contrib import admin

from shop.models import CdekAccount, Contractor, PosTerminal
from .forms import CdekAccountAdminForm, PosTerminalAdminForm


class CdekAccountInline(admin.StackedInline):
    """ The seller's account in CDEK's API, see integrations/cdek """
    model = CdekAccount
    form = CdekAccountAdminForm
    fields = [('enabled', 'test'), ('client_id', 'client_secret'), 'shipment_point']
    extra = 0
    max_num = 1


@admin.register(Contractor)
class ContractorAdmin(admin.ModelAdmin):
    list_display = ['code', 'name', 'inn', 'is_seller', 'tax_system', 'yookassa_id', 'modulkassa_login']
    list_display_links = ['name']
    search_fields = ['name']
    ordering = ['code']

    def get_inlines(self, request, obj):
        # only a seller ships orders, and so has a CDEK account
        return [CdekAccountInline] if obj is not None and obj.is_seller else []


@admin.register(PosTerminal)
class PosTerminalAdmin(admin.ModelAdmin):
    list_display = ['id', 'seller', 'fiscal_operator']
    ordering = ['id']
    form = PosTerminalAdminForm
