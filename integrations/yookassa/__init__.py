import functools
import threading
from contextlib import contextmanager

import requests

from django.views.decorators.debug import sensitive_variables

from yookassa import Configuration
from yookassa.client import ApiClient

# The SDK's configuration is global to the process, and uWSGI serves requests in several threads of one: without the
# lock, another thread could point it at another shop account between configuring and sending, and the payment would
# be made in another legal entity's shop. Reentrant, so that an exchange may call another.
account_lock = threading.RLock()

# The SDK sends its requests with no timeout (its Configuration.timeout is the backoff of its retries), and an exchange
# holds account_lock: a request that hangs would hold up the process's other exchanges until uWSGI's harakiri (60 s).
# The SDK has no option for it, so its sessions get one here. Its Retry also resends a POST whose answer timed out, as
# many times as it connects (Configuration.max_attempts), which would take a payment's exchange past harakiri: reading
# is not retried here. Connecting and YooKassa's 202 answers still are. The connect timeout, which bounds the TLS
# handshake too, applies to each of api.yookassa.ru's two addresses in turn, so the worst case, three failed connections
# with their backoff (3.6 and 7.2 s) and a fourth that times out reading, is about 47 s. exchange() raises the timeout as
# an OSError.
REQUEST_TIMEOUT = (2, 20)  # seconds to connect, to read


def _session_with_timeout(get_session):
    @functools.wraps(get_session)
    def session_with_timeout(client):
        session = get_session(client)
        session.request = functools.partial(session.request, timeout=REQUEST_TIMEOUT)
        adapter = session.get_adapter('https://')
        adapter.max_retries = adapter.max_retries.new(read=False)  # the read timeout is raised at once
        return session
    return session_with_timeout


ApiClient.get_session = _session_with_timeout(ApiClient.get_session)


@sensitive_variables()
def shop_account(order):
    """
    The YooKassa shop account that takes the order's payments, (account id, secret key): its site's, or its seller's
    when the site has none, or None
    """
    profile = getattr(order.site, 'profile', None)  # RelatedObjectDoesNotExist is an AttributeError
    if profile is not None and profile.yookassa_id:
        return profile.yookassa_id, profile.yookassa_key
    if order.seller is not None and order.seller.yookassa_id:
        return order.seller.yookassa_id, order.seller.yookassa_key
    return None


def has_account(order):
    """ Whether the order's site or seller has a YooKassa shop account to take its payments """
    return shop_account(order) is not None


@sensitive_variables()
def configure_yookassa(order):
    """
    Points the YooKassa SDK, whose configuration is global, at the order's shop account. Exchanges go through
    exchange(), which holds the lock while they run.
    """
    account = shop_account(order)
    if account is None:
        raise ValueError(f'Order {order.pk} has no YooKassa shop account')
    Configuration.account_id, Configuration.secret_key = account


@contextmanager
def order_account(order):
    """
    Keeps the SDK on the shop account of the order for the exchanges with YooKassa within the block, which no other
    thread of the process can make meanwhile. Build what is sent before entering it: a stalled exchange holds up the
    process's other ones until its requests time out (REQUEST_TIMEOUT).
    """
    with account_lock:
        configure_yookassa(order)
        yield


@sensitive_variables()
def exchange(order, call, *args):
    """
    Makes call(*args), an exchange of the SDK's, with the order's shop account. The frames under this one hold the
    account's credentials (urllib3 keeps the request's headers), and error reports show no variables of the frames
    that a decorated function calls: an SDK call outside it would put them in ErrorTrace. The SDK turns a failed
    connection into an AttributeError, which is raised here as the connection's error, an OSError.
    """
    with order_account(order):
        try:
            return call(*args)
        except AttributeError as e:
            if isinstance(e.__context__, requests.RequestException):
                raise e.__context__ from None
            raise
