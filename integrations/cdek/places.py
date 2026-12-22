"""
CDEK's cities and the points where buyers take their parcels, for the checkout's choice of the delivery
(sewingworld/api/checkout.py), through the account of the order's seller. They are the same for every account of an
environment, and CDEK asks to read its points again daily, so the cache keeps the lists of an environment for a day.
A point the buyer chose is read again from CDEK rather than taken from the cache or from the buyer.
"""
import hashlib

from django.core.cache import cache

from shop.models import Shipment

from .client import request

KEPT_FOR = 24 * 60 * 60  # seconds
SUGGESTED = 10  # cities that a search suggests at most
QUERY_LENGTH = 100
COUNTRY = 'RU'  # the shops don't deliver abroad
# CDEK's types of the points of each mode
POINT_TYPES = {Shipment.MODE_OFFICE: 'PVZ', Shipment.MODE_POSTAMAT: 'POSTAMAT'}
POINT_MODES = {kind: mode for mode, kind in POINT_TYPES.items()}
# CDEK's point codes are short; one longer than a shipment keeps can't be chosen, a cut code would be another point's
CODE_LENGTH = Shipment._meta.get_field('point_code').max_length


def cache_key(account, *parts):
    environment = 'test' if account.test else 'production'
    return f'cdek:{environment}:' + hashlib.sha256(':'.join(map(str, parts)).encode()).hexdigest()[:32]


def listed(reply):
    """ The objects of a reply that lists them; CDEK answers a search that finds nothing with an empty list """
    return [item for item in reply if isinstance(item, dict)] if isinstance(reply, list) else []


def cities(account, query):
    """ The cities whose names start with the query, [{'code', 'name'}] with CDEK's full name, which names the region """
    query = ' '.join(query.split())[:QUERY_LENGTH]
    if not query:
        return []
    key = cache_key(account, 'cities', query.casefold())
    found = cache.get(key)
    if found is None:
        reply = request(account, 'GET', '/v2/location/suggest/cities', query={'name': query, 'country_code': COUNTRY})
        found = [{'code': city['code'], 'name': city['full_name']} for city in listed(reply)
                 if isinstance(city.get('code'), int) and isinstance(city.get('full_name'), str)][:SUGGESTED]
        cache.set(key, found, KEPT_FOR)
    return found


def city(account, code):
    """ The city of the code, {'code', 'name'} with its own name, or None when CDEK has none in Russia """
    for found in listed(request(account, 'GET', '/v2/location/cities', query={'code': code, 'country_codes': COUNTRY})):
        if found.get('code') == code and found.get('country_code') == COUNTRY and isinstance(found.get('city'), str):
            return {'code': code, 'name': found['city']}
    return None


def described(point):
    """
    The point as the checkout shows it, or None for one where buyers can't take parcels now (closed, of another type
    or for handing parcels over only) or that is abroad
    """
    location = point.get('location')
    mode = POINT_MODES.get(point.get('type'))
    if (mode is None or point.get('status') != 'ACTIVE' or not point.get('is_handout') or not isinstance(location, dict)
            or location.get('country_code') != COUNTRY or not isinstance(point.get('code'), str)
            or not 0 < len(point['code']) <= CODE_LENGTH):
        return None
    return {
        'code': point['code'],
        'mode': mode,
        'name': point.get('name') or point['code'],
        'city_code': location.get('city_code'),
        'city': location.get('city') or '',
        'postal_code': location.get('postal_code') or '',
        'address': location.get('address') or '',
        'work_time': point.get('work_time') or '',
        'note': point.get('address_comment') or '',
        'latitude': location.get('latitude'),
        'longitude': location.get('longitude'),
    }


def points(account, city_code, mode):
    """ The city's pickup points or parcel lockers, by the mode, where buyers can take parcels, as described() gives them """
    key = cache_key(account, 'points', city_code, mode)
    found = cache.get(key)
    if found is None:
        reply = request(account, 'GET', '/v2/deliverypoints', query={
            'city_code': city_code, 'type': POINT_TYPES[mode], 'is_handout': 'true', 'country_code': COUNTRY,
        })
        found = [point for point in map(described, listed(reply))
                 if point is not None and (point['city_code'], point['mode']) == (city_code, mode)]
        cache.set(key, found, KEPT_FOR)
    return found


def point(account, code):
    """ The point of the code, read from CDEK, as described() gives it, or None """
    for found in listed(request(account, 'GET', '/v2/deliverypoints', query={'code': code, 'country_code': COUNTRY})):
        if found.get('code') == code:
            return described(found)
    return None
