"""NAS collector: metric lines from TrueNAS API shapes, poll failure, chart render (#479)."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / 'scripts'))
spec = importlib.util.spec_from_file_location('nas_collector', HERE / 'scripts/nas_collector.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)


def disk(name, status='ONLINE', errors=(0, 0, 0)):
    r, w, c = errors
    return {'type': 'DISK', 'name': f'part-{name}', 'disk': name, 'status': status,
            'stats': {'read_errors': r, 'write_errors': w, 'checksum_errors': c}}


def pool(children, status='ONLINE', healthy=True, spares=()):
    # The shape pool.query returned for vault on 2027-01-01, trimmed.
    return {'name': 'vault', 'status': status, 'healthy': healthy,
            'size': 223973954551808, 'allocated': 145523820638208,
            'topology': {'data': [{'type': 'RAIDZ2', 'name': 'raidz2-0', 'status': status,
                                   'children': children}],
                         'cache': [], 'log': [], 'special': [], 'dedup': [],
                         'spare': list(spares)}}


DATASETS = [{'id': 'vault', 'used': {'parsed': 103462578893856}, 'available': {'parsed': 55635727140992}}]
EIGHT = [disk(f'sd{c}') for c in 'abcdefgh']


def values(lines, prefix):
    return {l.rsplit(' ', 1)[0]: float(l.rsplit(' ', 1)[1]) for l in lines if l.startswith(prefix)}


class PoolMetricsTest(unittest.TestCase):
    def test_healthy_pool(self):
        lines = m.pool_metrics([pool(EIGHT)], DATASETS, [])
        self.assertIn('home_nas_pool_online{pool="vault"} 1', lines)
        self.assertIn('home_nas_pool_healthy{pool="vault"} 1', lines)
        self.assertIn('home_nas_pool_size_bytes{pool="vault"} 223973954551808', lines)
        self.assertIn('home_nas_pool_allocated_bytes{pool="vault"} 145523820638208', lines)
        self.assertIn('home_nas_dataset_used_bytes{pool="vault"} 103462578893856', lines)
        self.assertIn('home_nas_dataset_available_bytes{pool="vault"} 55635727140992', lines)
        tags = 'pool="vault",kind="data",vdev="raidz2-0"'
        self.assertIn(f'home_nas_vdev_disks{{{tags}}} 8', lines)
        self.assertIn(f'home_nas_vdev_disks_online{{{tags}}} 8', lines)
        self.assertIn(f'home_nas_disk_errors{{{tags},disk="sdc",type="checksum"}} 0', lines)

    def test_faulted_and_pulled_disks_count_against_the_vdev(self):
        # A pulled disk loses its device name; it still counts as a member.
        pulled = {'type': 'DISK', 'name': '7311b2c4', 'disk': None, 'status': 'UNAVAIL', 'stats': {}}
        kids = EIGHT[:6] + [disk('sdg', 'FAULTED', (3, 120, 0)), pulled]
        lines = m.pool_metrics([pool(kids, status='DEGRADED', healthy=False)], DATASETS, [])
        self.assertIn('home_nas_pool_online{pool="vault"} 0', lines)
        tags = 'pool="vault",kind="data",vdev="raidz2-0"'
        self.assertIn(f'home_nas_vdev_disks{{{tags}}} 8', lines)
        self.assertIn(f'home_nas_vdev_disks_online{{{tags}}} 6', lines)
        self.assertIn(f'home_nas_disk_errors{{{tags},disk="sdg",type="write"}} 120', lines)

    def test_available_spare_is_not_a_missing_disk(self):
        lines = m.pool_metrics([pool(EIGHT, spares=[disk('sdi', 'AVAIL')])], DATASETS, [])
        self.assertIn('home_nas_vdev_disks_online{pool="vault",kind="spare",vdev="part-sdi"} 1', lines)

    def test_alert_counts_skip_dismissed_and_cover_every_level(self):
        alerts = [{'level': 'WARNING', 'dismissed': False}, {'level': 'CRITICAL', 'dismissed': False},
                  {'level': 'CRITICAL', 'dismissed': True}, {'level': 'INFO', 'dismissed': False}]
        got = values(m.pool_metrics([], [], alerts), 'home_nas_alerts')
        self.assertEqual(got['home_nas_alerts{level="CRITICAL"}'], 1)
        self.assertEqual(got['home_nas_alerts{level="WARNING"}'], 1)
        self.assertEqual(got['home_nas_alerts{level="EMERGENCY"}'], 0)
        self.assertEqual(len(got), len(m.LEVELS))


class CollectorTest(unittest.TestCase):
    def test_failed_poll_keeps_last_lines_and_reports_failure(self):
        c = m.Collector(interval=300)
        with patch.object(c, 'poll', return_value=['home_nas_pool_online{pool="vault"} 1']):
            c.run_once()
        first = c.last_success
        self.assertGreater(first, 0)
        with patch.object(c, 'poll', side_effect=OSError('timed out')):
            c.run_once()
        out = c.metrics()
        self.assertIn('home_nas_pool_online{pool="vault"} 1', out)
        self.assertIn('home_nas_collection_success 0', out)
        self.assertIn(f'home_nas_last_success_timestamp_seconds {first}', out)

    def test_never_succeeded_reports_zero(self):
        self.assertEqual(m.Collector(interval=300).metrics(),
                         ['home_nas_collection_success 0', 'home_nas_last_success_timestamp_seconds 0'])

    def test_nas_cli_loads_as_module(self):
        # The chart ships infra/truenas/nas as scripts/nas.py through a symlink.
        nas = m.load_nas(HERE / 'scripts/nas.py')
        for name in ('WebSocket', 'Client', 'find_ca', 'HOST', 'API_VERSION'):
            self.assertTrue(hasattr(nas, name), name)


@unittest.skipUnless(shutil.which('helm'), 'helm not installed')
class ChartTest(unittest.TestCase):
    def render(self, *args):
        return subprocess.run(['helm', 'template', 'he', str(HERE), *args],
                              capture_output=True, text=True)

    def test_renders_collector_key_and_ca(self):
        r = self.render('--set', 'nas.username=u', '--set', 'nas.apiKey=k')
        self.assertEqual(r.returncode, 0, r.stderr)
        for needle in ('nas_collector.py: |', 'nas.py: |', 'BEGIN CERTIFICATE',
                       'name: health-exporter-nas', 'name: NAS_API_KEY', 'value: /app/truenas-api.crt'):
            self.assertIn(needle, r.stdout)

    def test_refuses_to_render_without_the_key(self):
        r = self.render()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('upgrade.sh', r.stderr)

    def test_disabled_renders_without_a_key(self):
        r = self.render('--set', 'nas.enabled=false')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('health-exporter-nas', r.stdout)


if __name__ == '__main__':
    unittest.main()
