"""
The queues of tasks, given by CELERY_TASK_ROUTES (sewingworld/settings/celery.py) rather than by the tasks' own queue
option, which Celery 5.7 deprecates. See settings.py on how to run.
"""
from django.conf import settings
from django.test import SimpleTestCase

from sewingworld.celery import app
from shop import health
from shop.tasks import stocks


def queue_of(name, **options):
    """ The queue a task sent by name with these options goes to """
    return app.amqp.router.route(options, name)['queue'].name


class TaskRouteTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        app.loader.import_default_modules()

    def test_routes_name_registered_tasks(self):
        """ A renamed task would lose its queue without a word """
        self.assertEqual(set(settings.CELERY_TASK_ROUTES) - set(app.tasks), set())

    def test_routes_lead_to_queues_with_workers(self):
        routed = {route['queue'] for route in settings.CELERY_TASK_ROUTES.values()}
        self.assertEqual(routed - set(health.QUEUES), set())
        self.assertIn(settings.CELERY_TASK_DEFAULT_QUEUE, health.QUEUES)

    def test_tasks_have_no_queue_of_their_own(self):
        """ It would take precedence over the route """
        own = {name: task.queue for name, task in app.tasks.items() if getattr(task, 'queue', None)}
        self.assertEqual(own, {})

    def test_queues(self):
        for name, queue in (
            ('shop.tasks.update_order', 'priority'),
            ('shop.tasks.notify_staff', 'priority'),
            ('integrations.ym.tasks.sync_integration_order', 'integrations'),
            ('shop.tasks.revalidate_nextjs', 'revalidation'),
            (stocks.import1c.name, stocks.IMPORT_QUEUE),
            (stocks.update_1c_stocks.name, stocks.IMPORT_QUEUE),
            ('integrations.yookassa.tasks.get_receipt', 'default'),  # no route
            ('shop.tasks.update_cbrf_currencies', 'default'),  # not held up by a 1C import
        ):
            with self.subTest(name):
                self.assertEqual(queue_of(name), queue)

    def test_marketplace_and_carrier_tasks_run_on_the_integrations_queue(self):
        """ Each of them, not to wait behind customer mail on default """
        names = [name for name in app.tasks
                 if name.startswith(('integrations.ozon.', 'integrations.wb.', 'integrations.ym.', 'integrations.cdek.'))]
        self.assertGreater(len(names), 24)
        self.assertEqual({name: queue_of(name) for name in names if queue_of(name) != 'integrations'}, {})

    def test_queue_given_when_sent_wins(self):
        """ As the heartbeats of check_health and the queue of a beat schedule entry do """
        self.assertEqual(queue_of('shop.tasks.update_order', queue='default'), 'default')
        self.assertEqual(queue_of('shop.tasks.heartbeat', queue='import'), 'import')
