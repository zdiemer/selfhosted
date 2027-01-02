#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Every node's InternalIP must be in monitoringNodes. A missing one fails
# nowhere else: Alloy's scrape of that node is refused by NetworkPolicy and the
# node silently drops out of every node panel and alert. zachd-ubuntu-laptop-2
# went unmonitored that way, behind a stale entry, for at least 40 days.
python3 - "$HERE/values.yaml" <<'PY'
import json, subprocess, sys, yaml
listed = {c.split('/')[0] for c in yaml.safe_load(open(sys.argv[1]))['monitoringNodes']}
nodes = json.loads(subprocess.check_output(['kubectl', 'get', 'nodes', '-o', 'json']))['items']
ips = {}
for n in nodes:
    for a in n['status'].get('addresses', []):
        if a['type'] == 'InternalIP' and ':' not in a['address']:
            ips[n['metadata']['name']] = a['address']
missing = {n: ip for n, ip in ips.items() if ip not in listed}
stale = sorted(listed - set(ips.values()))
if stale:
    print(f"warning: monitoringNodes lists addresses no node has: {', '.join(stale)}")
if missing:
    for n, ip in sorted(missing.items()):
        print(f"FAIL: {n} ({ip}) is not in monitoringNodes; Alloy cannot scrape it")
    sys.exit(1)
PY

python3 "${HERE}/../../infra/pod-security/namespace.py" ensure infra
helm upgrade --install shared-isolation "$HERE" -n infra --wait --timeout 120s
