"""
A retry with a limit of its own, limited_retry() in shop/tasks/common.py, and the later autoretries of the task.
See settings.py on how to run.
"""
import ast
from pathlib import Path
from unittest import mock

from celery.canvas import Signature
from celery.exceptions import Retry
from django.conf import settings
from django.test import SimpleTestCase

from shop.tasks.common import limited_retry
from shop.tasks.integrations import update_cbrf_currencies


class LimitedRetryTests(SimpleTestCase):
    def setUp(self):
        self.task = update_cbrf_currencies._get_current_object()  # autoretries OSError, three times by default
        # a run in a worker that has used the task's own retries up
        self.task.push_request(id='run', args=[], kwargs={}, retries=self.task.max_retries, called_directly=False, is_eager=False)
        self.addCleanup(self.task.pop_request)
        self.addCleanup(vars(self.task).pop, 'override_max_retries', None)
        self.published = self.enterContext(mock.patch.object(Signature, 'apply_async'))  # a retry queued again

    def autoretry(self):
        """ A later run of the task in the worker process, failing with an error that its autoretry takes """
        with mock.patch.object(self.task, '_orig_run', side_effect=OSError('down')):
            self.task.run()

    def test_a_later_autoretry_keeps_the_task_limit(self):
        with self.assertRaises(Retry):
            raise limited_retry(self.task, countdown=3600, max_retries=12)
        self.published.reset_mock()
        with self.assertRaises(OSError):  # the task's three retries are used up: the run fails
            self.autoretry()
        self.published.assert_not_called()

    def test_a_plain_retry_leaves_its_limit_to_later_autoretries(self):
        """ What limited_retry() is for; when Celery stops doing so, it can go """
        with self.assertRaises(Retry):
            raise self.task.retry(countdown=3600, max_retries=12)
        with self.assertRaises(Retry):
            self.autoretry()

    def test_tasks_give_a_limit_of_their_own_through_it(self):
        """ The Sber tasks wait for the business to decide on the integration """
        base = Path(settings.BASE_DIR)
        integrations = [path for path in (base / 'integrations').glob('*/tasks.py') if path.parent.name != 'sber']
        modules = [*(base / 'shop' / 'tasks').glob('*.py'), *integrations]
        self.assertGreater(len(modules), 8)
        plain = []
        for path in modules:
            for function in ast.walk(ast.parse(path.read_text())):
                if not isinstance(function, ast.FunctionDef) or function.name == 'limited_retry':
                    continue
                for call in ast.walk(function):
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == 'retry' \
                            and any(keyword.arg == 'max_retries' for keyword in call.keywords):
                        plain.append(f'{path.relative_to(base)}:{call.lineno}')
        self.assertEqual(plain, [])
