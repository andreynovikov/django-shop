"""
What the checkout offers the buyer of a new order for its delivery by CDEK without a manager (sewingworld/api/checkout.py):
the cheapest tariff and the fastest, with what the delivery costs by each way of payment that the order can have.

Only an order that is packed in a known way is priced so: a single unit of one product whose weight and size are known
and which has no side over MAX_SIDE. A manager prices the others, as the notice tells the buyer.
"""
import logging
from decimal import Decimal
from typing import NamedTuple

from integrations.yookassa import has_account
from shop.models import Order

from . import places
from .client import CdekError, ShippingError
from .packages import DIMENSIONS, boxes_of, suggested_box
from .pricing import ships_free
from .quotes import Quote, quotes

logger = logging.getLogger('cdek')

MAX_SIDE = 70  # cm
SPECIAL_PACKING = ('В заказе есть негабаритный товар или требуется особая упаковка. С Вами свяжется менеджер и предложит '
                   'варианты и стоимость доставки.')
PRICED_BY_MANAGER = 'Стоимость доставки сообщит менеджер.'


class Offer(NamedTuple):
    """ A tariff with the price of the delivery by each way of payment, None for one that the order can't have """
    quote: Quote
    price_card: Decimal | None
    price_cod: Decimal | None

    def price(self, payment):
        return {Order.PAYMENT_CARD: self.price_card, Order.PAYMENT_COD: self.price_cod}.get(payment)


def packing_notice(order):
    """ The notice of an order that only a manager can tell the packing of, '' for one that can be priced """
    boxes, items = boxes_of(order)
    if not boxes and len(items) == 1 and items[0].quantity == 1:  # boxes are of a manager who is at it already
        box = suggested_box(order, items)
        if box is not None and all(getattr(box, side) <= MAX_SIDE for side in DIMENSIONS):
            return ''
    return SPECIAL_PACKING


def cheapest_and_fastest(order, found):
    """
    The tariffs of the found ones that the buyer chooses from, one when the cheapest is the fastest too. Where the
    buyer's price doesn't depend on the tariff the shop pays for it: the cheapest alone.
    """
    if ships_free(order):
        return found[:1]
    cheapest = min(found, key=lambda quote: (quote.price_prepaid, quote.period_max, quote.quoted_cost))
    fastest = min(found, key=lambda quote: (quote.period_max, quote.price_prepaid, quote.quoted_cost))
    return [cheapest] if fastest.period_max == cheapest.period_max else [cheapest, fastest]


def offers(account, order, destination, region_code, takes_cash):
    """
    (the offers for the destination, the fields of a shipment, in the region, the notice that is there instead of
    them). takes_cash tells whether the pickup point takes cash on delivery; the city may have a limit of it. A failure
    of the network is raised, as an OSError.
    """
    notice = packing_notice(order)
    if notice:
        return [], notice
    try:
        found = cheapest_and_fastest(order, quotes(account, order, destination, region_code, kept=True))
    except (ShippingError, CdekError) as error:
        logger.warning('No delivery price for the buyer of order %s: %s', order.pk, error)
        return [], PRICED_BY_MANAGER
    city = places.city(account, destination['city_code']) if takes_cash else None
    card = has_account(order)
    offered = [Offer(quote, quote.price_prepaid if card else None,
                     quote.price_cod if city and places.within_limit(city, order.products_price + quote.price_cod) else None)
               for quote in found]
    offered = [offer for offer in offered if (offer.price_card, offer.price_cod) != (None, None)]
    return offered, '' if offered else PRICED_BY_MANAGER
