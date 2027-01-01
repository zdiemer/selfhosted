"""NAS rules (#479) against the deployed expressions, through promtool.

Run: PROMTOOL=/path/to/promtool python3 infra/grafana-dashboards/tests/test_nas_alert.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import yaml

RULES = {r['uid']: r for r in json.loads((Path(__file__).resolve().parents[1] / 'alerts/rules.json').read_text())}


def rule(uid):
    r = RULES[uid]
    ev = r['data'][1]['model']['conditions'][0]['evaluator']
    op = {'gt': '>', 'lt': '<'}[ev['type']]
    return f"({r['data'][0]['model']['expr']}) {op} {ev['params'][0]}"


C = 'cluster="home-k3s"'


def vdev(pool, kind, name, disks, online):
    tags = f'{C},pool="{pool}",kind="{kind}",vdev="{name}"'
    return [{'series': f'home_nas_vdev_disks{{{tags}}}', 'values': f'{disks}x15'},
            {'series': f'home_nas_vdev_disks_online{{{tags}}}', 'values': f'{online}x15'}]


def pool(name, online, allocated, size=1000):
    return [{'series': f'home_nas_pool_online{{{C},pool="{name}"}}', 'values': f'{online}x15'},
            {'series': f'home_nas_pool_allocated_bytes{{{C},pool="{name}"}}', 'values': f'{allocated}x15'},
            {'series': f'home_nas_pool_size_bytes{{{C},pool="{name}"}}', 'values': f'{size}x15'}]


series = (
    # healthy: 8/8, ONLINE, 65% allocated
    pool('healthy', 1, 650) + vdev('healthy', 'data', 'raidz2-0', 8, 8)
    # a failed cache device costs speed, not data: not a page
    + vdev('healthy', 'cache', 'nvme0', 1, 0)
    # one disk faulted: pool DEGRADED, 7/8 online, and past 75%
    + pool('degraded', 0, 760) + vdev('degraded', 'data', 'raidz2-0', 8, 7)
    # every disk ONLINE but the pool not (resilvering, suspended): still a page
    + pool('suspended', 0, 100) + vdev('suspended', 'data', 'raidz2-0', 8, 8)
    + [{'series': f'home_nas_disk_errors{{{C},pool="healthy",kind="data",vdev="raidz2-0",disk="sda",type="checksum"}}', 'values': '0x15'},
       {'series': f'home_nas_disk_errors{{{C},pool="healthy",kind="data",vdev="raidz2-0",disk="sdb",type="write"}}', 'values': '4x15'},
       {'series': f'home_nas_alerts{{{C},level="WARNING"}}', 'values': '3x15'},
       {'series': f'home_nas_alerts{{{C},level="CRITICAL"}}', 'values': '1x15'},
       {'series': f'home_nas_alerts{{{C},level="ERROR"}}', 'values': '0x15'}]
)

tests = [
    {'expr': rule('sh-nas-pool-degraded'), 'eval_time': '10m', 'exp_samples': [
        {'labels': '{pool="degraded"}', 'value': 2},
        {'labels': '{pool="suspended"}', 'value': 1}]},
    {'expr': rule('sh-nas-pool-filling'), 'eval_time': '10m', 'exp_samples': [
        {'labels': '{pool="degraded"}', 'value': 76}]},
    {'expr': rule('sh-nas-disk-errors'), 'eval_time': '10m', 'exp_samples': [
        {'labels': '{pool="healthy",vdev="raidz2-0",disk="sdb"}', 'value': 4}]},
    {'expr': rule('sh-nas-truenas-alert'), 'eval_time': '10m', 'exp_samples': [
        {'labels': '{}', 'value': 1}]},
]

# Stale: time() is 3600 at eval 60m. A read at 1000 s is 2600 s old (> 1800);
# one at 3000 s is fresh. A collector that never succeeded exports 0.
stale = [
    ([{'series': f'home_nas_last_success_timestamp_seconds{{{C}}}', 'values': '1000x60'}],
     [{'labels': '{}', 'value': 2600}]),
    ([{'series': f'home_nas_last_success_timestamp_seconds{{{C}}}', 'values': '3000x60'}], []),
    ([{'series': f'home_nas_last_success_timestamp_seconds{{{C}}}', 'values': '0x60'}],
     [{'labels': '{}', 'value': 3600}]),
]

assert RULES['sh-nas-metrics-stale']['noDataState'] == 'Alerting', 'an absent exporter must alert'
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'test.yaml'
    cases = [{'interval': '1m', 'input_series': series, 'promql_expr_test': tests}]
    cases += [{'interval': '1m', 'input_series': s, 'promql_expr_test': [
        {'expr': rule('sh-nas-metrics-stale'), 'eval_time': '60m', 'exp_samples': exp}]} for s, exp in stale]
    path.write_text(yaml.safe_dump({'rule_files': [], 'evaluation_interval': '1m', 'tests': cases}))
    subprocess.run([os.environ.get('PROMTOOL', 'promtool'), 'test', 'rules', str(path)], check=True)
