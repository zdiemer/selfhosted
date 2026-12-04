# Shared node prerequisites

Run `python3 infra/node-configuration/apply.py` to review the inventory, then
add `--apply` when enrolling a node or changing its memory. The operator needs
cluster administrator access. No application holds node-write credentials and
no permanent privileged agent is deployed.

The script labels nodes below 6 GiB `infra.zachd.dev/memory-tier=low`, and others
`standard`, for soft scheduling preferences. It persists Elasticsearch's
`vm.max_map_count >= 262144` requirement on every eligible node without reducing
an existing larger value. Host changes use short-lived, token-free maintenance
Jobs, removed after verification. No reboot is required.

It also sets `tailscale set --accept-dns=false` on every node and verifies
`CorpDNS` is off. Nodes keep their DHCP/ISP resolvers and never resolve through
the tailnet's DNS. If the tailnet's global nameserver is a resolver running in
this cluster (infra/adguard), the nodes would otherwise depend on it to pull its
own image. The setting persists in tailscaled's state across reboots. The cost:
nodes can't resolve `*.ts.net` names (tailnet IPs and `tailscale ssh` still
work).

It also points `/etc/resolv.conf` at systemd-resolved's upstream list
(`/run/systemd/resolve/resolv.conf`) instead of its `127.0.0.53` stub. Every node
runs an svclb pod for infra/adguard with `hostPort: 53`, and the CNI portmap
rule behind it DNATs *any* local destination on port 53, so stub queries from
the host (containerd's image pulls included) were silently answered by AdGuard
through the pod network. When that path broke on 2026-12-03, the node could not
resolve anything. Upstream servers are not local addresses, so they are never
redirected. The switch refuses anything but the stock resolved symlink, checks
an upstream answers first, checks again after, and restores the previous link
on failure. Canary one node first: `apply.py --apply --node <name>`.

This replaces Talaria's node-labeler CronJob and privileged Elasticsearch init
container. Provision these prerequisites before deploying Talaria on new nodes.
Legacy `talaria.io/memory-tier` labels can remain during migration; consumers now
use the shared key. Outage alerts belong to Grafana and the cluster dashboard
belongs to `infra/cluster-status`.
