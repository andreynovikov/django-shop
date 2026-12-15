import os

from . import BASE_DIR  # set before the package imports its topics

# Error reports, the errors app's included, hide the variables of the frames that run or send tasks getting secrets
DEFAULT_EXCEPTION_REPORTER_FILTER = 'sewingworld.task_secrets.TaskSecretsFilter'

# Absolute, so that a command started from another directory logs to the same files, rather than failing on a missing logs/
LOG_DIR = os.path.join(BASE_DIR, 'logs')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '%(levelname)s %(asctime)s %(module)s %(process)d %(message)s'
        },
        'simple': {
            'format': '%(levelname)s %(message)s'
        },
    },
    'handlers': {
        'null': {
            'level': 'DEBUG',
            'class': 'logging.NullHandler',
        },
        'console': {
            'level': 'DEBUG',
            'class': 'logging.StreamHandler',
            'stream': 'ext://sys.stdout',
        },
        'file': {
            'level': 'INFO',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'django_error.log'),
            'formatter': 'verbose',
        },
        'ym_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'ym.log'),
            'formatter': 'verbose',
        },
        'kassa_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'kassa.log'),
            'formatter': 'verbose',
        },
        'sber_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'sber.log'),
            'formatter': 'verbose',
        },
        'ozon_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'ozon.log'),
            'formatter': 'verbose',
        },
        'wb_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'wb.log'),
            'formatter': 'verbose',
        },
        'rarus_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'rarus.log'),
            'formatter': 'verbose',
        },
        'api_keyless_file': {
            'level': 'INFO',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'django_api_keyless.log'),
            'formatter': 'verbose',
        },
        'backup_file': {
            'level': 'INFO',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': os.path.join(LOG_DIR, 'backup.log'),
            'formatter': 'verbose',
        },
        'mail_admins': {
            'level': 'ERROR',
            'class': 'django.utils.log.AdminEmailHandler',
            'include_html': True,
        }
    },
    'loggers': {
        'shop': {
            'handlers': ['file'],
            'propagate': True,
            'level': 'INFO',
        },
        'errors': {
            'handlers': ['file'],
            'propagate': True,
            'level': 'INFO',
        },
        'sewingworld': {
            'handlers': ['file'],
            'propagate': True,
            'level': 'INFO',
        },
        # Its children, such as django.request and django.security, log here: a handler of their own would write each
        # of their records twice
        'django': {
            'handlers': ['file'],
            'propagate': True,
            'level': 'INFO',
        },
        'ym': {
            'handlers': ['ym_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'yookassa': {
            'handlers': ['kassa_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'sber': {
            'handlers': ['sber_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'ozon': {
            'handlers': ['ozon_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'wb': {
            'handlers': ['wb_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'rarus': {
            'handlers': ['rarus_file'],
            'level': 'DEBUG',
            'propagate': False,
        },
        'two_factor': {
            'handlers': ['file'],
            'level': 'INFO',
        },
        # API requests without a storefront key or a token, see FrontendKeyMiddleware
        'sewingworld.api_keyless': {
            'handlers': ['api_keyless_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'backup': {
            'handlers': ['backup_file'],
            'level': 'INFO',
            'propagate': False,
        },
    }
}
