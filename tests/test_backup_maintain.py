"""
deploy/backup/maintain.sh leaves the outcome of each job in the repository, and check_health on the production server
reads it through an append-only restic-rest-server, see shop/health.py. With the real tools, skipped without them.
"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from unittest import mock, skipUnless

from django.conf import settings
from django.test import TestCase

from shop import health

MAINTAIN = os.path.join(settings.BASE_DIR, 'deploy', 'backup', 'maintain.sh')
REST_SERVER = shutil.which('rest-server') or shutil.which('restic-rest-server')


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@skipUnless(shutil.which('restic') and shutil.which('jq') and REST_SERVER, 'needs restic, jq and rest-server')
class MaintainTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.repo = os.path.join(self.tmp, 'repo')
        self.settings = os.path.join(self.tmp, 'db-backup')
        with open(self.settings, 'w') as f:
            f.write('DB_HOSTS="present missing"\n')
        self.env = {**os.environ, 'RESTIC_REPOSITORY': self.repo, 'RESTIC_PASSWORD': 'test',
                    'RESTIC_CACHE_DIR': os.path.join(self.tmp, 'cache'), 'DB_BACKUP_SETTINGS': self.settings}
        for name in ('ALERT_EMAIL', 'ALERT_CMD'):
            self.env.pop(name, None)
        self.restic('init')
        self.restic('backup', '--stdin', '--stdin-filename', 'full.pgdump', '--host', 'present', '--tag', 'full',
                    input='dump')

    def restic(self, *args, input=None):
        return subprocess.run(['restic', *args], env=self.env, input=input, capture_output=True, text=True,
                              check=True).stdout

    def maintain(self, command):
        return subprocess.run([MAINTAIN, command], env=self.env, capture_output=True, text=True)

    def outcomes(self):
        snapshots = json.loads(self.restic('snapshots', '--json', '--tag', 'maintenance'))
        return sorted(tag for snapshot in snapshots for tag in snapshot['tags'] if tag != 'maintenance')

    def serve(self):
        """ The repository through an append-only rest-server, as the production server sees it """
        port = free_port()
        server = subprocess.Popen([REST_SERVER, '--path', self.tmp, '--listen', f'127.0.0.1:{port}', '--no-auth',
                                   '--append-only'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        for _ in range(100):
            try:
                socket.create_connection(('127.0.0.1', port), timeout=0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        return f'rest:http://127.0.0.1:{port}/repo/'

    def test_a_failed_job_reaches_the_health_check_through_rest_server(self):
        run = self.maintain('fresh')
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn('missing has no database snapshots', run.stdout)
        self.assertEqual(self.outcomes(), ['job:fresh', 'status:failed'])

        remote = {'RESTIC_REPOSITORY': self.serve(), 'RESTIC_PASSWORD': 'test',
                  'RESTIC_CACHE_DIR': os.path.join(self.tmp, 'server-cache')}
        with mock.patch.dict(os.environ, remote):
            state = health.read_backups()
        self.assertEqual(state.error, '')
        fresh = state.jobs['fresh']
        self.assertFalse(fresh.ok)
        self.assertIn('missing has no database snapshots', fresh.log)
        raised, restored = health.check_backups(state)
        self.assertEqual([notice['operation'] for notice in raised], ['backup.fresh'])

    def test_a_job_that_succeeds_says_so_and_prune_keeps_the_newest_outcomes(self):
        with open(self.settings, 'w') as f:
            f.write('DB_HOSTS=present\n')
        self.assertEqual(self.maintain('fresh').returncode, 0)
        run = self.maintain('prune')
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.outcomes(), ['job:fresh', 'job:prune', 'status:ok', 'status:ok'])

        # Older than KEEP_MAINTENANCE behind the newest of its job and status: forgotten
        self.restic('backup', '--stdin', '--stdin-filename', 'maintenance.log', '--host', socket.gethostname(),
                    '--tag', 'maintenance', '--tag', 'job:fresh', '--tag', 'status:ok', '--time', '2020-01-01 00:00:00',
                    input='old')
        self.assertEqual(self.maintain('prune').returncode, 0)
        self.assertEqual(self.outcomes(), ['job:fresh', 'job:prune', 'job:prune', 'status:ok', 'status:ok', 'status:ok'])

    def test_a_repository_that_does_not_answer(self):
        # restic retries a refused connection for minutes, and so meets the timeout
        with mock.patch.dict(os.environ, {'RESTIC_REPOSITORY': f'rest:http://127.0.0.1:{free_port()}/repo/',
                                          'RESTIC_PASSWORD': 'test'}), mock.patch.object(health, 'BACKUP_TIMEOUT', 3):
            state = health.read_backups()
        self.assertEqual(state.error, 'Нет ответа: restic snapshots не завершился за 3 с')
