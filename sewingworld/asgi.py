"""
ASGI entry of the admin's instant notices, which nginx passes /admin/events/ to (sewingworld/admin_events.py). The
rest of the site runs under uWSGI, see sewingworld/wsgi.py.
"""
import os

from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sewingworld.settings")

# The process serves event streams only. Like the Celery workers (sewingworld/celery.py) it starts no django_prometheus
# exporter, whose ports (PROMETHEUS_METRICS_EXPORT_PORT_RANGE) are for the uWSGI workers: taking one on a restart would
# leave a worker without one, and Prometheus would scrape this process in its place.
settings.PROMETHEUS_METRICS_EXPORT_PORT = None
settings.PROMETHEUS_METRICS_EXPORT_PORT_RANGE = None
# Django runs the sync code of each ASGI request in a thread of its own, and a thread's connection kept for reuse
# (CONN_MAX_AGE) is never reused: it stays open, idle, until the garbage collector finds it. Admin pages open streams
# often enough that such connections took the database server's last slots.
settings.DATABASES['default']['CONN_MAX_AGE'] = 0

application = get_asgi_application()
