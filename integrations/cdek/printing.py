"""
CDEK's printed forms of registered shipments, as PDF: the waybills that go with the parcels and the labels to stick on
their places. CDEK makes a form within seconds of the request, while the staff member who asked for it waits.
"""
import time

from .client import ShippingError, request
from .tasks import entity_of

# The forms by their names in the admin's URLs: where CDEK takes the request, and its options
FORMS = {
    'waybill': ('/v2/print/orders', {}),
    'label': ('/v2/print/barcodes', {'format': 'A6'}),
}
MAX_ORDERS = 100  # in a form
PAUSE = 1  # seconds between the readings of the form's state
READINGS = 20


def print_form(account, name, uuids):
    """ The PDF of the form with the CDEK orders of the account """
    path, options = FORMS[name]
    if len(uuids) > MAX_ORDERS:
        raise ShippingError(f'СДЭК печатает не больше {MAX_ORDERS} заказов за раз')
    asked = entity_of(request(account, 'POST', path, data={'orders': [{'order_uuid': str(uuid)} for uuid in uuids], **options}),
                      'СДЭК не принял запрос на печать')
    for _ in range(READINGS):
        time.sleep(PAUSE)
        form = entity_of(request(account, 'GET', f'{path}/{asked["uuid"]}'))
        states = {status.get('code') for status in form.get('statuses') or [] if isinstance(status, dict)}
        if 'READY' in states:
            return request(account, 'GET', f'{path}/{asked["uuid"]}.pdf', raw=True)
        if 'INVALID' in states:
            raise ShippingError('СДЭК не смог напечатать эти заказы')
    raise ShippingError('СДЭК не успел подготовить печатную форму, попробуйте ещё раз')
