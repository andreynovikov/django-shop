"""
What the buyer pays for the delivery by CDEK, by the shops' rule, the same on every site:

- an order with a product of the sales action "Бесплатная доставка" ships free, however it is paid, except to
  Kaliningrad and beyond the Urals: there it is free only when prepaid, and costs 3 % of its goods paid on delivery;
- any other order costs CDEK's price.

Prices are rounded up to 10 roubles. They are what the order's page suggests: a manager may give another.
"""
from decimal import ROUND_CEILING, Decimal

from shop.models import Order, OrderItem

FREE_DELIVERY = 'free_delivery'  # the action's slug
FAR_SHARE = Decimal('0.03')
STEP = Decimal(10)
# CDEK's codes of the regions that count as far
FAR_REGIONS = frozenset({
    38,  # Калининградская область
    # Уральский федеральный округ: Курганская, Свердловская, Тюменская, Челябинская области, Югра, Ямал
    28, 24, 52, 3, 11, 6,
    # Сибирский: Алтай, Тыва, Хакасия, Алтайский и Красноярский края, Иркутская, Кемеровская, Новосибирская, Омская,
    # Томская области
    25, 75, 74, 2, 13, 4, 54, 23, 15, 53,
    # Дальневосточный: Бурятия, Якутия, Забайкальский, Камчатский, Приморский, Хабаровский края, Амурская, Магаданская,
    # Сахалинская области, Еврейская АО, Чукотка
    12, 10, 49, 55, 18, 14, 56, 59, 20, 76, 83,
})


def rounded(price):
    return (price / STEP).to_integral_value(rounding=ROUND_CEILING) * STEP


def paid_on_delivery(order):
    """ Whether CDEK collects the order's price from the buyer """
    return order.payment == Order.PAYMENT_COD and not order.paid


def ships_free(order):
    """ Whether a product of the order has free delivery, which makes the whole order's free """
    return OrderItem.objects.filter(order=order, quantity__gt=0, product__sales_actions__slug=FREE_DELIVERY,
                                    product__sales_actions__active=True).exists()


def suggested_price(order, quote):
    """
    Which of the prices of a quote, or of the shipment that keeps it, the order's payment takes, or None while the
    payment isn't agreed and they differ
    """
    if paid_on_delivery(order):
        return quote.price_cod
    if order.payment == Order.PAYMENT_UNKNOWN and not order.paid and quote.price_prepaid != quote.price_cod:
        return None
    return quote.price_prepaid


def buyer_prices(order, cost, region_code):
    """ What the buyer pays for the delivery that CDEK charges cost for: (prepaid, paid on delivery) """
    if not ships_free(order):
        return rounded(cost), rounded(cost)
    if region_code in FAR_REGIONS:
        return Decimal(0), rounded(order.products_price * FAR_SHARE)
    return Decimal(0), Decimal(0)
