REST_FRAMEWORK = {
    'COERCE_DECIMAL_TO_STRING': False,
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer'
    ],
    'DEFAULT_PARSER_CLASSES': [
        'rest_framework.parsers.JSONParser'
    ],
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.TokenAuthentication'
    ],
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'EXCEPTION_HANDLER': 'sewingworld.api.exceptions.exception_handler',  # messages the storefronts show
    'NUM_PROXIES': 0,  # nginx passes real client address in REMOTE_ADDR, do not trust X-Forwarded-For
    'DEFAULT_THROTTLE_RATES': {
        # SMS code request and the phone lookup, per IP; codes sent, per phone
        'check': '20/hour',
        'check_phone': '5/hour',
        'check_phone_day': '10/day',
        # registration, per IP: it says which phones are taken, as check does
        'register': '20/hour',
        # changes of the caller's account or orders, per IP: they say which phones, addresses and usernames are taken
        'user_update': '20/hour',
        # login with SMS code or permanent password, per IP; wrong permanent passwords, per phone
        'login': '10/min',
        'login_phone': '10/hour',
        'login_phone_day': '20/day',
        # email confirmation links, per user and per IP: accounts created at checkout need no SMS
        'email_link': '3/hour',
        'email_link_ip': '10/hour',
        # the checkout steps of an order, per buyer: they ask CDEK for its cities and points
        'checkout': '300/hour',
    }
}

SPECTACULAR_SETTINGS = {
    'TITLE': 'Sewing World API',
    'COMPONENT_SPLIT_REQUEST': True,
    'POSTPROCESSING_HOOKS': [
        'drf_spectacular.hooks.postprocess_schema_enums',  # the default one
        'sewingworld.api.orders.order_list_any_of',
    ],
    'SERVE_PERMISSIONS': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'SERVE_AUTHENTICATION': [
        'rest_framework.authentication.TokenAuthentication',
    ],
}
