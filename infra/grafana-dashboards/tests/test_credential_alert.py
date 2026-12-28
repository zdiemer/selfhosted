"""Each credential alerts on its own, below 14 days, and an expired one stays firing."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import yaml

rule = next(r for r in json.loads((Path(__file__).resolve().parents[1] / 'alerts/rules.json').read_text()) if r['uid'] == 'sh-credential-expiring')
expr = rule['data'][0]['model']['expr']
threshold = rule['data'][1]['model']['conditions'][0]['evaluator']['params'][0]
assert threshold == 14, threshold
day = 86400
# promtool evaluates at t=0 + eval_time; time() is 0 at the start of the test.
rows = [{'series': f'home_credential_expiry_timestamp_seconds{{cluster="home-k3s",credential="{n}"}}', 'values': f'{v}+0x5'}
        for n, v in [('far', 30 * day), ('soon', 10 * day), ('expired', 0)]]
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'test.yaml'
    path.write_text(yaml.safe_dump({'rule_files': [], 'evaluation_interval': '1m', 'tests': [{'interval': '1m', 'input_series': rows, 'promql_expr_test': [
        {'expr': f'({expr}) < {threshold}', 'eval_time': '0m', 'exp_samples': [
            {'labels': '{cluster="home-k3s",credential="soon"}', 'value': 10},
            {'labels': '{cluster="home-k3s",credential="expired"}', 'value': 0}]}]}]}))
    subprocess.run([os.environ.get('PROMTOOL', 'promtool'), 'test', 'rules', str(path)], check=True)
