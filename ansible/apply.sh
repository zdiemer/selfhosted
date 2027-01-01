#!/usr/bin/env bash
# Apply the inventory to ONE node (#396): a check, the apply, then a check again.
# site.yml refuses an apply that matches more than one host.
#
#   ./apply.sh zachd-ubuntu-4              # config only; reports drift-<node>-*.md
#   ./apply.sh zachd-ubuntu-4 --upgrade    # also Tailscale, k3s and kernel versions
#   ./apply.sh zachd-ubuntu-4 -v
#
# Changed files take effect through the handlers (sysctl --system, journald,
# daemon-reload, logind/NetworkManager reload). Without --upgrade nothing here
# restarts k3s or iscsid, or reboots: those are reported as pending.
#
# --upgrade brings the node to the inventory's tailscale_version, k3s_version
# and kernel_version (roles/upgrade). The kernel step drains and reboots; the
# k3s step goes servers first and needs tailscale ssh, so when k3s differs this
# script opens an ssh session first, in the foreground. If Tailscale's check
# mode wants the owner, onnode prints the login link and waits for it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[ $# -ge 1 ] || { echo "usage: $0 <node> [--upgrade] [ansible-playbook args]" >&2; exit 2; }
node=$1; shift
case "$node" in
    *[,:\*\!\&~]*|all|k3s|servers|agents|laptops)
        echo "apply.sh takes one node name, not a pattern or group: $node" >&2; exit 2 ;;
esac
[ -f "inventory/host_vars/$node.yml" ] || { echo "no inventory/host_vars/$node.yml" >&2; exit 2; }

upgrade=false
args=()
for a in "$@"; do
    if [ "$a" = --upgrade ]; then upgrade=true; else args+=("$a"); fi
done
export PYTHONWARNINGS=ignore::DeprecationWarning

if $upgrade; then
    want=$(uv run python -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["k3s_version"])' \
        inventory/group_vars/all.yml)
    have=$(kubectl get node "$node" -o jsonpath='{.status.nodeInfo.kubeletVersion}')
    if [ "$want" != "$have" ]; then
        echo "== k3s $have -> $want needs tailscale ssh; opening a session first"
        onnode "$node" --via ssh true
    fi
fi

echo "== check before"
DRIFT_REPORT="drift-$node-before.md" ./check.sh --limit "$node" ${args[@]+"${args[@]}"}

echo "== apply$($upgrade && echo ' (with --upgrade)')"
DRIFT_REPORT="drift-$node-applied.md" uv run ansible-playbook site.yml --diff --limit "$node" \
    -e apply=true -e upgrade="$upgrade" ${args[@]+"${args[@]}"}

echo "== check after"
DRIFT_REPORT="drift-$node-after.md" ./check.sh --limit "$node" ${args[@]+"${args[@]}"}

kubectl get node "$node" --no-headers
