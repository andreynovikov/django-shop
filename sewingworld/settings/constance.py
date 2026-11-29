from collections import OrderedDict

CONSTANCE_IGNORE_ADMIN_VERSION_CHECK = True
CONSTANCE_BACKEND = 'constance.backends.database.DatabaseBackend'
CONSTANCE_DATABASE_CACHE_BACKEND = 'default'

CONSTANCE_ADDITIONAL_FIELDS = {
    'sms_provider_select': [
        'django.forms.fields.ChoiceField',
        {
            'widget': 'django.forms.Select',
            'choices': (('sms_uslugi', 'смс-услуги'), ('smsru', 'sms.ru'))
        }
    ],
    'api_keyless_select': [
        'django.forms.fields.ChoiceField',
        {
            'widget': 'django.forms.Select',
            'choices': (('allow', 'разрешить'), ('log', 'разрешить и записать в журнал'), ('refuse', 'запретить')),
        }
    ],
    'contractor_model_select': [
        'sewingworld.fields.ConstanceModelChoiceField',
        {
            'model_string': 'shop.Contractor',
            'model_filters': {'is_seller': True},
            'required': False,
        }
    ],
}

CONSTANCE_CONFIG = OrderedDict([
    ('sw_sms_provider', ('smsru', 'Смс провайдер', 'sms_provider_select')),
    ('sw_default_seller', (None, 'Продавец по-умолчанию', 'contractor_model_select')),
    ('sw_email_from', ('', 'Адрес эл.почты робота')),
    ('sw_email_unisender', ('', 'Адрес эл.почты Unisender')),
    ('sw_ym_delivery', ('', 'Доставщик Яндекс Маркета')),
    # Despite the name, the 1C stock and price import (shop/tasks/stocks.py) reads Yandex Disk with it too
    ('sw_bonuses_ydisk_token', ('', 'OAuth токен Яндекс.Диск для бонусов')),
    # The admin's order lock, see shop/order_lock.py: the page renews its lease every 30 seconds while open
    ('sw_order_lock_lease', (180, 'Блокировка заказа без связи со страницей, секунд', int)),
    ('sw_order_lock_idle', (1800, 'Снятие блокировки заказа при бездействии на странице, секунд', int)),
    # Failed attempts in a row of an operation, such as an integration's, before the managers are told, see shop/health.py
    ('sw_integration_failures', (3, 'Сбоев обмена с маркетплейсом подряд до оповещения', int)),
    # Reads of /api/v0/ without a storefront key or a token, see FrontendKeyMiddleware; the log is logs/django_api_keyless.log
    # Occurrences of a server error in a day before the alerts channel hears of it, see sewingworld/error_notices.py
    ('sw_error_daily_threshold', (50, 'Повторений ошибки сервера за день до оповещения в Telegram (0 — не оповещать)', int)),
    ('sw_api_keyless', ('log', 'Чтение API без ключа витрины и токена', 'api_keyless_select')),
])
