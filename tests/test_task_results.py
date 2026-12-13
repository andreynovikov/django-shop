"""
The rows of django_celery_results that sewingworld/signals.py records for monitoring before a task runs. See
settings.py on how to run.
"""
from types import SimpleNamespace

from celery import states
from django.db import connection, connections
from django.test import TransactionTestCase
from django_celery_results.models import TaskResult

from sewingworld.signals import create_task_on_received


def received(task_id):
    """ What a worker's main process gets when a task's message comes """
    return SimpleNamespace(task_name='shop.tasks.count_stocks', task_id=task_id, content_type='application/json',
                           argsrepr='()', kwargsrepr='{}')


class ReceivedTaskTests(TransactionTestCase):
    """ Out of a transaction, as in a worker, whose main process keeps its connection between tasks """
    serialized_rollback = True  # the content types and the current Site from migrations, which a flush would recreate

    def recorded(self):
        return sorted(TaskResult.objects.values_list('task_id', 'status'))

    def test_a_connection_that_the_server_dropped_is_replaced(self):
        create_task_on_received(received('t1'))
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_backend_pid()')
            pid = cursor.fetchone()[0]
        # The server ends the idle session, as after a timeout or a network failure. pg_terminate_backend() only
        # signals it, so the test waits for it to end.
        other = connections.create_connection('default')
        try:
            with other.cursor() as cursor:
                cursor.execute('SELECT pg_terminate_backend(%s, 5000)', [pid])
                self.assertTrue(cursor.fetchone()[0])
        finally:
            other.close()
        create_task_on_received(received('t2'))
        create_task_on_received(received('t3'))
        self.assertEqual(self.recorded(), [('t1', states.RECEIVED), ('t2', states.RECEIVED), ('t3', states.RECEIVED)])

    def test_a_closed_connection_is_replaced(self):
        """ The worker's log had InterfaceError: connection already closed """
        create_task_on_received(received('t1'))
        connection.connection.close()
        create_task_on_received(received('t2'))
        self.assertEqual(self.recorded(), [('t1', states.RECEIVED), ('t2', states.RECEIVED)])
