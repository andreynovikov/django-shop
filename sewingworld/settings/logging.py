# Error reports, the errors app's included, hide the variables of the frames that run or send tasks getting secrets
DEFAULT_EXCEPTION_REPORTER_FILTER = 'sewingworld.task_secrets.TaskSecretsFilter'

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
            'filename': 'logs/django_error.log',
            'formatter': 'verbose',
        },
        'ym_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/ym.log',
            'formatter': 'verbose',
        },
        'kassa_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/kassa.log',
            'formatter': 'verbose',
        },
        'sber_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/sber.log',
            'formatter': 'verbose',
        },
        'ozon_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/ozon.log',
            'formatter': 'verbose',
        },
        'wb_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/wb.log',
            'formatter': 'verbose',
        },
        'rarus_file': {
            'level': 'DEBUG',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/rarus.log',
            'formatter': 'verbose',
        },
        'api_keyless_file': {
            'level': 'INFO',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/django_api_keyless.log',
            'formatter': 'verbose',
        },
        'backup_file': {
            'level': 'INFO',
            'class': 'logging.handlers.WatchedFileHandler',
            'filename': 'logs/backup.log',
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
        'django': {
            'handlers': ['file'],
            'propagate': True,
            'level': 'INFO',
        },
        'django.request': {
            'handlers': ['file'],
            'level': 'DEBUG',
            'propagate': True,
        },
        'django.security': {
            'handlers': ['file'],
            'level': 'INFO',
            'propagate': True,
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
