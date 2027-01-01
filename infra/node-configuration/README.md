# Shared node prerequisites

Per-node desired state (CI runners, power profiles, exit nodes, node-ip IPv6
pins, the memory-tier threshold) is read from the Ansible inventory,
[`ansible/inventory`](../../ansible/inventory/), not from constants here.
`ansible/check.sh` reports every node's drift from that inventory across
everything this script and `k3s-cluster/join-cluster.sh` set. The Ansible
roles take these steps over in #396 and #397.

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
node uses DHCP, and since 2027-01-01 the eero reserves each node's address
(#168, list in `docs/cold-start.md` step 0). Pin a new node's address the same
way, never with a hand-added secondary address, which a reboot or
`netplan apply` drops. The
check also flags an InternalIP held only as a secondary, or any other IPv4 on
the interface, so a live `ip route replace ... src` stopgap does not hide drift.

It also owns the k3s unit's `tailscale.conf` drop-in
(`/etc/systemd/system/k3s{,-agent}.service.d/`): k3s starts after `tailscaled`
and restarts every 10 s with no start limit. The hand-made copy had
`StartLimitIntervalSec=0` under `[Service]`, where systemd ignores it, so the
default 5-starts-per-10-s limit applied. The step writes it under `[Unit]` and
runs only `systemctl daemon-reload`, then checks k3s's main PID did not change.

Nodes with `ci_runner: true` in host_vars (`zachd-ubuntu-laptop`, `-laptop-2`) are labelled
`infra.zachd.dev/ci-runner=preferred` and tainted with the same key as
`PreferNoSchedule`. The label is what `infra/actions-runner` runner pods prefer.
The taint steers other new pods elsewhere without evicting anything, so the
laptops keep room for CI bursts. Setting it back to false clears both on
the next `--apply`.

The maintenance Job pins `nodeName`, bypassing the scheduler, so on a node whose
CPU requests are fully allocated the kubelet rejects it with `OutOfcpu` and the
run stops at that node. Free capacity there, or run the step's embedded code
with `onnode <node> -f step.py -- python3 -` (zachd-ubuntu-1, 2026-12-17). The
`onnode` helper pod requests no CPU, so `OutOfcpu` does not stop it.

This replaces Talaria's node-labeler CronJob and privileged Elasticsearch init
container. Provision these prerequisites before deploying Talaria on new nodes.
Legacy `talaria.io/memory-tier` labels can remain during migration; consumers now
use the shared key. Outage alerts belong to Grafana and the cluster dashboard
belongs to `infra/cluster-status`.

## CPU power profiles

A node's `power_profile` in host_vars gives it RAPL package limits (`pl1_w`,
`pl2_w`), a cpufreq governor and an EPP hint. `--apply` installs them as a
oneshot unit, `selfhosted-power-profile.service`, which runs
`/usr/local/sbin/selfhosted-power-profile`. The unit applies them immediately
and again at every boot. It is ordered after `cpufrequtils` (whose
`/etc/default/cpufrequtils` would otherwise reset the governor) and before
`thermald` (which takes the RAPL limits it finds at start as its ceiling, then
raises PL1 back toward it as the CPU cools). Without a config file,
thermald also uses PL1 as a cooling knob and raises it as far as the CPU's TDP,
so a profile that sets RAPL limits must also set `thermald: 'off'`. That
disables thermald and leaves a marker, so dropping the key or the profile turns
it back on. ubuntu-2's 45 W cap crept to 100 W, and after a thermald restart to
61-65 W, within half an hour. Profiles that only change the governor restart a
running thermald instead. `boost: False` disables turbo/boost
(`cpufreq/boost`, or `intel_pstate/no_turbo` on Intel). If a
node's profile is set to null, the next `--apply` removes its unit, and firmware
defaults come back at the following boot. Check a node with
`systemctl status selfhosted-power-profile` and
`cat /sys/class/powercap/intel-rapl:0/constraint_*_power_limit_uw`.

Only zachd-ubuntu-2, a 2018 Mac mini whose fan Linux can't control, has one:
45/55 W, `powersave`, `balance_performance`. The benchmark numbers are in the
comment above its `power_profile` and in #381. Measure before you add a profile.
On ubuntu-2 the cooler was the limit at 52 W, far below the 100 W PL1, so the
65 W cap the issue first suggested would never have engaged.

## Kubelet reservations (not managed by apply.py)

The kubelet's reservations are `--kubelet-arg` flags in each host's
`/etc/systemd/system/k3s.service` (servers) or `k3s-agent.service` (agents),
not anything this script writes. Command-line flags beat a
`kubelet.conf.d` drop-in, so edit the unit. Current values:

| Nodes | `kube-reserved` | `system-reserved` | `eviction-hard` / `-soft` |
|---|---|---|---|
| agents | `cpu=200m,memory=768Mi` | `cpu=200m,memory=1Gi` | `memory.available<512Mi` / `<768Mi` |
| servers `zachd-ubuntu-3`, `-5` | `cpu=200m,memory=2560Mi` | `cpu=200m,memory=1Gi` | same |
| server `zachd-ubuntu` (older unit) | `cpu=100m,memory=2560Mi` | `cpu=100m,memory=256Mi` | `<256Mi` / none |

Servers reserve more because `k3s.service` there runs the API server, etcd and
the controllers as well as the kubelet and containerd. On 2026-12-27 it held
2.1-2.9 GiB anonymous plus ~1 GiB of hot etcd/file pages, against agents'
~0.5 GiB anonymous. At 768Mi the scheduler and the `kubepods` cgroup ceiling
treated ~2 GiB of the server's memory as free for pods. On zachd-ubuntu-3,
beside Talaria's Postgres primary, that ended in daily 2-8% MemAvailable dips
and a node-level OOM that killed dbus (2026-12-24). With the honest
reservation, an overrun hits the `kubepods` cgroup's own OOM killer (a pod
restarts) before it can freeze the node's etcd member.

To change one: edit the flag on the host, `systemctl daemon-reload`, restart
k3s, and poll `127.0.0.1:10248/healthz` with an automatic revert, one server at
a time, checking `/readyz?verbose` etcd between servers (see the
node-host-rollout procedure: `onnode <n> --unit <name> '<script>'`
([`dev/onnode`](../../dev/onnode/), a kube-system helper pod that enters
PID 1's namespaces and runs the work under `systemd-run`). Before lowering
allocatable, check that the node's current requests still fit under it:
the kubelet re-admits running pods when it restarts. Verify with
`kubectl get --raw /api/v1/nodes/<n>/proxy/configz`.

## K3s node-ip pins

```bash
python3 apply.py --node-ip                                  # check every node
python3 apply.py --node-ip --apply --node zachd-ubuntu-laptop
python3 apply.py --node-ip --rollback --node zachd-ubuntu-laptop
```

Without a pin, kubelet picks a secondary IPv6 InternalIP by itself, and on most
nodes the only candidates are SLAAC privacy addresses that rotate and expire.
Kubelet kept the expired one, logged `failed to validate secondaryNodeIP` every
~10 s and flipped between ULA and GUA addresses about once a minute (#391). The
host guard's IPv6 allowlist went stale behind it (#408).

`--node-ip` writes `/etc/rancher/k3s/config.yaml.d/20-node-ip.yaml` (mode 0600)
with the node's IPv4 InternalIP, plus the stable IPv6 address in host_vars `node_ip_v6`
for the nodes that have one (zachd-ubuntu-3 and -5, EUI-64, pinned by hand in
October). It refuses an address that isn't on an interface, is a secondary, or
is a temporary or deprecated IPv6 address, and refuses if `node-ip` is also set
in `config.yaml`, another drop-in or the unit's flags.

A changed pin needs a k3s or k3s-agent restart, so `--apply` copies `node_ip.py`
to `/run` and runs it under `onnode --unit`: the helper pod's exec stream drops
while kubelet restarts, and a unit survives that. The unit restarts the service,
waits up to 180 s for kubelet's `127.0.0.1:10248/healthz` (and, on a server,
the local `/readyz`), and on failure puts the previous drop-in back and restarts
again. `apply.py` then waits for the Node to be Ready with exactly the pinned
InternalIPs. Before restarting a control-plane node it requires every server
Ready and etcd healthy, and it checks the same again afterwards. Same addresses
means no restart. `KillMode=process` keeps pods running across the restart.

A pin that drops an IPv6 address restarts twice. The cloud controller removes
the old address from the Node a minute or so after the first restart, but a
k3s component has already read the Node by then and logs `NodeIPs changed`
against that stale copy about once a minute, indefinitely. So once the Node's
InternalIPs match the pin, `--apply` restarts once more. `--node-ip --restart
--node NODE` does just that second restart.
Reapply after a node's IPv4 changes (a new DHCP reservation, #168).

## earlyoom

`--apply` installs earlyoom on every node, configured in `/etc/default/earlyoom`
(written before the package, which is installed with `--force-confold`, so it
never starts on the package default of `-m 10`). It sends SIGTERM at the lower
of 3% and 384 MiB available, SIGKILL at half that, and on a node with swap only
once free swap is also under 10%. That sits below kubelet's eviction thresholds
(soft 768Mi, hard 512Mi, see below), so kubelet still evicts first. earlyoom is
the backstop for the case kubelet is too slow for: a fast allocation that drives
the kernel into page-cache thrash with no OOM kill (zachd-ubuntu-4, 2026-09-11:
19 minutes at load 189). It picks by `oom_score`, which includes kubelet's
per-QoS `oom_score_adj`, so BestEffort pods go first and k3s (-999) never does.
`--avoid` also protects containerd, tailscaled, sshd, systemd, dbus and
NetworkManager: the kernel's OOM kill of dbus on zachd-ubuntu-3 (2026-12-24)
stopped NetworkManager and lost the DHCP lease. systemd-oomd is left as Ubuntu
ships it (active on the nodes with swap, scoped to user sessions and swap).

## Tailscale exit nodes

`exit_node` in host_vars makes zachd-ubuntu-4 and -6 Tailscale exit nodes,
each also advertising the home LAN `192.168.4.0/22` as a subnet route. That is
the personal VPN: how to use it from a phone or laptop is in
[docs/personal-vpn.md](../../docs/personal-vpn.md). Both are wired, always-on
workers, so neither ubuntu-2 (lockups), laptop-6 (Wi-Fi, bad RAM) nor a
control-plane node carries tailnet clients' traffic. Two exit nodes mean the
subnet route fails over by itself, and a client can pick the other exit.

`exit_node.py` turns on IPv6 forwarding (IPv4 forwarding is already on for
k3s) and runs `tailscale set --advertise-exit-node --advertise-routes=...`.
Turning on IPv6 forwarding makes the kernel ignore Router Advertisements
unless the interface's `accept_ra` is 2. These nodes take their IPv6 address and
default route from RAs the kernel handles (NetworkManager's `ipv6.method` is
`ignore`). Without that setting the route would expire about 30 minutes later
and take the node's IPv6 with it. So `/etc/sysctl.d/80-selfhosted-exit-node.conf`
sets `accept_ra = 2` on the default-route interface first, then
`net.ipv6.conf.all.forwarding = 1`. The step refuses if a sysctl file read later
would undo either key at boot. The advertisement persists in tailscaled's state.
A node whose `exit_node` is null has both withdrawn on the next `--apply`. On every
other node the step is a no-op.

The tailnet policy (`infra/provider-iac/tailscale/policy.hujson`)
auto-approves the exit and the LAN route for members' own devices, so a reinstalled
or newly added exit node needs no click in the admin console. Tagged hosts such
as the Whatnow droplet can't approve themselves. Only the member grant
reaches the internet or the LAN through them. Shared users and tagged devices
cannot. The exit nodes don't touch gluetun or the qBit pod, whose VPN lives in
its own network namespace. Tailscale's own rules masquerade and accept
the forwarded traffic, alongside k3s's FORWARD chains.

Check a node:

```sh
onnode zachd-ubuntu-4 'tailscale debug prefs | grep -A3 AdvertiseRoutes;
  sysctl net.ipv6.conf.all.forwarding net.ipv6.conf.enp88s0.accept_ra;
  ip -6 route show default'
```

The IPv6 default route's `expires` should keep resetting toward 1800 s. If it
counts down to zero, RAs are not being accepted. Tailscale's admin console may
note that UDP GRO forwarding is off on the NIC. That only limits throughput
above what the home uplink can carry anyway.

## Existing-node security baseline

Run from this directory. This mode uses onnode's pod route and does not run
the enrollment, DNS configuration or labeling steps. Check first, then apply
to one Ready node and verify before proceeding. Use a worker first.

```sh
python3 apply.py --hardening --node zachd-ubuntu-2
python3 apply.py --hardening --node zachd-ubuntu-2 --apply
python3 apply.py --hardening --node zachd-ubuntu-2
kubectl wait --for=condition=Ready node/zachd-ubuntu-2 --timeout=60s
kubectl get --raw /readyz
```

Compare workload readiness and DNS with the pre-change state. The sysctl
file follows k3s-cluster/join-cluster.sh plus laptop-6's core discard rule.
Disable Apport where present because its startup rewrites both core_pattern
and suid_dumpable. Existing dump files are left alone. K3s config permissions
are restricted where the file exists. No network or k3s restart is needed.

The baseline also sets `kernel.apparmor_restrict_unprivileged_userns=1`,
Ubuntu 24.04's default. It was `0` on six nodes from July 2026, set fleet-wide
so rootless buildkit could run Unconfined. buildkit has had a named AppArmor
profile since 2026-10-21, as has steam-headless, and both grant `userns`
themselves. Ordinary pods run under containerd's default profile, which the
restriction does not affect, so the Firefox scrapers (Talaria, money) keep
their sandbox namespaces. The restriction only stops an *unconfined*,
unprivileged process: a privileged or AppArmor-Unconfined container running as
non-root, or a host process with no profile. Give such a workload its own
profile with `userns,` rather than lowering this. `--apply` also removes the
superseded `/etc/sysctl.d/60-buildkit-userns.conf`, and `--rollback` restores it.

An apply failure restores prior settings. Before reboot, the latest change
can also be undone with `python3 apply.py --hardening --node NODE --rollback`.
The root-only snapshot in /run records settings, drop-ins and the config mode,
never the K3s config contents. Interfaces created later inherit restored defaults
on recreation. A check or unchanged apply preserves the snapshot.

Run `./primary-ssh.sh` separately only on a first rollout. It checks root access
through Tailscale SSH, arms a three-minute host rollback timer, validates the
OpenSSH drop-in and reloads sshd, then checks recovery again before disarming.
If recovery fails, let the timer remove the new drop-in and reload the service.

## Wake-on-LAN

`--wake-on-lan` arms magic-packet wake on each node's default-route interface
and makes it survive a reboot. It uses the same check, one-node apply and
rollback flow as the baseline above:

```sh
python3 apply.py --wake-on-lan --node zachd-ubuntu-6
python3 apply.py --wake-on-lan --node zachd-ubuntu-6 --apply
python3 apply.py --wake-on-lan --node zachd-ubuntu-6 --rollback   # before reboot
```

Netplan writes `wake-on-lan=0` into every NetworkManager profile it renders
from its own YAML (`netplan-<if>`) unless `wakeonlan` is set, so
NetworkManager turned WoL off at each boot even where the NIC and firmware
support it. `wake_on_lan.py` writes two files:

- `/etc/NetworkManager/conf.d/91-selfhosted-wake-on-lan.conf` sets the
  connection default `ethernet.wake-on-lan=64` (magic). It covers profiles
  left at "default": NetworkManager's own "Wired connection 1" and
  NetworkManager-written `90-NM-*.yaml` profiles.
- `/etc/netplan/60-selfhosted-wake-on-lan.yaml` is written only for a
  `netplan-<if>` profile. It passes `ethernet.wake-on-lan: "64"` through to
  that profile. It does not use `wakeonlan: true`, because that also emits a
  systemd `.link` file with no naming policy, and udev applies only the first
  `.link` that matches. Before writing the file, the step renders netplan into
  a scratch root twice, without and with it. It refuses unless the first
  render reproduces the live `/run` files and the second differs only by that
  one key.

It then runs `ethtool -s <if> wol g` for the running boot. NetworkManager is
reloaded (`general reload conf`, `connection reload`), never restarted. Pod
veths on `cni0` and the default route are checked afterwards, and the change
is undone if either moved. Interfaces that cannot wake on a magic packet are
skipped: zachd-ubuntu-laptop's USB-C adapter and laptop-6's Wi-Fi.

The OS side only covers a node that was shut down or suspended. To wake a
node after a full power loss, its firmware must keep the NIC powered in S5
("Wake on LAN", "Power On By PCI-E", deep sleep / ErP off). Something on the
LAN must also be awake to send the packet. For outages, "restore on AC power
loss" matters more; see [docs/cold-start.md](../../docs/cold-start.md).
