from django.contrib import admin

from shop.models import CdekAccount, Contractor, PosTerminal
from .forms import PosTerminalAdminForm


class CdekAccountInline(admin.StackedInline):
    """ The seller's account in CDEK's API, see integrations/cdek """
    model = CdekAccount
    fields = [('enabled', 'test'), ('client_id', 'client_secret')]
    extra = 0
    max_num = 1


@admin.register(Contractor)
class ContractorAdmin(admin.ModelAdmin):
    list_display = ['code', 'name', 'inn', 'is_seller', 'tax_system', 'yookassa_id', 'modulkassa_login']
    inlines = [CdekAccountInline]
    list_display_links = ['name']
    search_fields = ['name']
    ordering = ['code']


@admin.register(PosTerminal)
class PosTerminalAdmin(admin.ModelAdmin):
    list_display = ['id', 'seller', 'fiscal_operator']
    ordering = ['id']
    form = PosTerminalAdminForm
