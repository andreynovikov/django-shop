"""
The stores published in Yandex.Maps, as the stores' admin gives them to staff for upload, see
StoreAdmin.yandex_map_feed_view()
"""
from django.conf import settings
from django.contrib.admin.sites import site as admin_site
from django.contrib.sites.models import Site
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path

from shop.models import ShopUser, Store, StoreImage

from .clients import count_queries
from .fixtures import add_city

# The admin is served by a process of its own (ADMIN=True), its views and templates need its URLs
urlpatterns = [path('admin/', admin_site.urls)]


@override_settings(ROOT_URLCONF=__name__)
class StoreFeedTests(TestCase):
    def setUp(self):
        self.admin = admin_site._registry[Store]
        self.staff = ShopUser.objects.create(phone='+79990000000', is_staff=True, is_superuser=True)
        self.city = add_city()

    def add_stores(self, *names, **fields):
        # without the receivers of their saves, which revalidate the storefronts
        stores = Store.objects.bulk_create(Store(city=self.city, site=Site.objects.get_current(), address='Ленина, 1',
                                                 name=name, **fields) for name in names)
        StoreImage.objects.bulk_create(StoreImage(store=store, image=f'stores/{store.pk}.jpg', image_width=800,
                                                  image_height=600, order=1) for store in stores)
        return stores

    def feed(self):
        request = RequestFactory().get('/')
        request.user = self.staff
        request.user.is_verified = lambda: True  # passed the second factor, as OTPMiddleware tells the admin site
        return self.admin.yandex_map_feed_view(request).render()

    def test_published_stores_link_their_storefront_pages(self):
        [published] = self.add_stores('Магазин')
        self.add_stores('Скрытый', publish=False)
        xml = self.feed().content.decode()
        page = f'{settings.SHOP_INFO["url_prefix"]}/stores/{published.pk}/'
        self.assertIn(f'<info-page>{page}</info-page>', xml)
        self.assertIn(f'<photos gallery-url="{page}">', xml)
        self.assertIn(f'/stores/{published.pk}.jpg" type="exterior"/>', xml)
        self.assertNotIn('Скрытый', xml)

    def test_queries_do_not_grow_with_the_stores(self):
        self.add_stores('Первый')
        few = count_queries(self.feed)
        self.add_stores('Второй', 'Третий', 'Четвёртый')
        self.assertEqual(count_queries(self.feed), few)
