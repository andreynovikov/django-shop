"""
Admin pages of our own templates and of packages we override, against the admin's markup. See settings.py on how to run.
"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.admin.sites import site as admin_site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import include, path

from massadmin.massadmin import mass_change_view

from shop.models import ShopUser

from .fixtures import add_product

urlpatterns = [path('admin/', include('massadmin.urls')), path('admin/', admin_site.urls)]


class BreadcrumbsMarkupTests(SimpleTestCase):
    def test_templates_use_the_list_that_the_admin_styles(self):
        """ Since Django 6 the admin's CSS styles breadcrumbs in <ol class="breadcrumbs">, not the former <div> """
        root = Path(settings.BASE_DIR)
        templates = [path for folder in ('templates', 'shop/templates', 'blog/templates', 'forum/templates', 'sewingworld/templates')
                     for path in (root / folder).rglob('*.html')]
        self.assertTrue(templates)
        old = [str(path.relative_to(root)) for path in templates if re.search(r'<div[^>]* class="breadcrumbs"', path.read_text())]
        self.assertEqual(old, [])


@override_settings(ROOT_URLCONF=__name__)
class MassChangeTests(TestCase):
    def test_breadcrumbs(self):
        add_product(1)
        add_product(2)
        request = RequestFactory().get('/')
        request.user = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        html = mass_change_view(request, 'shop', 'product', '1,2', admin_site=admin_site).content.decode()
        self.assertIn('<ol class="breadcrumbs">', html)
        self.assertIn('<li><a href="/admin/shop/product/">', html)
        self.assertIn('<li aria-current="page">1,2</li>', html)
        self.assertNotIn('id="breadcrumbs"', html)  # the package's own
