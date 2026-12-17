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

It writes `/etc/NetworkManager/conf.d/90-selfhosted-k8s-unmanaged.conf` so
NetworkManager never manages `cni0`, `flannel*` or pod `veth*` interfaces, and
applies it with `nmcli general reload conf` (no NetworkManager restart). Without
it, anything that restarts NetworkManager (`netplan apply`, a package upgrade)
detaches every pod's veth from `cni0`: the node stays Ready while every pod on
it loses networking (zachd-ubuntu-5, 2026-12-17). The step fails if a surviving
veth leaves the bridge or NetworkManager still reports a Kubernetes interface
as managed. Until it has run on a node, do not `netplan apply` or restart
NetworkManager there.

Last, it checks read-only that each node's default-route source address is its
Kubernetes InternalIP, and exits non-zero naming any node that drifted. Etcd
peer certificates and `infra/host-containment` allowlists are keyed to that
address. A control-plane node sourcing from another address keeps its
established etcd streams but cannot open new ones, so a lagging peer never
receives the snapshot it needs to rejoin. On 2026-12-16 zachd-ubuntu-3 stayed
NotReady for 25 h that way: zachd-ubuntu-5 sourced from a fresh DHCP lease
(`.29`) with `.21` hand-added as a secondary after the 2026-12-03 reboot. Every
node uses DHCP; pin each node's address with a router reservation, never a
hand-added secondary address, which a reboot or `netplan apply` drops. The
check also flags an InternalIP held only as a secondary, or any other IPv4 on
the interface, so a live `ip route replace ... src` stopgap does not hide drift.

`CI_NODES` (`zachd-ubuntu-laptop`, `-laptop-2`) are labelled
`infra.zachd.dev/ci-runner=preferred` and tainted with the same key as
`PreferNoSchedule`. The label is what `infra/actions-runner` runner pods prefer.
The taint steers other new pods elsewhere without evicting anything, so the
laptops keep room for CI bursts. Removing a node from `CI_NODES` clears both on
the next `--apply`.

The maintenance Job pins `nodeName`, bypassing the scheduler, so on a node whose
CPU requests are fully allocated the kubelet rejects it with `OutOfcpu` and the
run stops at that node. Free capacity there, or run the step's embedded code
over `tailscale ssh root@<node> 'python3 -'` (zachd-ubuntu-1, 2026-12-17).

This replaces Talaria's node-labeler CronJob and privileged Elasticsearch init
container. Provision these prerequisites before deploying Talaria on new nodes.
Legacy `talaria.io/memory-tier` labels can remain during migration; consumers now
use the shared key. Outage alerts belong to Grafana and the cluster dashboard
belongs to `infra/cluster-status`.
