"""
The client of CDEK's API: request() sends a request with the account's token, which token() gets and keeps in the
cache. CDEK's refusal raises CdekError with its messages; a reply whose status health.retryable() accepts raises the
HTTPError, an OSError, which the tasks retry.
"""
import hashlib
import json
import logging
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.cache import cache
from django.views.decorators.debug import sensitive_variables

from shop.health import IntegrationFailure, read_body, retryable
from shop.models import Order

logger = logging.getLogger('cdek')

PRODUCTION = 'https://api.cdek.ru'
TEST = 'https://api.edu.cdek.ru'
TIMEOUT = 15  # seconds
# A token is taken for this much less than it lives, so that none expires on its way to CDEK
TOKEN_MARGIN = 60
# CDEK's codes of an order or another entity that it doesn't know
NOT_FOUND = {'v2_entity_not_found', 'v2_order_not_found', 'v2_entity_not_found_im_number'}
# CDEK's code of an order that it knows, but of another contract than the account's
FORBIDDEN = 'v2_entity_forbidden'


class ShippingError(Exception):
    """ What keeps an order from shipping by CDEK on our side, such as a missing weight; its text is for staff """


class CdekError(IntegrationFailure):
    """ CDEK refused the request: its messages, the HTTP status, the reply's body and CDEK's codes of the errors """
    def __init__(self, message, status=None, body=None, codes=()):
        super().__init__(message, status, body)
        self.codes = tuple(codes)

    @property
    def not_found(self):
        return bool(NOT_FOUND.intersection(self.codes))

    @property
    def forbidden(self):
        return FORBIDDEN in self.codes


def seller_account(order):
    """ The enabled CDEK account of the order's seller, or None """
    account = getattr(order.seller, 'cdek_account', None) if order.seller_id else None
    return account if account is not None and account.enabled else None


def ships_by_cdek(order):
    """ Whether the order ships by CDEK through its seller's account; a marketplace ships its orders itself """
    return (order.delivery == Order.DELIVERY_CDEK and not (order.integration_id and order.integration.uses_api)
            and seller_account(order) is not None)


def reply_errors(data):
    """
    CDEK's messages and codes of the errors in a reply: those of its requests, {"requests": [{"state": "INVALID",
    "errors": [{"code", "message"}]}]}, as CDEK answers (the API's description puts them at the top, where they are
    taken too), or the token's {"error", "error_description"}
    """
    if not isinstance(data, dict):
        return [], []
    found = []
    for holder in [data, *(data.get('requests') if isinstance(data.get('requests'), list) else [])]:
        listed = holder.get('errors') if isinstance(holder, dict) else None
        if isinstance(listed, list):
            found.extend(error for error in listed if isinstance(error, dict))
    if found:
        return ([str(error['message']) for error in found if error.get('message')],
                [str(error['code']) for error in found if error.get('code')])
    if data.get('error'):
        return [str(data.get('error_description') or data['error'])], [str(data['error'])]
    return [], []


def errors(body):
    """ reply_errors() of a reply's text """
    try:
        return reply_errors(json.loads(body))
    except ValueError:
        return [], []


def base_url(account):
    return TEST if account.test else PRODUCTION


@sensitive_variables()
def send(account, method, path, *, query=None, data=None, form=None, token=None, raw=False):
    """
    The JSON of CDEK's reply to the request, or None for an empty one, see the module's description for errors. raw
    gives the reply's body as it is, that of a file.
    """
    url = base_url(account) + path
    if query:
        url = f'{url}?{urlencode(query)}'
    headers = {'Accept': '*/*' if raw else 'application/json'}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers['Content-Type'] = 'application/json'
    elif form is not None:
        body = urlencode(form).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    if token is not None:
        headers['Authorization'] = f'Bearer {token}'
    try:
        with urlopen(Request(url, body, headers, method=method), timeout=TIMEOUT) as response:
            reply = response.read()
    except HTTPError as error:
        if retryable(error.code):
            raise
        text = read_body(error)
        messages, codes = errors(text)
        logger.warning('CDEK refused %s %s with HTTP %s for account %s: %s', method, path, error.code, account.pk, text)
        raise CdekError('; '.join(messages) or f'Ошибка СДЭК (HTTP {error.code})', status=error.code, body=text, codes=codes) from error
    if raw:
        return reply
    return json.loads(reply) if reply.strip() else None


def token_key(account):
    """ The cache key of the account's token, which changes with its keys """
    keys = hashlib.sha256(f'{account.test}:{account.client_id}:{account.client_secret}'.encode()).hexdigest()[:24]
    return f'cdek:token:{account.pk}:{keys}'


@sensitive_variables()
def token(account, renew=False):
    """ The account's access token, from the cache unless it is to be renewed """
    key = token_key(account)
    if not renew:
        cached = cache.get(key)
        if cached:
            return cached
    # In the body rather than the query that the API's description names, as CDEK's own widget sends them, so that the
    # secret stays out of addresses that get logged
    reply = send(account, 'POST', '/v2/oauth/token',
                 form={'grant_type': 'client_credentials', 'client_id': account.client_id, 'client_secret': account.client_secret})
    access = reply.get('access_token') if isinstance(reply, dict) else None
    if not isinstance(access, str) or not access:
        raise CdekError('СДЭК не выдал токен', body=json.dumps(reply)[:200])
    try:
        lifetime = int(reply.get('expires_in') or 3600)
    except (TypeError, ValueError):
        lifetime = 3600
    cache.set(key, access, max(lifetime - TOKEN_MARGIN, 1))
    return access


@sensitive_variables()
def request(account, method, path, **kwargs):
    """ send() with the account's token; a token that CDEK no longer takes is renewed once """
    access = token(account)
    try:
        return send(account, method, path, token=access, **kwargs)
    except CdekError as error:
        if error.status != 401:
            raise
    return send(account, method, path, token=token(account, renew=True), **kwargs)
