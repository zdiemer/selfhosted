"""Exercise the etcd-backup-overdue expression with Prometheus' query engine.

Run: PROMTOOL=/path/to/promtool python3 infra/grafana-dashboards/tests/test_etcd_backup_alert.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import yaml

root = Path(__file__).resolve().parents[1]
rule = next(r for r in json.loads((root / 'alerts/rules.json').read_text())
            if r['uid'] == 'sh-etcd-backup-overdue')
expr = rule['data'][0]['model']['expr']
threshold = rule['data'][1]['model']['conditions'][0]['evaluator']['params'][0]
assert threshold == 1
assert rule['notification_settings'] == {'receiver': 'unwired'}

HOUR = 3600
A, B = 'etcd-backup-zachd-ubuntu', 'etcd-backup-zachd-ubuntu-3'


def series(name, cronjob, value, ns='etcd-backup'):
    labels = f'cluster="home-k3s",namespace="{ns}",cronjob="{cronjob}",job="ksm"'
    return {'series': f'{name}{{{labels}}}', 'values': f'{value}+0x5'}


def ago(seconds):
    return 60 - seconds


def case(name, rows, expected):
    return {'name': name, 'interval': '1m', 'input_series': rows,
            'promql_expr_test': [{
                'expr': f'({expr}) > {threshold}', 'eval_time': '1m',
                'exp_samples': [{'labels': f'{{cronjob="{c}"}}', 'value': v}
                                for c, v in expected]}]}


tests = [
    case('both fresh', [
        series('kube_cronjob_created', A, ago(30 * 24 * HOUR)),
        series('kube_cronjob_status_last_successful_time', A, ago(12 * HOUR)),
        series('kube_cronjob_created', B, ago(30 * 24 * HOUR)),
        series('kube_cronjob_status_last_successful_time', B, ago(HOUR)),
    ], []),
    case('one server missed two runs', [
        series('kube_cronjob_created', A, ago(30 * 24 * HOUR)),
        series('kube_cronjob_status_last_successful_time', A, ago(39 * HOUR)),
        series('kube_cronjob_status_last_successful_time', B, ago(HOUR)),
    ], [(A, 39 / 26)]),
    case('never succeeded since creation', [
        series('kube_cronjob_created', A, ago(30 * HOUR)),
    ], [(A, 30 / 26)]),
    case('new, not run yet', [
        series('kube_cronjob_created', A, ago(HOUR)),
    ], []),
    case('other namespaces are ignored', [
        series('kube_cronjob_status_last_successful_time', 'etcd-backup-x', ago(90 * HOUR), ns='infra'),
    ], []),
]

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'test.yaml'
    path.write_text(yaml.safe_dump({'rule_files': [], 'evaluation_interval': '1m',
                                    'tests': tests}))
    subprocess.run([os.environ.get('PROMTOOL', 'promtool'), 'test', 'rules', str(path)],
                   check=True)
