"""
The links of the abandoned basket notice. They open the storefront's pages at their paths, which send them here.
See settings.py on how to run.
"""
from unittest import mock

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.core import signing
from django.test import TestCase, override_settings

from sewingworld.models import SiteProfile
from shop.tasks import user_interaction
from shop.models import Basket, Integration, Product

from .clients import StorefrontClient, add_storefront_key
from .fixtures import add_product


class Base(TestCase):
    def setUp(self):
        add_storefront_key()
        self.client = StorefrontClient()
        self.site = Site.objects.get_current()

    def restore(self, contents, client=None, **body):
        return (client or self.client).post('/api/v0/baskets/restore/', {'contents': contents, **body}, format='json')

    def basket(self, client=None):
        return (client or self.client).get('/api/v0/baskets/').json()


class RestoreTests(Base):
    def setUp(self):
        super().setUp()
        for pk in (1, 2):
            add_product(pk, sites=[self.site], enabled=True)

    def test_fills_a_basket_for_the_session(self):
        self.assertEqual(self.restore('1*2,2*1', utm_source='email').status_code, 204)
        [basket] = self.basket()
        self.assertEqual({item['product']['id']: item['quantity'] for item in basket['items']}, {1: 2, 2: 1})
        self.assertEqual(basket['utm_source'], 'email')
        stored = Basket.objects.get()
        self.assertTrue(stored.secondary)  # gets no notice of its own
        self.assertEqual(stored.site, self.site)

    def test_session_keeps_its_basket(self):
        self.restore('1*1')
        self.restore('2*5')
        [basket] = self.basket()
        self.assertEqual([(item['product']['id'], item['quantity']) for item in basket['items']], [(1, 1)])

    def test_malformed_entries_and_unknown_products_are_skipped(self):
        self.restore('1*0,x*1,2*99999,3*1,2*3')
        [basket] = self.basket()
        self.assertEqual([(item['product']['id'], item['quantity']) for item in basket['items']], [(2, 3)])

    def test_nothing_to_restore_makes_no_basket(self):
        self.assertEqual(self.restore('3*1').status_code, 204)
        self.assertEqual(self.basket(), [])
        self.assertFalse(Basket.objects.exists())

    def test_products_that_cannot_be_ordered_are_left_out(self):
        add_product(3, sites=[self.site])  # disabled
        add_product(4, enabled=True)  # on sale elsewhere
        add_product(5, price=0, sites=[self.site], enabled=True)
        self.assertEqual(self.restore('3*1,4*1,5*1,2*2').status_code, 204)
        [basket] = self.basket()
        self.assertEqual([(item['product']['id'], item['quantity']) for item in basket['items']], [(2, 2)])
        Basket.objects.all().delete()
        self.assertEqual(self.restore('3*1,4*1,5*1').status_code, 204)
        self.assertFalse(Basket.objects.exists())

    def test_whole_packs_on_a_wholesale_site(self):
        SiteProfile.objects.filter(site=self.site).update(wholesale=True)
        Product.objects.filter(pk__in=[1, 2]).update(ws_price=100)
        Product.objects.filter(pk=1).update(ws_pack_only=True, pack_factor=10)
        self.restore('1*3,2*3')
        [basket] = self.basket()
        self.assertEqual({item['product']['id']: item['quantity'] for item in basket['items']}, {1: 10, 2: 3})

    def test_utm_source_is_cleaned_and_cut(self):
        self.restore('1*1', utm_source='e-mail/' + 'x' * 30)
        self.assertEqual(Basket.objects.get().utm_source, 'e_mail_' + 'x' * 13)

    def test_utm_source_of_an_integration_is_left_out(self):
        """ It would make the order the integration's: cash on delivery, its 1C contractors and warehouse """
        Integration.objects.create(name='Фид', utm_source='feed', source_site=self.site, target_site=self.site, enabled=True)
        Integration.objects.create(name='Выключена', utm_source='off', source_site=self.site, target_site=self.site)  # until enabled
        other = Site.objects.create(domain='other.example', name='Other')
        Integration.objects.create(name='Чужая', utm_source='theirs', source_site=other, target_site=other, enabled=True)
        for utm_source, kept in (('feed', ''), ('off', ''), ('theirs', 'theirs')):
            with self.subTest(utm_source):
                self.restore('1*1', utm_source=utm_source)
                self.assertEqual(Basket.objects.get().utm_source, kept)
                Basket.objects.all().delete()

    def test_direct_callers_cannot_restore(self):
        response = StorefrontClient(headers={'X-Frontend-Key': ''}).post('/api/v0/baskets/restore/', {'contents': '1*1'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Basket.objects.exists())


class ClearTests(Base):
    def setUp(self):
        super().setUp()
        session = SessionStore()
        session.create()
        self.other = Basket.objects.create(site=self.site, session_id=session.session_key)

    def test_deletes_the_basket_of_the_link_in_any_session(self):
        response = self.client.post('/api/v0/baskets/clear/', {'sign': signing.Signer().sign(self.other.id)}, format='json')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Basket.objects.exists())

    def test_bad_signature(self):
        for sign in (str(self.other.id), f'{self.other.id}:forged', '', signing.Signer().sign('not a basket')):
            response = self.client.post('/api/v0/baskets/clear/', {'sign': sign}, format='json')
            self.assertEqual(response.status_code, 400, sign)
            self.assertEqual(response.json(), {'sign': ['Ссылка недействительна']})
        self.assertTrue(Basket.objects.exists())

    def test_basket_gone_already(self):
        sign = signing.Signer().sign(self.other.id)
        self.other.delete()
        self.assertEqual(self.client.post('/api/v0/baskets/clear/', {'sign': sign}, format='json').status_code, 204)


@override_settings(UNISENDER_KEY='', UNISENDER_ABANDONED_BASKET_LIST='')
class NoticeTests(Base):
    def test_links_lead_to_the_pages_of_the_baskets_storefront(self):
        other = Site.objects.create(domain='janome.example', name='Janome')
        for pk in (1, 2):
            add_product(pk, sites=[other], enabled=True)
        SiteProfile.objects.create(site=other, title='Janome', frontend_key='other-key')
        session = SessionStore()
        session.create()
        basket = Basket.objects.create(site=other, session_id=session.session_key)
        basket.items.create(product_id=1, quantity=2)
        basket.items.create(product_id=2, quantity=1)
        with mock.patch('shop.tasks.user_interaction.Unisender') as unisender, \
                mock.patch('shop.tasks.user_interaction.config', new=mock.Mock(sw_email_unisender='shop@example.com')):
            unisender.return_value.errorMessage = None
            unisender.return_value.sendEmail.return_value = {'result': [{'index': 0, 'id': 'sent'}]}
            user_interaction.notify_abandoned_basket(basket.id, 'buyer@example.com', '')
        sender, html = (unisender.return_value.sendEmail.call_args.args[i] for i in (1, 4))
        self.assertEqual(sender, 'Janome')
        self.assertIn('https://janome.example/shop/basket/restore/1*2,2*1/?utm_source=email', html)
        sign = signing.Signer().sign(basket.id)
        self.assertIn(f'https://janome.example/shop/basket/clear/{sign}/?utm_source=email', html)
        self.assertIn('<a href="https://janome.example">Janome</a>', html)

        # What the pages of that storefront send
        basket.delete()
        self.client = StorefrontClient(headers={'X-Frontend-Key': 'other-key'})
        self.restore('1*2,2*1', utm_source='email')
        restored = Basket.objects.get()
        self.assertEqual((restored.site, restored.items.count()), (other, 2))
