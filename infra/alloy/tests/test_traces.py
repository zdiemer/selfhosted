import re
import unittest
from pathlib import Path

import yaml

INFRA = Path(__file__).parents[2]


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.values = yaml.safe_load((INFRA / 'alloy/values-traces.yaml').read_text())
        self.config = self.values['alloy']['configMap']['content']

    def test_one_replica_sees_every_span_of_a_trace(self):
        self.assertEqual(self.values['controller'], {'type': 'deployment', 'replicas': 1})

    def test_the_decision_outlasts_the_edge_timeout(self):
        wait = int(re.search(r'decision_wait = "(\d+)s"', self.config)[1])
        self.assertGreater(wait, 60)

    def test_senders_are_admitted_on_both_sides(self):
        ports = {p['port'] for p in self.values['alloy']['extraPorts']}
        shared = yaml.safe_load((INFRA / 'shared-isolation/values.yaml').read_text())
        senders = {s['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name']
                   for s in shared['traceSenders']}
        apps = yaml.safe_load((INFRA / 'application-isolation/values.yaml').read_text())
        for namespace in senders:
            rule = next(r for rules in apps['dependencies'][namespace].values() for r in rules
                        if r['to'][0]['podSelector']['matchLabels'].get(
                            'app.kubernetes.io/instance') == 'alloy-traces')
            self.assertEqual({p['port'] for p in rule['ports']}, ports)
