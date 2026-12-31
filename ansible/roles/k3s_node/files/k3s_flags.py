"""Print the k3s unit's kubelet args and config.yaml's kubelet-arg list as JSON.

Runs on the host. Never prints anything else from config.yaml: a server's
config can hold the join token.
"""
import json
import re
import shlex
import sys
from pathlib import Path

unit = Path('/etc/systemd/system/%s.service' % sys.argv[1]).read_text()
# ExecStartPre= lines come first; the continuation lines end in backslashes.
start = re.search(r'^ExecStart=((?:.*\\\n)*.*)$', unit, re.M).group(1)
tokens = shlex.split(start.replace('\\\n', ' '))
unit_args, other, i = {}, [], 0
while i < len(tokens):
    t = tokens[i]
    if t == '--kubelet-arg':
        i += 1
        t = '--kubelet-arg=' + tokens[i]
    if t.startswith('--kubelet-arg='):
        key, _, value = t[len('--kubelet-arg='):].partition('=')
        unit_args[key] = value
    elif t.startswith('--'):
        other.append(t)
    i += 1

config_args, keys = [], []
config = Path('/etc/rancher/k3s/config.yaml')
if config.exists():
    try:
        import yaml
        data = yaml.safe_load(config.read_text()) or {}
        keys = sorted(data)
        config_args = list(data.get('kubelet-arg') or [])
    except ImportError:
        keys = ['(python3-yaml missing)']
print(json.dumps({'unit_kubelet_args': unit_args, 'unit_other_flags': other,
                  'config_keys': keys, 'config_kubelet_args': config_args}))
