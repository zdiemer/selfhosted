#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Fail before reading secrets or making any remote change until live review.
python3 - "$HERE/config.yml" <<'PY'
import sys, yaml, ipaddress
config = yaml.safe_load(open(sys.argv[1]))
if not config['live_configuration_reviewed']:
    sys.exit('Live egress configuration has not been reviewed; adoption is blocked.')
ipaddress.IPv4Address(config['public_ipv4'])
PY
# The relay's backends are every k3s node's tailnet address. A node that joined
# or left since the last edit leaves a dead backend or an unused one, and
# nothing else reports it: laptop-1 stayed listed for months after it left.
python3 - "$HERE/config.yml" <<'PY'
import json, subprocess, sys, yaml
config = yaml.safe_load(open(sys.argv[1]))
nodes = json.loads(subprocess.run(['kubectl', 'get', 'nodes', '-o', 'json'], check=True,
                                  capture_output=True, text=True).stdout)['items']
names = {n['metadata']['name'] for n in nodes}
status = json.loads(subprocess.run(['tailscale', 'status', '--json'], check=True,
                                   capture_output=True, text=True).stdout)
peers = list((status.get('Peer') or {}).values()) + [status['Self']]
want = {p['TailscaleIPs'][0]: p['HostName'] for p in peers if p['HostName'] in names}
missing = names - set(want.values())
if missing:
    sys.exit('No tailnet address for node(s): ' + ', '.join(sorted(missing)))
for key in ['media_nodes', 'minecraft_nodes']:
    have = set(config[key])
    if have != set(want):
        extra = ', '.join(sorted(have - set(want))) or 'none'
        absent = ', '.join(sorted(want[a] for a in set(want) - have)) or 'none'
        sys.exit(f'{key} differs from the cluster: not a node {extra}; node(s) missing {absent}')
PY
source "$HERE/../../scripts/lib/secret-values.sh"
_sv_session
export EGRESS_SECRET_DIR="$SV_DIR"
op read 'op://homelab/egress-sfo3-production/secrets.json' > "$SV_DIR/secrets.json"
chmod 600 "$SV_DIR/secrets.json"
export ANSIBLE_LOCAL_TEMP="$SV_DIR/ansible"
export ANSIBLE_PIPELINING=true
PLAYBOOK=site.yml
if [[ ${1:-} == --reboot ]]; then
  PLAYBOOK=reboot.yml
  shift
fi
uv run --with ansible-core==2.19.3 ansible-playbook -i "$HERE/inventory.yml" "$HERE/$PLAYBOOK" "$@"
