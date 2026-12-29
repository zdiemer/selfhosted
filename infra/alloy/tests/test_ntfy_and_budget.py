import re
import subprocess
import unittest
from pathlib import Path

import yaml

INFRA = Path(__file__).parents[2]


def config(name):
    return yaml.safe_load((INFRA / 'alloy' / name).read_text())['alloy']['configMap']['content']


class MonitoringTests(unittest.TestCase):
    def test_phase_filter_matches_export_guard(self):
        alloy = config('values.yaml')
        regex = re.search(r'regex\s*=\s*"(kube_pod_status_phase/[^"]+)"', alloy)[1]
        for phase in ('Pending', 'Running', 'Failed', 'Succeeded', 'Unknown'):
            samples = ('# HELP ignored\n\n'
                       f'kube_pod_status_phase{{pod="test",phase="{phase}"}} 0\n'
                       f'other{{phase="{phase}"}} 1\n')
            count = subprocess.check_output(
                ['awk', '-f', INFRA / 'kube-state-metrics/count-series.awk'],
                input=samples, text=True)
            dropped = bool(re.fullmatch(regex, 'kube_pod_status_phase/' + phase))
            self.assertEqual(count.strip(), f'2 {2 - dropped}')

    def test_ntfy(self):
        alloy = config('values.yaml')
        self.assertIn('infra/ntfy/metrics', alloy)
        self.assertIn('prometheus.relabel.ntfy.receiver', alloy)
        probe = config('values-probe.yaml')
        self.assertRegex(probe, r'name\s*= "ntfy"\s+address = "https://ntfy\.zachd\.duckdns\.org/v1/health"\s+module\s+= "http_dependency"')
