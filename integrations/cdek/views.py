import json
import logging

from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST
from kombu.exceptions import OperationalError

from shop.models import CdekAccount, Shipment

from .tasks import READ_STATES, WEBHOOK_TYPE, parse_uuid, sync_shipment

logger = logging.getLogger('cdek')


# CDEK's posts of its orders' statuses to an account's webhook (tasks.renew_webhook()), with the account's token in the
# `token` query parameter: nginx logs the path of /integrations/ only. CDEK doesn't sign them, so a post only queues a
# sync of the shipment, which reads the order from CDEK. Any post that the token admits is answered 200 OK, as CDEK
# stops posting to an address whose answers fail; only one that can't be queued fails, and the poll catches up.
@csrf_exempt
@require_POST
@sensitive_variables()
def webhook(request):
    token = request.GET.get('token', '')
    account = CdekAccount.objects.filter(enabled=True, webhook_token=token).only('webhook_token').first() if token else None
    if account is None or not constant_time_compare(token, account.webhook_token):
        return HttpResponseForbidden()
    try:
        data = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest()
    if not isinstance(data, dict):
        return HttpResponseBadRequest()
    if data.get('type') != WEBHOOK_TYPE:
        return HttpResponse()
    uuid = parse_uuid(data.get('uuid'))
    if uuid is None:
        return HttpResponseBadRequest()
    shipment_id = (Shipment.objects.filter(account=account, uuid=uuid, state__in=READ_STATES)
                   .values_list('pk', flat=True).first())
    if shipment_id is not None:
        try:
            sync_shipment.apply_async((shipment_id,), retry=False)
        except OperationalError:
            logger.error('Could not queue the sync of CDEK shipment %s', shipment_id)
            return HttpResponse(status=503)
    return HttpResponse()
