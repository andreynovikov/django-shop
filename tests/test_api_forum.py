"""
The old forum, read only: the topics with their threads, which the storefront's sitemap reads whole, and a thread with
its opinions. Its tables are the old site's (managed = False), so the tests create them. See settings.py on how to run.
"""
from datetime import datetime, timezone

from django.db import connection
from django.test import TestCase

from forum.models import BassetUser, Opinion, Thread, Topic

from .clients import StorefrontClient, add_storefront_key, count_queries


class ForumTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # dropped with the rest of the class's data when its transaction is rolled back
        with connection.schema_editor() as editor:
            for model in (BassetUser, Topic, Thread, Opinion):
                editor.create_model(model)
        cls.owner = BassetUser.objects.create(id='u1', login='u1', passwd='', fio='', email='u1@example.com', penalty=0, trnfio='',
                                              rating=0, showemail=0)

    def setUp(self):
        add_storefront_key()
        self.client = StorefrontClient()

    def add_topic(self, pk, enabled=True):
        return Topic.objects.create(pk=pk, title=f'Тема {pk}', privacy=0, enabled=enabled, isopen=True, seq=10 - pk)

    def add_thread(self, pk, topic, day, enabled=True):
        return Thread.objects.create(pk=pk, topic=topic, title=f'Ветка {pk}', isopen=True, archived=False, owner=self.owner, notify=False,
                                     mtime=datetime(2020, 1, day, tzinfo=timezone.utc), enabled=enabled)

    def topics(self):
        response = self.client.get('/api/v0/forum/topics/')
        self.assertEqual(response.status_code, 200, response.content)
        return [(topic['id'], [thread['id'] for thread in topic['threads']]) for topic in response.json()]

    def test_topics_with_their_threads(self):
        first, second = self.add_topic(1), self.add_topic(2)
        self.add_thread(1, first, 1)
        self.add_thread(2, first, 3)
        self.add_thread(3, first, 2, enabled=False)
        self.add_thread(4, second, 1)
        self.add_thread(5, self.add_topic(3, enabled=False), 1)
        # topics in their order (seq), threads newest first
        self.assertEqual(self.topics(), [(2, [4]), (1, [2, 1])])

    def test_topics_in_queries_that_dont_grow_with_them(self):
        def topics():
            return self.client.get('/api/v0/forum/topics/')

        self.add_thread(1, self.add_topic(1), 1)
        few = count_queries(topics)
        for pk in (2, 3, 4):
            self.add_thread(pk, self.add_topic(pk), 1)
            self.add_thread(pk + 10, Topic.objects.get(pk=pk), 2)
        self.assertEqual(count_queries(topics), few)

    def test_thread(self):
        thread = self.add_thread(1, self.add_topic(1), 1)
        Opinion.objects.create(tid=thread, author=self.owner, text='Текст', post=datetime(2020, 1, 1, tzinfo=timezone.utc), mode=0, rate=0,
                               edited=False, rated=False)
        response = self.client.get('/api/v0/forum/threads/1/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([opinion['text'] for opinion in response.json()['opinions']], ['Текст'])

    def test_hidden_threads(self):
        self.add_thread(1, self.add_topic(1), 1, enabled=False)
        self.add_thread(2, self.add_topic(2, enabled=False), 1)
        for pk in (1, 2):
            with self.subTest(pk):
                self.assertEqual(self.client.get(f'/api/v0/forum/threads/{pk}/').status_code, 404)
