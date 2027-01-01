#!/usr/bin/env bash
# Apply the inventory to ONE node (#396): a check, the apply, then a check again.
# site.yml refuses an apply that matches more than one host.
#
#   ./apply.sh zachd-ubuntu-4            # reports: drift-<node>-{before,applied,after}.md
#   ./apply.sh zachd-ubuntu-4 -v
#
# Changed files take effect through the handlers (sysctl --system, journald,
# daemon-reload, logind/NetworkManager reload). Nothing here restarts k3s or
# iscsid, or reboots: those are reported as pending, for a drained node.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[ $# -ge 1 ] || { echo "usage: $0 <node> [ansible-playbook args]" >&2; exit 2; }
node=$1; shift
case "$node" in
    *[,:\*\!\&~]*|all|k3s|servers|agents|laptops)
        echo "apply.sh takes one node name, not a pattern or group: $node" >&2; exit 2 ;;
esac
[ -f "inventory/host_vars/$node.yml" ] || { echo "no inventory/host_vars/$node.yml" >&2; exit 2; }
export PYTHONWARNINGS=ignore::DeprecationWarning

echo "== check before"
DRIFT_REPORT="drift-$node-before.md" ./check.sh --limit "$node" "$@"

echo "== apply"
DRIFT_REPORT="drift-$node-applied.md" uv run ansible-playbook site.yml --diff --limit "$node" -e apply=true "$@"

echo "== check after"
DRIFT_REPORT="drift-$node-after.md" ./check.sh --limit "$node" "$@"

kubectl get node "$node" --no-headers
