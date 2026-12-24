"""
The city that a buyer's IP address points to: a hint for the managers while an order has no city, such as one whose
buyer left the checkout before giving it.

The hint is kept in order.meta[META_KEY], never in order.city: an order gets registered before its buyer is asked for
the city, and the checkout takes a filled one for the buyer's answer (missing_details() in sewingworld/api/checkout.py,
the storefronts' steps). About one hint in three is wrong, by the measure of December 2026, more often away from Moscow.

The addresses are looked up in a file on this server, settings.IP_CITIES_FILE, and go to no outside service; the order
doesn't keep them. The file is the free edition of Sypex Geo City (https://sypexgeo.net), which
shop.tasks.update_ip_cities downloads weekly. It has IPv4 only, as the sites do, and lists Crimea as Ukraine, so buyers
there get no hint. Without the file, or with a broken one, orders are registered without hints.
"""
import logging
import os
import shutil
import tempfile

from ipaddress import ip_address
from pathlib import Path
from zipfile import ZipFile

from django.conf import settings

from pysyge import GeoLocator
from pysyge.pysyge import MODE_MEMORY

log = logging.getLogger('shop')

META_KEY = 'ipCity'
URL = 'https://sypexgeo.net/files/SxGeoCity_utf8.zip'
MEMBER = 'SxGeoCity.dat'
MAX_SIZE = 200 * 1024 * 1024  # of the unpacked file, five times its size in 2026
COUNTRY = 'RU'  # the shops don't deliver abroad, and a foreign address is mostly a VPN's
PROBE = '77.88.8.8'  # Yandex's public DNS server: a database that knows no Russian city for it is broken


def lookup(path, address):
    """ The Russian city of the IPv4 address by the database, in Russian, or None """
    # Read whole for each lookup, which takes 10 ms, rather than kept in every worker: orders are few. pysyge's default
    # mode, which reads parts of the file, gives a wrong city for 2% of the addresses (1.2.1).
    found = GeoLocator(str(path), MODE_MEMORY).get_location(str(address))
    return found['city'] or None if found and found['country_iso'] == COUNTRY else None


def city_of(address):
    """ The Russian city that the address points to, or None. Never fails: an order doesn't depend on it. """
    try:
        ip = ip_address(address)
    except ValueError:
        return None
    if ip.version != 4 or not ip.is_global:
        return None
    try:
        return lookup(settings.IP_CITIES_FILE, ip)
    except FileNotFoundError:  # not downloaded yet
        return None
    except Exception:
        log.exception('City lookup by IP failed')
        return None


def order_meta(user, address):
    """ What a new order of the buyer at the address keeps in its meta: the hint, unless their profile has a city """
    city = None if user.city.strip() else city_of(address)
    return {META_KEY: city} if city else {}


def hint(order):
    """ The city to show the managers, or None once the order has one """
    return None if order.city.strip() else (order.meta or {}).get(META_KEY)


def install(archive):
    """ Puts the database of the downloaded zip archive, a file object, in place of the current one if it works """
    target = Path(settings.IP_CITIES_FILE)
    target.parent.mkdir(exist_ok=True)
    with ZipFile(archive) as files, files.open(MEMBER) as source:
        if files.getinfo(MEMBER).file_size > MAX_SIZE:
            raise ValueError(f'{MEMBER} is larger than {MAX_SIZE} bytes')
        handle, unpacked = tempfile.mkstemp(prefix=f'{target.name}.', dir=target.parent)
        try:
            with open(handle, 'wb') as file:
                shutil.copyfileobj(source, file)
            if lookup(unpacked, PROBE) is None:
                raise ValueError(f'{MEMBER} knows no city for {PROBE}')
            os.replace(unpacked, target)  # at once: orders look cities up meanwhile
        except BaseException:
            os.unlink(unpacked)
            raise
