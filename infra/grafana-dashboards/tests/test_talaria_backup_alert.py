"""Exercise the Talaria backup-overdue expression with Prometheus' query engine.

Run: PROMTOOL=/path/to/promtool python3 infra/grafana-dashboards/tests/test_talaria_backup_alert.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import yaml

root = Path(__file__).resolve().parents[1]
rule = next(r for r in json.loads((root / 'alerts/rules.json').read_text())
            if r['uid'] == 'sh-talaria-db-backup-overdue')
expr = rule['data'][0]['model']['expr']
threshold = rule['data'][1]['model']['conditions'][0]['evaluator']['params'][0]
assert threshold == 1

DAY = 86400
FULL, USERS = 'talaria-postgres-backup', 'talaria-user-tables-backup'


def series(name, cronjob, value):
    labels = f'cluster="home-k3s",namespace="talaria",cronjob="{cronjob}",job="ksm"'
    return {'series': f'{name}{{{labels}}}', 'values': f'{value}+0x5'}


def case(name, rows, expected):
    # Evaluated at t=0 offset by `now`, so ages are now - value.
    return {'name': name, 'interval': '1m', 'input_series': rows,
            'promql_expr_test': [{
                'expr': f'({expr}) > {threshold}', 'eval_time': '1m',
                'exp_samples': [{'labels': f'{{cronjob="{c}"}}', 'value': v}
                                for c, v in expected]}]}


# time() is 60 at eval_time 1m, so a timestamp of 60 - age has that age.
def ago(seconds):
    return 60 - seconds


tests = [
    case('both fresh', [
        series('kube_cronjob_created', FULL, ago(30 * DAY)),
        series('kube_cronjob_status_last_successful_time', FULL, ago(7 * DAY)),
        series('kube_cronjob_created', USERS, ago(30 * DAY)),
        series('kube_cronjob_status_last_successful_time', USERS, ago(DAY)),
    ], []),
    case('weekly dump missed a run', [
        series('kube_cronjob_created', FULL, ago(30 * DAY)),
        series('kube_cronjob_status_last_successful_time', FULL, ago(9 * DAY)),
        series('kube_cronjob_created', USERS, ago(30 * DAY)),
        series('kube_cronjob_status_last_successful_time', USERS, ago(DAY)),
    ], [(FULL, 9 / 8)]),
    case('daily dump missed a run', [
        series('kube_cronjob_created', USERS, ago(30 * DAY)),
        series('kube_cronjob_status_last_successful_time', USERS, ago(2 * DAY)),
    ], [(USERS, 2 * DAY / 93600)]),
    case('new daily CronJob, not run yet', [
        series('kube_cronjob_created', USERS, ago(3600)),
    ], []),
    case('daily CronJob that never succeeded', [
        series('kube_cronjob_created', USERS, ago(2 * DAY)),
    ], [(USERS, 2 * DAY / 93600)]),
    case('other cronjobs are ignored', [
        {'series': 'kube_cronjob_status_last_successful_time{cluster="home-k3s",'
                   'namespace="talaria",cronjob="something-else"}',
         'values': f'{ago(30 * DAY)}+0x5'},
    ], []),
]

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'test.yaml'
    path.write_text(yaml.safe_dump({'rule_files': [], 'evaluation_interval': '1m',
                                    'tests': tests}))
    subprocess.run([os.environ.get('PROMTOOL', 'promtool'), 'test', 'rules', str(path)],
                   check=True)
