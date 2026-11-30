"""
The UniSender client: what it posts. urlopen is mocked. See settings.py on how to run.
"""
from unittest import mock
from urllib.parse import parse_qs

from django.test import SimpleTestCase

from integrations.unisender.unisender import Unisender


class SendEmailTests(SimpleTestCase):
    def test_each_mail_sends_only_its_own_fields(self):
        sent = []

        def urlopen(request):
            sent.append(parse_qs(request.data.decode()))
            response = mock.Mock()
            response.read.return_value = b'{"result": {}}'
            return response

        client = Unisender(api_key='key')
        with mock.patch('integrations.unisender.unisender.urlopen', urlopen):
            client.sendEmail('first@example.com', 'Shop', 'shop@example.com', 'First', '<p>1</p>', 1, cc='copy@example.com',
                             metadata={'order': 1})
            client.sendEmail('second@example.com', 'Shop', 'shop@example.com', 'Second', '<p>2</p>', 1)
        self.assertEqual(sent[0]['cc'], ['copy@example.com'])
        self.assertEqual(sent[1]['email'], ['second@example.com'])
        self.assertEqual(sent[1]['api_key'], ['key'])
        self.assertNotIn('cc', sent[1])
        self.assertNotIn('metadata[order]', sent[1])
