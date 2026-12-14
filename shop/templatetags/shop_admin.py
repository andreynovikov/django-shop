from django import template

from shop.admin.product import product_stock_view

register = template.Library()


@register.simple_tag
def product_stock(product, order=None):
    return product_stock_view(product, order)


@register.simple_tag
def get_alert_orders(orders):
    """ The orders with an alert among those of the list (its root queryset), which the staff member may see """
    return orders.filter(alert__gt='').prefetch_related(None).only('pk', 'alert').order_by('-id')
