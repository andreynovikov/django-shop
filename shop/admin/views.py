from django.contrib import messages
from django.contrib.admin.options import IncorrectLookupParameters
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import OuterRef, Prefetch, Subquery, Sum, prefetch_related_objects
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.template.defaultfilters import floatformat
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from shop.models import Stock, Order, OrderItem


@staff_member_required
def goto_order(request):
    """
    The page of the order with the number in 'order'. Its change view tells a missing order, and one the staff member
    may not see, apart from none.
    """
    number = request.GET.get('order', '').strip()
    if number.isascii() and number.isdigit():
        return HttpResponseRedirect(reverse('admin:shop_order_change', args=[int(number)]))
    messages.add_message(request, messages.WARNING, 'Укажите номер заказа')
    return HttpResponseRedirect(reverse('admin:index'))


def check_permission(model_admin, request, obj=None, change=False):
    """ Raises PermissionDenied unless the user may view the objects of the admin, or change them when change is set """
    if change:
        permitted = model_admin.has_change_permission(request, obj)
    else:
        permitted = model_admin.has_view_permission(request, obj)
    if not permitted:
        raise PermissionDenied


def filter_number(value):
    """ A list filter's value as a number: anything else, as in a URL edited by hand, is a wrong query, which the list reports """
    try:
        return int(value)
    except ValueError:
        raise IncorrectLookupParameters(f'Not a number: {value!r}')


def permitted_object(model_admin, request, object_id, change=False):
    """
    The object of a custom admin view. It comes from the admin's queryset, so staff limited to some sites don't get
    the objects of others, and needs the permission to view it, or to change it for a view that changes it.
    """
    obj = model_admin.get_object(request, object_id)
    if obj is None:
        raise Http404
    check_permission(model_admin, request, obj, change)
    return obj


def action_selection(request, queryset):
    """
    Context of admin/shop/custom_action_form.html for the objects an action got, which its form posts back to the
    action: their ids, or with "select all", the list's filters in the URL it posts to, as there could be more of
    them than the fields a request may have
    """
    select_across = request.POST.get('select_across') == '1'
    return {
        'select_across': select_across,
        'queryset': None if select_across else queryset.select_related(None).prefetch_related(None).only('pk'),
    }


def join_html(parts, separator=''):
    """ HTML of the parts one after another, escaping those that are not marked safe """
    return format_html_join(mark_safe(separator), '{}', ((part,) for part in parts))


# What reserved orders hold of a stock row's supplier: their quantity and ids, see Order.reserved_quantities()
RESERVED_ITEMS = OrderItem.objects.filter(
    order__status=Order.STATUS_RESERVED, product=OuterRef('product'), order__reserve_supplier=OuterRef('supplier'),
).order_by().values('product')
# What product_stock_view() reads of a product. A list prefetches them for all its products, see ProductChangeList.
STOCK_PREFETCH = (
    Prefetch('stock_items', queryset=Stock.objects.select_related('supplier').annotate(
        reserved=Subquery(RESERVED_ITEMS.annotate(total=Sum('quantity')).values('total')),
        reserved_orders=Subquery(RESERVED_ITEMS.annotate(ids=ArrayAgg('order_id', distinct=True, order_by='order_id')).values('ids')),
    )),
    'set_constituents',
)


def changelist_link(order_ids):
    """ The order list of these orders, whatever their status """
    return f"{reverse('admin:shop_order_changelist')}?id__in={','.join(map(str, order_ids))}&status=all"


def stock_row(stock):
    """ HTML of a supplier's stock: its quantity, correction and what reserved orders hold, linked to them """
    quantity = floatformat(stock.quantity)
    if stock.quantity == 0:
        quantity = format_html('<span style="color: var(--error-fg)">{}</span>', quantity)
    correction = ''
    if stock.correction != 0.0:
        added = stock.correction > 0.0
        correction = format_html('<span class="sw-c" style="--c: {}" title="{}">{}{}</span>', '#090' if added else 'var(--error-fg)',
                                 stock.reason, '+' if added else '', floatformat(stock.correction))
    reserved = ''
    if getattr(stock, 'reserved', None):
        reserved = format_html('<a href="{}" class="sw-c" style="--c: magenta" title="резерв">&minus;{}</a>',
                               changelist_link(stock.reserved_orders), floatformat(stock.reserved))
    return format_html('{}:&nbsp;{}{}{}<br/>', stock.supplier.code, quantity, correction, reserved)


def product_stock_view(product, order=None):
    """
    HTML of the product's stock for the admin: the quantity, correction and reservations at each supplier shown in
    orders, and in an order, how many other orders in progress hold the product, linked. A reserved order shows
    its own supplier alone, as the reservation holds nothing else. A set shows the stock counted.
    """
    prefetch_related_objects([product], *STOCK_PREFETCH)  # nothing more when a list prefetched them
    parts = []
    if not product.set_constituents.all():
        reserved = order is not None and order.status == Order.STATUS_RESERVED and order.reserve_supplier_id is not None
        if reserved:
            stocks = [stock for stock in product.stock_items.all() if stock.supplier_id == order.reserve_supplier_id]
        else:
            stocks = sorted((stock for stock in product.stock_items.all() if stock.supplier.show_in_order),
                            key=lambda stock: (stock.supplier.order, stock.supplier.pk))
        if stocks:
            if order is None:
                parts.append(format_html('<span style="color: var(--link-hover-color)">{}</span><br/>', floatformat(product.num)))
            parts.extend(stock_row(stock) for stock in stocks)
        else:
            parts.append(mark_safe('<span style="color: var(--error-fg)">отсутствует</span><br/>'))
        if order and not reserved:
            items = OrderItem.objects.filter(
                product=product,
                order__status__in=Order.HOLDING_STATUSES,  # as in Product.get_stocks()
            ).exclude(order=order).values_list('order_id', 'quantity')
            if items:
                ordered = 0
                ids = [order.id]
                for order_id, quantity in items:
                    ids.append(order_id)
                    ordered = ordered + quantity
                parts.append(format_html('<a href="{}" style="color: var(--link-hover-color)">Зак:&nbsp;{}<br/></a>', changelist_link(ids), floatformat(ordered)))
    else:
        parts.append(floatformat(product.instock))
    return join_html(parts)
