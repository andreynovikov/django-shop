"""
The SMS providers' clients: what they send. Nothing reaches a provider, urlopen and HTTPSConnection are mocked.
See settings.py on how to run.
"""
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from sewingworld import sms_uslugi, smsru


class SmsRuTests(SimpleTestCase):
    def test_each_client_sends_its_own_key_over_https(self):
        urls = []

        def urlopen(url, timeout):
            urls.append(url)
            response = mock.Mock()
            response.read.return_value = b'100\n000-1\nbalance=1'
            return response

        main, bonuses = smsru.Client('main-key'), smsru.Client('bonus-key')
        with mock.patch('sewingworld.smsru.urlopen', urlopen):
            main.send('+79161234567', 'Код 1234')
            bonuses.send('+79161234567', 'Бонусы')
        self.assertEqual([urlsplit(url).scheme for url in urls], ['https', 'https'])
        self.assertEqual([parse_qs(urlsplit(url).query)['api_id'] for url in urls], [['main-key'], ['bonus-key']])

    def test_refusals_are_described(self):
        response = mock.Mock()
        response.read.return_value = b'214\n'
        with mock.patch('sewingworld.smsru.urlopen', return_value=response):
            result = smsru.Client('main-key').send('+77011234567', 'Код 1234')
        self.assertEqual(result['code'], 214)
        self.assertIn('зарубежом', result['descr'])
        self.assertIsNone(result['msg'])


class SmsUslugiTests(SimpleTestCase):
    def test_each_client_keeps_its_own_login(self):
        first, second = sms_uslugi.Client('first', 'one'), sms_uslugi.Client('second', 'two')
        self.assertEqual((first.config, second.config), ({'login': 'first', 'password': 'one'}, {'login': 'second', 'password': 'two'}))
