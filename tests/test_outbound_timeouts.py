"""
Every call to another service gives up after a while: without a timeout a stalled one holds a worker's slot, or an
admin page, until the worker's time limit kills the task with no retry and no record. The project's code is read for
its calls of urllib's urlopen, http.client's connections and requests. See settings.py on how to run.
"""
import ast
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

PACKAGES = ('blog', 'forum', 'integrations', 'sewingworld', 'shop')
# Sber's calls wait for the business decision on Sber, and rarus, never installed, for the one on the bonus program
EXCLUDED = ('integrations/sber/', 'integrations/rarus/')
CONNECTIONS = {'urlopen', 'HTTPConnection', 'HTTPSConnection'}
REQUESTS = {'get', 'post', 'put', 'patch', 'delete', 'head', 'request'}


def outbound_calls(tree):
    """ The calls in the module's tree that reach another service """
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        name = function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else None
        if name in CONNECTIONS:
            yield node
        elif name in REQUESTS and isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name) \
                and function.value.id == 'requests':
            yield node


class OutboundTimeoutTests(SimpleTestCase):
    def test_every_call_has_a_timeout(self):
        base = Path(settings.BASE_DIR)
        found, missing = 0, []
        for package in PACKAGES:
            for path in sorted((base / package).rglob('*.py')):
                relative = path.relative_to(base).as_posix()
                if '/migrations/' in relative or relative.startswith(EXCLUDED):
                    continue
                for call in outbound_calls(ast.parse(path.read_text(), relative)):
                    found += 1
                    if not any(keyword.arg == 'timeout' for keyword in call.keywords):
                        missing.append(f'{relative}:{call.lineno}')
        self.assertGreater(found, 10)  # the scan finds them
        self.assertEqual(missing, [])
