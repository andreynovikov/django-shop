"""
What CDEK charges for an order's delivery: the cheapest and the fastest of the tariffs, whatever their group, that
bring its boxes from the point where the seller hands parcels over to the pickup point or the door. The tariff list
leaves VAT and insurance out, so the tariffs chosen are priced one by one, insured for the whole price of the goods.
"""
from decimal import Decimal
from typing import NamedTuple

from shop.models import Shipment

from . import places
from .client import ShippingError, request
from .packages import measures, packed
from .pricing import buyer_prices

ONLINE_STORE = 1  # CDEK's type of orders, of a contract with an online store
# CDEK's delivery modes from a point where we hand parcels over (appendix 15 of its API's description)
DELIVERY_MODES = {Shipment.MODE_DOOR: 3, Shipment.MODE_OFFICE: 4, Shipment.MODE_POSTAMAT: 7}
NO_POINT = 'укажите ПВЗ отгрузки в аккаунте СДЭК продавца'


class Quote(NamedTuple):
    tariff_code: int
    tariff_name: str
    quoted_cost: Decimal
    price_prepaid: Decimal
    price_cod: Decimal
    period_min: int
    period_max: int


def shipment_point(account, order):
    """ The code of the point where the order is handed over: its warehouse's, or the account's """
    code = (order.wirehouse.cdek_point if order.wirehouse_id else '') or account.shipment_point
    if not code:
        raise ShippingError(NO_POINT)
    return code


def route(account, order, destination):
    """ The route and the places of the order, as CDEK's calculator takes them """
    packages = [measures(place) for place in packed(order)]
    sender = shipment_point(account, order)
    sender_city = places.reception_city(account, sender)
    if sender_city is None:
        raise ShippingError(f'СДЭК не принимает посылки в пункте {sender}')
    fields = {'type': ONLINE_STORE, 'shipment_point': sender, 'from_location': {'code': sender_city},
              'to_location': {'code': destination['city_code']}, 'packages': packages}
    if destination['point_code']:
        fields['delivery_point'] = destination['point_code']
    return fields


def tariffs(account, fields, mode):
    """ The tariffs of the mode on the route, as CDEK lists them """
    reply = request(account, 'POST', '/v2/calculator/tarifflist', data=fields)
    found = reply.get('tariff_codes') if isinstance(reply, dict) else None
    return [tariff for tariff in places.listed(found) if tariff.get('delivery_mode') == DELIVERY_MODES[mode]]


def chosen(found):
    """ The cheapest tariff and the fastest, one when it is both """
    cheapest = min(found, key=lambda tariff: (tariff['delivery_sum'], tariff['period_max'], tariff['tariff_code']))
    fastest = min(found, key=lambda tariff: (tariff['period_max'], tariff['delivery_sum'], tariff['tariff_code']))
    return [cheapest] if fastest['period_max'] == cheapest['period_max'] else [cheapest, fastest]


def quotes(account, order, destination, region_code, tariff_code=None):
    """
    The quotes of the cheapest and the fastest tariff, or of the tariff of the code alone, for the destination, the
    fields of a shipment, in the region
    """
    fields = route(account, order, destination)
    found = tariffs(account, fields, destination['mode'])
    if tariff_code is not None:
        found = [tariff for tariff in found if tariff['tariff_code'] == tariff_code]
    if not found:
        raise ShippingError('СДЭК не возит такие места по этому направлению')
    insurance = [{'code': 'INSURANCE', 'parameter': f'{order.products_price:.0f}'}]
    result = []
    for tariff in found if tariff_code is not None else chosen(found):
        priced = request(account, 'POST', '/v2/calculator/tariff',
                         data={**fields, 'tariff_code': tariff['tariff_code'], 'services': insurance})
        cost = Decimal(str(priced['total_sum']))
        result.append(Quote(tariff['tariff_code'], tariff['tariff_name'], cost, *buyer_prices(order, cost, region_code),
                            priced['period_min'], priced['period_max']))
    return result
