"""
Settings for tests, they fill in what a checkout without local setup lacks:

    python manage.py test tests --settings=tests.settings

Give the label, without it test discovery also walks into the libraries cloned to the project root.

Tests need a PostgreSQL role that can create databases. DATABASE_URL is taken from the environment, then .env,
and defaults to the current user on the local server, which can be allowed with ALTER ROLE <user> CREATEDB.
"""
import os

import environ

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(TESTS_DIR)

environ.Env.read_env(os.path.join(PROJECT_DIR, '.env'))
for key, value in {
    'SECRET_KEY': 'tests',
    'DATABASE_URL': 'postgres:///shop',
    'CACHE_URL': 'locmemcache://',
    'ALLOWED_HOSTS': '*',
    'ALLOWED_ORIGINS': 'https://shop.test',
    'ROOT_URLCONF': 'sewingworld.urls',
    'CELERY_BROKER_URL': 'memory://',
    'ADMINS': 'admin:admin@shop.test',
    'LOGIN_URL': '/login/',
    'LOGIN_REDIRECT_URL': '/',
    'LOGOUT_URL': '/logout/',
    'DEFAULT_FROM_EMAIL': 'shop@shop.test',
    'SERVER_EMAIL': 'shop@shop.test',
    'CSRF_COOKIE_SAMESITE': 'Lax',
    'SESSION_COOKIE_SAMESITE': 'Lax',
}.items():
    os.environ.setdefault(key, value)

from sewingworld.settings import *  # noqa F401,F403,E402

LOGGING = {'version': 1, 'disable_existing_loggers': False}  # file handlers need logs/

SILENCED_SYSTEM_CHECKS = ['models.E034']  # shop_order_item_serial_number_idx is too long

# Tasks queued by signals, such as on saving an order, must not reach the broker in .env. Celery reads
# the environment before settings.
os.environ['CELERY_BROKER_URL'] = CELERY_BROKER_URL = 'memory://'
# Notices of the admin go nowhere: the Redis of .env must not get them
ADMIN_EVENTS_REDIS_URL = ''
# Nor do posts to the staff and alerts channels: tests must not reach the bot of .env
TELEGRAM_BOT_TOKEN = TELEGRAM_STAFF_CHAT = TELEGRAM_ALERTS_CHAT = GRAFANA_WEBHOOK_TOKEN = ''
# Each run has a cache of its own, empty, whatever the memcached of .env: the settings force memcached even for a
# locmem CACHE_URL, and CI has none. Constance, which takes only a cache that processes share, reads the test database.
CACHES = {**CACHES, 'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'KEY_PREFIX': 'SW'}}  # noqa F405
CONSTANCE_DATABASE_CACHE_BACKEND = None
