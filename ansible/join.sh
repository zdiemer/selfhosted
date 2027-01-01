#!/usr/bin/env bash
# Join a new node to the cluster (#397). Replaces join-cluster.sh after its
# bootstrap: every setting comes from the inventory, nothing is asked.
#
#   1. On the new machine, as root: k3s-cluster/bootstrap.sh <node>
#      (Wi-Fi if it has no cable, hostname, Tailscale with SSH).
#   2. Here: add <node> to inventory/hosts.yml under servers or agents, and
#      under joining; write inventory/host_vars/<node>.yml. Merge that.
#   3. ./join.sh <node>
#   4. Take <node> out of joining (the check then fails if the Node vanishes).
#
# Steps, each stopping the script on failure:
#   - one tailnet SSH connection in the foreground, so a check-mode approval
#     link is in front of the owner before Ansible starts
#   - join.yml: host roles over tailnet SSH, then k3s with the token read
#     from a server, then wait for the Node to be Ready
#   - cordon it, then ./apply.sh <node> for the roles that need the Node
#   - registries.yaml (every node, idempotent) and the host guard (every
#     node: each one's peer set lists all the InternalIPs)
#   - reboot (GRUB, modules), wait for the new boot, uncordon, check
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[ $# -eq 1 ] || { echo "usage: $0 <node>" >&2; exit 2; }
node=$1
case "$node" in
    *[,:\*\!\&~]*|all|k3s|servers|agents|laptops|joining)
        echo "join.sh takes one node name: $node" >&2; exit 2 ;;
esac
[ -f "inventory/host_vars/$node.yml" ] || { echo "no inventory/host_vars/$node.yml" >&2; exit 2; }
export PYTHONWARNINGS=ignore::DeprecationWarning
uv sync --quiet
if [ ! -d collections/ansible_collections/kubernetes/core ]; then
    uv run ansible-galaxy collection install -r requirements.yml -p ./collections >/dev/null
fi

echo "== tailnet SSH to $node (approve the link if Tailscale prints one)"
tailscale ssh "root@$node" true

echo "== join.yml"
uv run ansible-playbook join.yml -e node="$node"

echo "== cordon until the first reboot is done"
kubectl cordon "$node"

echo "== apply.sh $node"
./apply.sh "$node"

echo "== registries.yaml (every node; unchanged ones are left alone)"
python3 ../infra/registry/apply-node-config.py

echo "== host guard (every node learns the new peer)"
python3 ../infra/host-containment/apply.py --apply

echo "== reboot"
boot=$(kubectl get node "$node" -o jsonpath='{.status.nodeInfo.bootID}')
onnode "$node" --unit join-reboot 'sleep 5; systemctl reboot'
for _ in $(seq 1 120); do
    now=$(kubectl get node "$node" -o jsonpath='{.status.nodeInfo.bootID}' 2>/dev/null || true)
    [ -n "$now" ] && [ "$now" != "$boot" ] && break
    sleep 5
done
[ "$now" != "$boot" ] || { echo "$node did not come back with a new boot ID in 10 min" >&2; exit 1; }
kubectl wait --for=condition=Ready "node/$node" --timeout=10m
kubectl uncordon "$node"

echo "== check"
DRIFT_REPORT="drift-$node-joined.md" ./check.sh --limit "$node"
echo "Joined. Now take $node out of the joining group in inventory/hosts.yml."
