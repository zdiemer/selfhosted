import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).parents[1] / 'talaria-postgres.py'
FULL, USERS = 'a' * 64, 'b' * 64


def render(*args):
    out = subprocess.run([sys.executable, SCRIPT, FULL, '--name', 'talaria-drill-test', *args],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)['items']


class TalariaDrill(unittest.TestCase):
    def test_full_restore_alone_skips_user_tables(self):
        pvc, policy, job = render()
        pod = job['spec']['template']['spec']
        self.assertEqual(pvc['spec']['resources']['requests']['storage'], '400Gi')
        self.assertEqual(job['spec']['activeDeadlineSeconds'], 21600)
        self.assertEqual((policy['spec']['ingress'], policy['spec']['egress']), ([], []))
        self.assertNotIn(USERS, pod['initContainers'][0]['command'][-1])
        self.assertNotIn('USER_TABLES_VERIFIED', pod['containers'][0]['command'][-1])

    def test_user_tables_load_after_the_full_restore(self):
        pvc, _, job = render('--user-tables', USERS, '--size', '700Gi', '--hours', '12')
        pod = job['spec']['template']['spec']
        self.assertEqual(pvc['spec']['resources']['requests']['storage'], '700Gi')
        self.assertEqual(job['spec']['activeDeadlineSeconds'], 43200)
        restore = pod['initContainers'][0]['command'][-1]
        self.assertIn(f'restore {FULL} --target /work --include /dump/talaria-dump.pgdump', restore)
        self.assertIn(f'restore {USERS} --target /work --include /dump/talaria-user-tables.pgdump', restore)
        self.assertTrue(pod['volumes'][1]['persistentVolumeClaim']['readOnly'])
        script = pod['containers'][0]['command'][-1]
        self.assertLess(script.index('RESTORE_VERIFIED'), script.index('TRUNCATE'))
        self.assertTrue(script.rstrip().endswith('USER_TABLES_VERIFIED'))
        self.assertNotIn('$$', script)

    def test_rejects_unpinned_snapshot_or_odd_size(self):
        for args in (['--user-tables', 'latest'], ['--size', '1T'], ['--size', '400Gi;id']):
            with self.subTest(args=args):
                run = subprocess.run([sys.executable, SCRIPT, FULL, '--name', 'x', *args], capture_output=True)
                self.assertNotEqual(run.returncode, 0)


if __name__ == '__main__':
    unittest.main()
