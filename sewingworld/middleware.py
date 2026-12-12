import ipaddress
import logging
import re

from django.conf import settings
from django.contrib.sites.models import Site
from django.core.exceptions import MiddlewareNotUsed
from django.http import HttpResponseForbidden, JsonResponse
from django.utils.cache import add_never_cache_headers

from constance import config

from .models import SiteProfile


logger = logging.getLogger("django")
keyless_logger = logging.getLogger('sewingworld.api_keyless')


class FrontendKeyMiddleware:
    """
    Tells the storefronts from direct callers of the API. A storefront's server sends its site's key
    (SiteProfile.frontend_key) in X-Frontend-Key, and the client address in X-Real-IP, which its nginx sets.
    With a valid key the site comes from the key and REMOTE_ADDR from X-Real-IP, so per-IP throttles see each client.
    Without one the session cookie is ignored, writes need a token and the site is the default one. Only API requests
    get request.site. Reads without a key or a token are allowed, logged or refused as constance's sw_api_keyless says,
    except the video redirect, where the storefronts send the browsers that scan the QR codes on warranty cards.
    Comes before the middlewares that use the site, the client address or the session.
    """
    SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')
    OPEN_PATHS = re.compile(r'/api/v0/products/[^/]+/video/\Z')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith('/api/v0/'):
            response = self.check_frontend(request)
            if response is not None:
                return response
        return self.get_response(request)

    def check_frontend(self, request):
        key = request.META.get('HTTP_X_FRONTEND_KEY')
        profile = SiteProfile.objects.select_related('site').filter(frontend_key=key).first() if key else None
        if profile is not None:
            request.site = profile.site
            try:
                request.META['REMOTE_ADDR'] = str(ipaddress.ip_address(request.META.get('HTTP_X_REAL_IP', '').strip()))
            except ValueError:
                pass  # missing or malformed: the server-side requests of the storefront itself
            return None

        request.COOKIES.pop(settings.SESSION_COOKIE_NAME, None)
        # DRF rejects an invalid token, any other scheme would pass as anonymous
        if not request.META.get('HTTP_AUTHORIZATION', '').startswith('Token '):
            if request.method not in self.SAFE_METHODS:
                return JsonResponse({'detail': 'Only storefronts and token holders can change data'}, status=403)
            if not self.OPEN_PATHS.match(request.path_info):
                mode = config.sw_api_keyless
                if mode != 'allow':
                    keyless_logger.info(
                        '%s %s %s from %s, %s', 'refused' if mode == 'refuse' else 'allowed', request.method,
                        request.get_full_path(), request.META.get('REMOTE_ADDR'), request.META.get('HTTP_USER_AGENT', '-'))
                if mode == 'refuse':
                    return JsonResponse({'detail': 'Only storefronts and token holders can use the API'}, status=403)
        request.site = Site.objects.get_current()
        return None


class PrivateApiCacheMiddleware:
    """
    Keeps API responses to a session or a token out of caches, the browser's included, since they may hold the
    user's data. The storefronts' server-side requests have neither, so their responses are left alone. Comes before
    SessionMiddleware.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        session = settings.SESSION_COOKIE_NAME
        if (request.path_info.startswith('/api/v0/') and not response.has_header('Cache-Control')
                and (session in request.COOKIES or session in response.cookies or 'HTTP_AUTHORIZATION' in request.META)):
            add_never_cache_headers(response)
        return response


class BlockedIpMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.BLOCKED_IPS = getattr(settings, 'BLOCKED_IPS', None)
        if self.BLOCKED_IPS is None:
            raise MiddlewareNotUsed()

    def __call__(self, request):
        if request.META.get('REMOTE_ADDR') in self.BLOCKED_IPS:
            return HttpResponseForbidden()
        return self.get_response(request)
