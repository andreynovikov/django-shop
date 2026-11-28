"""
Alerts of Grafana, through its webhook contact point, to the alerts channel in Telegram (TELEGRAM_ALERTS_CHAT).
Grafana's own Telegram contact point drops what it fails to post within a few attempts; the alerts queued here are
retried by notify_alerts until they are outdated. Its Watchdog rule, which always fires, beats at a webhook of its
own, which posts nothing: shop/health.py raises a problem when the beats stop. Grafana sends GRAFANA_WEBHOOK_TOKEN as
"Authorization: Bearer <token>". See "Grafana alerts" in deploy/README.md.
"""
import hmac
import json
import logging

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from kombu.exceptions import OperationalError

from shop import health
from shop.tasks.admin import notify_alerts

log = logging.getLogger('shop')

# The alertname of the rule that always fires, see deploy/ansible/roles/server/files/grafana
WATCHDOG = 'Watchdog'


@sensitive_variables('token', 'authorization')
def authorized(request):
    """ Whether the request carries the token. An unset token, empty, matches nothing. """
    token = settings.GRAFANA_WEBHOOK_TOKEN
    authorization = request.headers.get('Authorization', '')
    return bool(token) and hmac.compare_digest(authorization.encode(), f'Bearer {token}'.encode())


def alert_text(payload):
    """
    The text of the notification: the message that Grafana renders with its notification templates, as for its
    Telegram contact point, or its title, or, from a custom payload without either, the payload itself
    """
    if isinstance(payload, dict):
        for key in ('message', 'title'):
            if isinstance(payload.get(key), str) and payload[key].strip():
                return payload[key].strip()
    return json.dumps(payload, ensure_ascii=False, indent=1)


@csrf_exempt
@require_POST
def alert(request):
    """
    /integrations/grafana/: queues the notification for the alerts channel. A refusal of 5xx makes Grafana try again;
    once queued, the alert is notify_alerts' to deliver.
    """
    if not authorized(request):
        return HttpResponseForbidden()
    if not settings.TELEGRAM_ALERTS_CHAT:
        return HttpResponse('TELEGRAM_ALERTS_CHAT is not set', status=503, content_type='text/plain')
    try:
        payload = json.loads(request.body)
    except ValueError:  # not JSON or not UTF-8
        return HttpResponseBadRequest()
    if watchdog_only(payload):
        # The beat goes to its own webhook, but Grafana routes a rule's first alerts by the policies until it has
        # made the rule's own route
        if beats(payload):
            health.record_success(None, health.GRAFANA)
        return HttpResponse(status=204)
    try:
        notify_alerts.delay(alert_text(payload), timezone.now().isoformat())
    except OperationalError:  # the broker is down: Grafana tries again
        log.exception('Grafana alert not queued')
        return HttpResponse('Not queued', status=503, content_type='text/plain')
    return HttpResponse(status=204)


def _alerts(payload):
    alerts = payload.get('alerts') if isinstance(payload, dict) else None
    return [item for item in alerts if isinstance(item, dict)] if isinstance(alerts, list) else []


def _is_watchdog(item):
    return isinstance(item.get('labels'), dict) and item['labels'].get('alertname') == WATCHDOG


def beats(payload):
    """ Whether the notification has the Watchdog firing; its resolution, or another alert, isn't a beat """
    return any(item.get('status') == 'firing' and _is_watchdog(item) for item in _alerts(payload))


def watchdog_only(payload):
    """ Whether the notification is the Watchdog's and nothing else, which never goes to the alerts channel """
    alerts = _alerts(payload)
    return bool(alerts) and all(_is_watchdog(item) for item in alerts)


@csrf_exempt
@require_POST
def watchdog(request):
    """ /integrations/grafana/watchdog/: a beat of the Watchdog rule is the success of health.GRAFANA """
    if not authorized(request):
        return HttpResponseForbidden()
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest()
    if beats(payload):
        health.record_success(None, health.GRAFANA)
    return HttpResponse(status=204)
