import ipaddress
import logging
import re

from urllib.parse import urlparse

from django.conf import settings
from django.contrib.sites.models import Site
from django.core.exceptions import MiddlewareNotUsed
from django.db.models import Q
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
    Without one the session cookie is ignored, writes need a token and the site is the default one, whatever Origin
    or Referer say. Reads without a key or a token are allowed, logged or refused as constance's sw_api_keyless says,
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

        # the old name is read until CookieRenameMiddleware is removed
        for name in {settings.SESSION_COOKIE_NAME, 'sessionid'}:
            request.COOKIES.pop(name, None)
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


class SiteDetectionMiddleware:
    """
    Takes the site from Origin or Referer, unless FrontendKeyMiddleware has set it, as it does for the API
    TODO: accommodate it to general use
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(request, 'site', None) is not None:
            return self.get_response(request)
        site = None
        # Prefer Origin header over Referer
        url = request.META.get('HTTP_ORIGIN', request.META.get('HTTP_REFERER', ''))
        if url != '':
            try:
                domain = urlparse(url).hostname
                if domain:
                    site = Site.objects.filter(Q(domain=domain) | Q(profile__aliases__contains=[domain])).first()
            except ValueError:
                pass
        if site is None:
            site = Site.objects.get_current()
        request.site = site
        response = self.get_response(request)
        return response


class CookieRenameMiddleware:
    """
    Moves visitors to new SESSION_COOKIE_NAME and CSRF_COOKIE_NAME without signing them out. A cookie under its
    Django default name is read under the new one, and the response sets it under the new name and deletes the old.
    Comes before SessionMiddleware. Remove it once SESSION_COOKIE_AGE has passed since the rename.
    """
    def __init__(self, get_response):
        self.get_response = get_response
        session = {
            'max_age': None if settings.SESSION_EXPIRE_AT_BROWSER_CLOSE else settings.SESSION_COOKIE_AGE,
            'path': settings.SESSION_COOKIE_PATH,
            'domain': settings.SESSION_COOKIE_DOMAIN,
            'secure': settings.SESSION_COOKIE_SECURE,
            'httponly': settings.SESSION_COOKIE_HTTPONLY,
            'samesite': settings.SESSION_COOKIE_SAMESITE,
        }
        csrf = {
            'max_age': settings.CSRF_COOKIE_AGE,
            'path': settings.CSRF_COOKIE_PATH,
            'domain': settings.CSRF_COOKIE_DOMAIN,
            'secure': settings.CSRF_COOKIE_SECURE,
            'httponly': settings.CSRF_COOKIE_HTTPONLY,
            'samesite': settings.CSRF_COOKIE_SAMESITE,
        }
        self.renames = [
            (old, new, options)
            for old, new, options in (
                ('sessionid', settings.SESSION_COOKIE_NAME, session),
                ('csrftoken', settings.CSRF_COOKIE_NAME, csrf),
            )
            if old != new
        ]
        if not self.renames:
            raise MiddlewareNotUsed()

    def __call__(self, request):
        moved = set()
        for old, new, _ in self.renames:
            if old in request.COOKIES and new not in request.COOKIES:
                request.COOKIES[new] = request.COOKIES[old]
                moved.add(new)

        response = self.get_response(request)

        for old, new, options in self.renames:
            if old not in request.COOKIES:
                continue
            # The session and CSRF middlewares set or delete the cookie themselves when the request changed it
            if new in moved and new not in response.cookies:
                response.set_cookie(new, request.COOKIES[new], **options)
            response.delete_cookie(old, path=options['path'], domain=options['domain'])
        return response


class PrivateApiCacheMiddleware:
    """
    Keeps API responses to a session out of caches, the browser's included, since they may hold the user's data.
    The storefronts' server-side requests have no session, so their responses are left alone. Comes after
    CookieRenameMiddleware, which gives the session cookie its current name, and before SessionMiddleware.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        session = settings.SESSION_COOKIE_NAME
        if (request.path_info.startswith('/api/v0/') and not response.has_header('Cache-Control')
                and (session in request.COOKIES or session in response.cookies)):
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
