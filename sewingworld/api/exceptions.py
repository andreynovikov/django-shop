"""
The storefronts show the API's error messages to customers as they are, so the DRF defaults that reach them are
replaced with plain Russian: a throttled request tells when to try again, a request without a session asks to sign in,
and a failed CSRF check asks to reload the page. A view's own message is left as it is.
"""
from math import ceil

from rest_framework.exceptions import ErrorDetail, NotAuthenticated, PermissionDenied, Throttled
from rest_framework.views import exception_handler as drf_exception_handler

NOT_AUTHENTICATED = 'Войдите на сайт, чтобы продолжить'
CSRF_FAILED = 'Обновите страницу и попробуйте ещё раз'
TOO_MANY_REQUESTS = 'Слишком много запросов, попробуйте позже'


def plural(number, forms):
    """ The form of a Russian noun for the number: forms for 1, 2 and 5, e.g. ('минуту', 'минуты', 'минут') """
    if number % 10 == 1 and number % 100 != 11:
        return forms[0]
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return forms[1]
    return forms[2]


def throttled_message(wait):
    """ When the throttled client may try again, rounded up to seconds, minutes or hours """
    if wait is None:
        return TOO_MANY_REQUESTS
    seconds = max(ceil(wait), 1)
    if seconds < 60:
        number, forms = seconds, ('секунду', 'секунды', 'секунд')
    elif seconds < 3600:
        number, forms = ceil(seconds / 60), ('минуту', 'минуты', 'минут')
    else:
        number, forms = ceil(seconds / 3600), ('час', 'часа', 'часов')
    return f'Слишком много запросов, попробуйте через {number} {plural(number, forms)}'


def exception_handler(exc, context):
    if isinstance(exc, Throttled) and str(exc.detail).startswith(str(Throttled.default_detail)):
        # the default adds the wait in English: "Expected available in N seconds."
        exc.detail = ErrorDetail(throttled_message(exc.wait), code=exc.default_code)
    elif isinstance(exc, NotAuthenticated) and str(exc.detail) == str(NotAuthenticated.default_detail):
        exc.detail = ErrorDetail(NOT_AUTHENTICATED, code=exc.default_code)
    elif isinstance(exc, PermissionDenied) and str(exc.detail).startswith('CSRF Failed'):  # SessionAuthentication's
        exc.detail = ErrorDetail(CSRF_FAILED, code=exc.default_code)
    return drf_exception_handler(exc, context)
