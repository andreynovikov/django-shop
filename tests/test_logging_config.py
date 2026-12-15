"""
The logging of the running site, which tests replace (see settings.py): checked as configured, not by logging.
"""
import os

from django.test import SimpleTestCase

from sewingworld.settings import BASE_DIR
from sewingworld.settings.logging import LOGGING


class LoggingConfigTests(SimpleTestCase):
    def test_files_are_in_the_projects_logs_from_any_directory(self):
        files = [handler['filename'] for handler in LOGGING['handlers'].values() if 'filename' in handler]
        self.assertTrue(files)
        for filename in files:
            with self.subTest(filename=filename):
                self.assertEqual(os.path.dirname(filename), os.path.join(BASE_DIR, 'logs'))

    def test_no_record_reaches_a_handler_twice(self):
        """ A logger's records go to its handlers, then, while it propagates, to those of the loggers above it """
        loggers = LOGGING['loggers']
        for name, logger in loggers.items():
            with self.subTest(logger=name):
                reached = list(logger.get('handlers', []))
                propagate = logger.get('propagate', True)
                parent = name
                while propagate and '.' in parent:
                    parent = parent.rpartition('.')[0]
                    if parent in loggers:
                        reached += loggers[parent].get('handlers', [])
                        propagate = loggers[parent].get('propagate', True)
                self.assertEqual(len(reached), len(set(reached)), reached)
