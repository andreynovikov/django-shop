"""
What CDEK charges for an order's delivery by each of the tariffs, whatever their group, that bring its boxes from the
point where the seller hands parcels over to the pickup point or the door. The tariff list has their names and modes but
leaves VAT and insurance out, so CDEK is also asked for the prices with the insurance for the whole price of the goods.
"""
import json
from decimal import Decimal
from typing import NamedTuple

from django.core.cache import cache

from shop.models import Shipment

from . import places
from .client import CdekError, ShippingError, request
from .packages import measures, packed
from .pricing import buyer_prices

ONLINE_STORE = 1  # CDEK's type of orders, of a contract with an online store
# CDEK's delivery modes from a point where we hand parcels over (appendix 15 of its API's description)
DELIVERY_MODES = {Shipment.MODE_DOOR: 3, Shipment.MODE_OFFICE: 4, Shipment.MODE_POSTAMAT: 7}
KEPT_FOR = 30 * 60  # seconds that a buyer's prices last, from being shown to being chosen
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


def insured(account, fields, insurance):
    """ {a tariff's code: its price and days with VAT and the insurance, or the "errors" that keep it from the order} """
    reply = request(account, 'POST', '/v2/calculator/tariffAndService', data={**fields, 'services': insurance})
    found = reply.get('tariff_codes') if isinstance(reply, dict) else None
    return {int(tariff['tariff_code']): tariff['result'] for tariff in places.listed(found)}  # codes in this reply are text


def costs(account, fields, insurance, mode):
    """
    CDEK's price of every tariff of the mode, [(code, name, price, days from, days to)]. A tariff that can't be insured,
    as that of groupage, isn't one of them.
    """
    found = tariffs(account, fields, mode)
    if not found:
        raise ShippingError('СДЭК не возит такие места по этому направлению')
    prices = insured(account, fields, insurance)
    result, refusals = [], []
    for tariff in found:
        priced = prices.get(tariff['tariff_code'], {})
        if priced.get('total_sum') is None:
            refusals.extend(error['message'] for error in places.listed(priced.get('errors')) if error.get('message'))
            continue
        result.append((tariff['tariff_code'], tariff['tariff_name'], Decimal(str(priced['total_sum'])),
                       priced['period_min'], priced['period_max']))
    if not result:
        raise CdekError('; '.join(dict.fromkeys(refusals)) or 'нет цены ни одного тарифа')
    return result


def quotes(account, order, destination, region_code, kept=False):
    """
    The quotes of every tariff for the destination, the fields of a shipment, in the region, the cheapest first. kept
    takes CDEK's prices of the last half an hour, so that a buyer pays those they were shown.
    """
    fields = route(account, order, destination)
    insurance = [{'code': 'INSURANCE', 'parameter': f'{order.products_price:.0f}'}]
    key = places.cache_key(account, 'costs', account.pk, destination['mode'], json.dumps([fields, insurance], sort_keys=True))
    found = cache.get(key) if kept else None
    if found is None:
        found = costs(account, fields, insurance, destination['mode'])
        cache.set(key, found, KEPT_FOR)
    result = [Quote(code, name, cost, *buyer_prices(order, cost, region_code), period_min, period_max)
              for code, name, cost, period_min, period_max in found]
    return sorted(result, key=lambda quote: (quote.quoted_cost, quote.period_max, quote.tariff_code))
