import os
import sys

import environ

env = environ.Env(
    # set casting, default value
    ADMIN=(bool, False),
    DEBUG=(bool, False),
    SITE_ID=(int, 1)
)

# Set the project base directory
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))

# Take environment variables from .env file
env.read_env(os.path.join(BASE_DIR, '.env'))
IS_ADMIN_SITE = env('ADMIN')
if IS_ADMIN_SITE:
    env.read_env(os.path.join(BASE_DIR, '.env.admin'), overwrite=True)

SITE_ID = env('SITE_ID')

DEBUG = env('DEBUG')

SECRET_KEY = env('SECRET_KEY')

BLOCKED_IPS = []

DATABASES = {
    'default': {
        **env.db(engine='django_prometheus.db.backends.postgresql'),
        'CONN_MAX_AGE': 600,
        'CONN_HEALTH_CHECKS': True,
    },
}
# Each connection waits at most 5 s for a lock, whatever the server's lock_timeout: production's DBaaS had 1 ms, which
# failed any wait for a row lock, until it got 5 s in the hosting's panel (server_postgresql_settings in
# deploy/ansible/roles/server/defaults/main.yml lists its settings). The value goes after any options of DATABASE_URL.
# backup_db passes it to pg_dump as PGOPTIONS.
_db_options = DATABASES['default'].setdefault('OPTIONS', {})
_db_options['options'] = ' '.join(filter(None, [_db_options.get('options'), '-c lock_timeout=5s']))


def _application_name(argv):
    """
    The name pg_stat_activity shows for the process's connections, so that a count by it tells what holds the server's
    slots: uwsgi, uvicorn, "manage.py <command>" or "celery worker <node>", with "admin" for the admin's settings.
    """
    try:
        import uwsgi  # noqa F401, exists only inside uWSGI
        words = ['uwsgi']
    except ImportError:
        program = os.path.basename(argv[0]) if argv else ''
        if program == '__main__.py':  # python -m celery, as celery multi starts workers
            program = os.path.basename(os.path.dirname(argv[0]))
        words = [program or 'python']
        if program == 'manage.py':
            words += argv[1:2]
        elif program == 'celery':
            words += [command for command in ('worker', 'beat') if command in argv][:1]
            for index, arg in enumerate(argv):
                if arg in ('-n', '--hostname') and index + 1 < len(argv):
                    words.append(argv[index + 1].split('@')[0])
                elif arg.startswith('--hostname='):
                    words.append(arg.partition('=')[2].split('@')[0])
    if IS_ADMIN_SITE:
        words.append('admin')
    return ' '.join(words)[:63]  # longer names are cut by the server anyway


_db_options.setdefault('application_name', _application_name(sys.argv))

# python manage.py shell -c "from django.db import connection; c = connection.cursor(); c.execute('SHOW lock_timeout'); print(c.fetchone())"

_default_cache = env.cache(backend='django_prometheus.cache.backends.memcached.PyLibMCCache')
CACHES = {
    'default': {
        **_default_cache,
        # pylibmc 1.6.3 looks up every behavior name in behaviors even when it is None,
        # which Python 3.13 logs as "Exception ignored in PyMapping_HasKeyString()"
        'OPTIONS': {'behaviors': {}, **_default_cache.get('OPTIONS', {})},
        'KEY_PREFIX': 'SW',
    },
    'files': {  # used for sitemap
        'BACKEND': 'django_prometheus.cache.backends.filebased.FileBasedCache',  # django.core.cache.backends.filebased.FileBasedCache',
        'LOCATION': os.path.join(BASE_DIR, '.cache'),
    },
}

X_FRAME_OPTIONS = 'DENY'

INTERNAL_IPS = ['127.0.0.1', '::1']

ALLOWED_HOSTS = env.list('ALLOWED_HOSTS')

ROOT_URLCONF = env('ROOT_URLCONF')

WSGI_APPLICATION = 'sewingworld.wsgi.application'

LANGUAGE_CODE = 'ru'
TIME_ZONE = 'Europe/Moscow'
USE_I18N = True
USE_THOUSAND_SEPARATOR = False
USE_TZ = True

from django.conf.locale.ru import formats as ru_formats  # noqa F402
ru_formats.DATETIME_FORMAT = "d.m.y H:i"
TIME_INPUT_FORMATS = [
    '%H:%M',        # '14:30'
    '%H:%M:%S',     # '14:30:59'
    '%H:%M:%S.%f',  # '14:30:59.000200'
]

STATIC_ROOT = os.path.join(BASE_DIR, 'static')
STATIC_URL = '/static/'
STATICFILES_DIRS = (
    os.path.join(BASE_DIR, 'staticfiles'),
)
MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [os.path.join(BASE_DIR, 'templates'),],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'django.template.context_processors.media',
                'shop.context_processors.shop_info'
            ]
        }
    }
]
TEMPLATES[0]['OPTIONS']['debug'] = DEBUG

AUTHENTICATION_BACKENDS = (
    'django.contrib.auth.backends.ModelBackend',
)

AUTH_USER_MODEL = 'shop.ShopUser'
# Length only: no rules on what a password consists of. Login keeps accepting older, shorter passwords.
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},
    },
]
LOGIN_REDIRECT_URL = env('LOGIN_REDIRECT_URL')
LOGIN_URL = env('LOGIN_URL')
LOGOUT_URL = env('LOGOUT_URL')

DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL')
SERVER_EMAIL = env('SERVER_EMAIL')

ADMINS = [x.split(':') for x in env.list('ADMINS')]
MANAGERS = ADMINS

# Origins of the storefronts, whose proxies forward the browser's Origin. Browsers never call the API host
# cross-origin, so there are no CORS settings.
CSRF_TRUSTED_ORIGINS = env.list('ALLOWED_ORIGINS')
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_AGE = 2419200  # 4 weeks
# __Host- keeps pages on other subdomains from setting these cookies. The storefront proxies read the CSRF cookie
# by this name (CSRF_COOKIE in their src/app/api/v0/[...path]/route.ts).
SESSION_COOKIE_NAME = env('SESSION_COOKIE_NAME', default='__Host-sessionid')
CSRF_COOKIE_NAME = env('CSRF_COOKIE_NAME', default='__Host-csrftoken')

CELERY_BROKER_URL = env('CELERY_BROKER_URL')
# Redis of the admin's instant notices (sewingworld/notifications.py), the broker's by default. Another URL turns
# them off, and the pages then learn of a lost lock from its heartbeat only.
ADMIN_EVENTS_REDIS_URL = env('ADMIN_EVENTS_REDIS_URL', default=CELERY_BROKER_URL)

MPTT_ROOT = 'sewing.world'

SERIALIZATION_MODULES = {
    'xml':    'django_tagulous.serializers.xml_serializer',
    'json':   'django_tagulous.serializers.json',
    'python': 'django_tagulous.serializers.python',
    'yaml':   'django_tagulous.serializers.pyyaml',
}

from .apps import *  # noqa F401
from .admin import *  # noqa F401
from .backup import *  # noqa F401
from .celery import *  # noqa F401
from .constance import *  # noqa F401
from .middleware import *  # noqa F401
from .prometheus import *  # noqa F401
from .drf import *  # noqa F401
from .reviews import *  # noqa F401
from .shop import *  # noqa F401
from .integrations import *  # noqa F401
from .logging import *  # noqa F401

# A debug run, such as runserver or the dev site, exports no Prometheus metrics, see settings/prometheus.py
if DEBUG:
    PROMETHEUS_METRICS_EXPORT_PORT_RANGE = None
