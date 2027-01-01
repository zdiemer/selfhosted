# scripts/k3s — cluster node operations

Node-level operations for the k3s cluster: health checks, disk cleanup, rolling
restarts, OS updates, k3s version upgrades.

These lived in the sibling talaria project's `scripts/k3s/`, with **zero talaria
references across all 1,561 lines** — they were always cluster ops, not app ops.
`restart.sh` even hardcodes node names, which rather makes the point about where
they belong. Moved here unchanged.

Unlike everything else in this repo, these aren't per-project: they operate on the
nodes themselves, which is why they sit at the repo root rather than under a
chart directory.

| Script | What it does |
|---|---|
| [`drain-preflight.sh`](drain-preflight.sh) | Say what draining a node will cost, without draining it: what gaps, what cannot move at all, what a PDB will block, and which volumes face a slow iSCSI detach/attach handoff. `--node <name>`, `--all`. Exits 0 / 2 (something gaps) / 3 (something is stuck or blocked). Every drain path below calls it automatically — `DRAIN_PREFLIGHT=off` skips it, `=strict` refuses to drain on a 3 |
| [`debug.sh`](debug.sh) | Diagnose node health — tailscale, k3s service, drive/memory health, CPU temp, pending reboots, failed units, resource usage, pods. `--node <name>`, `--all`, `--json` |
| [`cleanup.sh`](cleanup.sh) | Reclaim disk on nodes. `--report` for a usage report (also flags orphaned local PVs), `--deep` to purge images, containerd snapshots and Docker state — sparing whatever running containers are standing on, see below. Every run ends by naming any pod whose image went missing |
| [`restart.sh`](restart.sh) | Restart nodes. `--all` rolls agents first, draining/uncordoning each; `--service-only` restarts k3s rather than rebooting; `--force` skips the drain |
| [`update.sh`](update.sh) | Rolling OS package updates, agents first. `--reboot` to auto-reboot when required. Warns when a reboot would change kernel, and refuses to do it unattended on a node that can't recover from a bad boot |
| [`kernel.sh`](kernel.sh) | Kernel state per node and boot-failure recovery. `--report` for running vs installed kernels and which nodes are one reboot from changing; `--no-auto-kernel` to stop unattended-upgrades installing kernels; `--protect` for panic auto-reboot and a bounded recordfail wait; `--hold`/`--unhold` |
| [`k3s-upgrade.sh`](k3s-upgrade.sh) | One-node, explicitly pinned upgrade. Default is read-only; `--prepare` stages verified binaries and off-node backups; `--execute` requires SSH and fresh recovery material. See [upgrade runbook](../../docs/k3s-upgrade.md) |
| [`versions-report.sh`](versions-report.sh) | Weekly staleness report: pending apt/security updates, kernel drift, k3s vs stable channel, tailscale spread, reboot-guard coverage. Publishes to the `versions-report` ConfigMap (the status.diemer.codes "Pending Upgrades" panel) and the pinned GitHub issue; run by `scripts/systemd/selfhosted-versions-report.timer`. `--dry-run` prints the markdown. Report-only — acting on it is `update.sh`/`k3s-upgrade.sh`/`kernel.sh`. A tailscale package upgrade restarts tailscaled and can drop the very ssh session driving `update.sh`; apt is idempotent, re-run |
| [`etcd-leader.sh`](etcd-leader.sh) | Which server leads etcd, and moving it. `status` lists every member with its leader flag, raft lag and DB size; `move <node>` makes that node the leader; `away <node>` hands the leadership to the first healthy server in `ETCD_LEADER_PREFER` (default `zachd-ubuntu zachd-ubuntu-3`) if `<node>` leads. Run `away` before restarting or rebooting a server: left to itself, etcd can pass the leadership to zachd-ubuntu-5, whose slow shared disk stalls every write (#544). k3s ships no etcdctl, so it fetches the matching release, verifies it against SHA256SUMS, and runs it on the server through `onnode` with the server's own client certificate, removing the binary afterwards |
| [`_common.sh`](_common.sh) | Shared helpers. Sourced, not executed |

## How they reach the nodes

`SSH_CMD="tailscale ssh"` — every node is reached over Tailscale as root, no
password. So they work from anywhere on the tailnet, and they need `tailscale`
and `kubectl` on your machine, not on the nodes.

That includes the claude-workspace pod (`dev/agent-workspace`): it carries
kubectl (in-cluster cluster-admin SA) and a userspace tailscaled, so these
scripts run from `/term` unmodified. One behavioral note: `_common.sh`'s
local-node shortcut (`is_local_node`) never matches the pod's hostname, so
from the pod *every* node — including the one hosting the pod — goes over
tailscale ssh. Expected and fine.

Tailnet SSH runs in check mode. Once the check period lapses, the first session
stops at a `login.tailscale.com/a/…` link that the owner approves in a browser,
and until then the script looks hung. Run these scripts in the background and
watch their output for the link. For one-off commands on a node, use
[`onnode`](../../dev/onnode/) instead: it goes through a kube-system pod and
needs no approval.

Anything touching `--all` is slow by nature: it's ten sequential SSH sessions, and
the drain/uncordon variants wait for pods to move. `debug.sh --all` takes a couple
of minutes; that's normal.

## Examples

```bash
./debug.sh --node zachd-ubuntu     # one node, full health readout
./debug.sh --all                   # every node (slow — 10 SSH sessions)
./cleanup.sh --all --report        # what's eating the disks?
./cleanup.sh --node zachd-ubuntu-3 --deep
./restart.sh --all --service-only  # bounce k3s everywhere, no reboots
./k3s-upgrade.sh --version v1.35.9+k3s1 --node zachd-ubuntu # read-only checks
```

## Why `--deep` spares images

`--deep` used to run `k3s crictl rmi --all` and then offer containerd every
snapshot on the node. Both of those reach past unused images into the ones
holding up **running containers**, and the failure that produces is silent.

On 2026-08-20 a `--deep` run on `zachd-ubuntu-2` hollowed out all 19 pods on
the node. Nothing crashed and nothing restarted: each process kept running on
the inodes it already had open, every readiness probe stayed green, and
`kubectl get pods` showed `Running` for another day. What broke was everything
*new* — any exec, any subprocess, any binary looked up by path got ENOENT.
`claude-workspace` sat 7/7 Ready while its Signal/WhatsApp gateway could not
spawn the MCP server it relays approvals through (`MCP tool mcp__gw__approve
… not found. Available MCP tools: none`) and Happy could not spawn `tmux` or
`git`. The errors named the app, never the node.

So the deep steps now ask the node what it is standing on first:

- images referenced by any container (`crictl ps -a`), plus the pause image
  that backs pod sandboxes and never shows up there, are kept;
- snapshots are walked parent-first from every `Active` one — that chain is a
  running container's rootfs and the image layers under it — and only what is
  outside every chain is offered for removal. On a typical node that is ~6 of
  ~200 snapshots, which is also the measure of how much the old loop was
  relying on containerd to say no.

Every run, deep or not, ends by checking that each running container's image
still exists, and prints the `kubectl delete pod` lines for any that lost it.
kubelet does not notice this state and will not restart the pod for you — a
delete (which re-pulls) is the only fix.

## Kernels are not upgraded automatically

`unattended-upgrades` installed a 7.0 kernel that one laptop could not boot; it
panicked on the next restart — days later, for an unrelated reason — and needed
a physical power cycle. The fleet mixes server hardware with old laptops, and
the same 7.0.0-28 that runs fine on `zachd-ubuntu` and `zachd-ubuntu-2` is what
killed the laptop, so no kernel can be called good fleet-wide.

Kernel packages are therefore blacklisted from unattended-upgrades on every
node, and in [`k3s-cluster/join-cluster.sh`](https://github.com/zdiemer/k3s-cluster)
for nodes joining later. Kernels change only through `update.sh`, which drains
one node at a time and waits for it to come back. Everything else still updates
unattended.

`kernel.sh --report` shows which nodes are one reboot away from a different
kernel — the moment the risk actually lands, which is otherwise invisible.

Drain-based operations move pods around. Per the root README's convention, don't
roll nodes hosting the Minecraft server while players are on — use
[`minecraft/upgrade.sh`](../../minecraft/upgrade.sh) to flush the world first, or
pick an offline window.

## Secrets encryption at rest

Enabled 2026-08-13 on all three servers. Every Secret in etcd is AES-CBC
encrypted, including the ~405 that predated it.

**The procedure is not the one in the k3s docs' single-server example, and
getting it wrong takes a control-plane node down.** Each server that starts with
`secrets-encryption: true` and no existing config GENERATES ITS OWN KEY. In HA
that is fatal on contact: the first server encrypts `k3s-serving`, the second
cannot decrypt what its peer wrote, and its apiserver fails to list Secrets and
never finishes starting —

    failed to decrypt data: invalid padding on input
    cacher (secrets): unexpected ListAndWatch error ... reinitializing...

To enable it, or to bring a rebuilt server back in:

```sh
# 1. On a server that already has it, copy BOTH cred files to the new one.
#    Both. See below.
ssh root@<new-server> 'systemctl stop k3s'
sudo cat /var/lib/rancher/k3s/server/cred/encryption-config.json \
  | ssh root@<new-server> 'install -m600 /dev/stdin \
      /var/lib/rancher/k3s/server/cred/encryption-config.json'

# 2. Only then set the flag and start.
ssh root@<new-server> '
  grep -q secrets-encryption /etc/rancher/k3s/config.yaml 2>/dev/null \
    || echo "secrets-encryption: true" >> /etc/rancher/k3s/config.yaml
  systemctl start k3s'

# 3. Every server must agree before any rotation will run.
sudo k3s secrets-encrypt status      # expect: All hashes match
sudo k3s secrets-encrypt reencrypt --force
# then restart the OTHER servers so they pick up the finished stage.
```

**`encryption-state.json` is the one that bites.** It is a separate file next to
the config, it is not JSON despite the name, and it records the hash k3s
publishes as the `k3s.io/encryption-config-hash` node annotation. Replace the
config alone and the node keeps advertising the OLD hash forever — `status` says
`hash does not match`, every rotation is refused, and nothing in the logs
explains why. Restarting does not refresh it; deleting the annotation does not
either, because k3s rewrites it from that file.

The fix is to remove `encryption-state.json` (keeping the config) and restart:
k3s regenerates the state from the key it already has rather than minting a new
one. Verified — the config hash was unchanged across the restart.

Reading the truth without sudo, which is often faster than logging in:

```sh
kubectl get node <server> -o jsonpath='{.metadata.annotations.k3s\.io/encryption-config-hash}'
```

The stage prefix is part of the value (`start-<hash>`,
`reencrypt_finished-<hash>`), so servers mid-rotation differ legitimately. Compare
the hash AFTER the prefix; if those match, only the stage is lagging and a
restart settles it.

### Node IPv6 address selection

Every node's K3s `node-ip` is now pinned by `infra/node-configuration/apply.py
--node-ip` (#391), in `/etc/rancher/k3s/config.yaml.d/20-node-ip.yaml`. Before
that, zachd-ubuntu-3 (2026-10-18) and -5 (2026-10-19) were pinned by hand from
files that lived here, to IPv4 plus their EUI-64 ULA, after automatic selection
chose a rotating privacy address and kubelet logged `failed to validate
secondaryNodeIP` every ten seconds. Those two pins are unchanged and now live in
`node_ip_v6` in their `ansible/inventory/host_vars` files; every other node is pinned IPv4-only. See "K3s node-ip
pins" in `infra/node-configuration/README.md`.

### Node5 GPU passthrough

Node5 is a Minisforum MS-A2. Its only expansion slot is a PCIe 4.0 x16 (x8
electrical) that takes a **single-slot, low-profile card drawing at most 70 W
from the slot**. It holds an RTX 3050 6 GB reserved for KubeVirt VMs
(`dev/win11` with `gpu.enabled`). The host keeps its display on the Radeon iGPU.

Two files, because Ubuntu builds `vfio-pci` as a module (`CONFIG_VFIO_PCI=m`
on 7.0.0-30), not into the kernel:

- `node-configs/zachd-ubuntu-5/vfio-pci.conf` → `/etc/modprobe.d/vfio-pci.conf`
- `node-configs/zachd-ubuntu-5/vfio-pci.modules-load.conf` →
  `/etc/modules-load.d/vfio-pci.conf`

No kernel cmdline change is needed. AMD IOMMU is on by default
(`CONFIG_AMD_IOMMU=y`, 27 groups before the card went in). Neither nouveau nor
vfio is in node5's initramfs (checked 2026-12-24), so both load from the root
filesystem, where the softdep and blacklist apply. Run `update-initramfs -u`
anyway so the initramfs carries the same modprobe config.

Install day:

1. Install both files and run `update-initramfs -u`. They do nothing until a
   matching card is present.
2. Drain node5 (`win11` will not live-migrate to an Intel node, so stop it
   first), power off, and fit the card plus a dummy display plug. In the BIOS,
   keep the iGPU as the primary display and enable Above 4G decoding.
3. After boot, verify from a debug pod:
   - `lspci -nnk -d 10de:` shows `Kernel driver in use: vfio-pci` for both
     functions.
   - Both functions are alone in their IOMMU group:
     `ls /sys/bus/pci/devices/<addr>/iommu_group/devices`.
   - `kubectl get node zachd-ubuntu-5 -o jsonpath='{.status.allocatable}'`
     lists `nvidia.com/GA107_GEFORCE_RTX_3050_6GB` and
     `nvidia.com/GA107_HDA_AUDIO`. That requires `dev/kubevirt` to be deployed
     with the matching `permittedHostDevices`.

To undo, remove both files, run `update-initramfs -u` and reboot.

## Bounded pod DNS upstreams

`k3s-resolv-conf.py` generates `/etc/rancher/k3s/resolv.conf` from
`/run/systemd/resolve/resolv.conf`, keeping at most three unique usable
nameservers and preserving search domains/options. Loopback and link-local
resolvers are excluded because ordinary pods cannot use the host's stub.
Empty/invalid input leaves the previous good file intact; updates are atomic.
Host DNS and Tailscale's resolver integration remain managed by systemd-resolved.

Installed on `zachd-ubuntu`, `zachd-ubuntu-laptop`, `zachd-ubuntu-laptop-2`, and
`zachd-ubuntu-laptop-6` after DHCP supplied four upstreams (eight entries on
machines with two interfaces), causing recurring `DNSConfigForming` warnings.

Install the Python script as `/usr/local/sbin/k3s-resolv-conf.py` (executable),
and the matching `.service` and `.timer` files in `/etc/systemd/system/`.
Install `k3s-resolv-conf-dependency.conf` as
`/etc/systemd/system/k3s.service.d/30-resolv-conf.conf` on servers, or
`/etc/systemd/system/k3s-agent.service.d/30-resolv-conf.conf` on agents.
Copy `node-configs/common/30-resolv-conf.yaml` into
`/etc/rancher/k3s/config.yaml.d/30-resolv-conf.yaml`.
Run `systemctl daemon-reload`, start `k3s-resolv-conf.service`, and enable/start
`k3s-resolv-conf.timer`. Restart the affected k3s services one node at a time
and verify readiness and DNS before continuing. The timer follows DHCP/resolver
changes every minute without another k3s restart.

Verify with `systemctl status k3s-resolv-conf.timer`, the generated resolver
file, and DNS queries from both host-network and ordinary cluster pods.
Old warning events remain until Kubernetes expires them; check their latest
occurrence times rather than merely their presence.

Parser/update regression checks:
`python3 -m unittest discover -s scripts/k3s/tests -p test_resolv_conf.py`.

## Laptop-6 crash-reporting memory guard

On 2026-10-18, kubelet replayed a `SystemOOM` warning after restarting. The
kernel log dates the actual kill of Apport PID 1502507 to September 24:
Apport used about 6 GiB while processing a Celery/Python crash on this 8 GiB
host. There were no new kernel OOM records on October 18. A separate orphaned
Apport process had consumed one CPU core for 23 days; SIGTERM stopped it.

On `zachd-ubuntu-laptop-6`, `/etc/default/apport` now has `enabled=0` and
`apport.service` is disabled/stopped. Install
`node-configs/zachd-ubuntu-laptop-6/90-no-host-coredumps.conf` into
`/etc/sysctl.d/` and apply it with `sysctl -p` against that file. It discards
core dumps rather than launching an unbounded host crash reporter or writing
large core files. Kernel crash messages and container logs remain available;
full core-dump debugging requires deliberately restoring a bounded handler.

## APT reliability

Run `scripts/k3s/apt-harden.sh --all` (or explicit node names) after joining nodes.
It preserves allowed origins, kernel exclusions and reboot policy, and configures:

- HTTP/HTTPS connection and idle timeouts of 30 seconds, with three retries.
- A 30-minute `apt-daily.service` deadline. This service only refreshes indexes
  and downloads packages; the deadline must **not** be copied to the installation
  service, where killing dpkg can leave packages partially configured.
- Strict index-refresh errors, periodic outcome logging, and an explicit
  `apt-get check` preflight for `apt-daily-upgrade.service` so a broken cache is
  reported as a failed unit rather than a successful no-op.

The timer running successfully is not proof that updates installed: inspect
`/var/log/unattended-upgrades/unattended-upgrades.log` and the age of
`/var/lib/apt/periodic/unattended-upgrades-stamp` and `update-stamp`. Investigate
stamps older than three days. The long-running `unattended-upgrade-shutdown
--wait-for-signal` process is normal; it is not an installation stuck in progress.

Before stopping anything, inspect its cgroup, children, journal and `lslocks`.
Stop a proven stuck metadata-only `apt-daily.service` through systemd; never
remove lock files or blindly kill apt/dpkg. Preserve evidence for crashes, run
`dpkg --audit` and `apt-get check`, then refresh full indexes and validate with
`unattended-upgrade --dry-run`. Use `systemctl start apt-daily.service` followed
by `systemctl start apt-daily-upgrade.service` to retry overdue scheduled work.

When refreshing one repository with `Dir::Etc::sourcelist`/`sourceparts`, also set
`APT::Get::List-Cleanup=0` or restore full indexes immediately afterward: the
normal list cleanup can otherwise remove other repositories' indexes.

Timeout semantics: [systemd.service](https://www.freedesktop.org/software/systemd/man/257/systemd.service.html)
and [APT configuration](https://manpages.ubuntu.com/manpages/noble/man5/apt.conf.5.html).

### Docker build-cache retention on the original node

On 2026-10-19, the separate Docker daemon on `zachd-ubuntu` had no containers
but held roughly 73 GiB of disposable old build cache. Cleaning cache/images
unused for seven days reduced root usage from 76% to 43% (126 GiB free).
`../systemd/docker-cache-prune.{service,timer}` is installed on that node:
weekly, low I/O priority, keep recent cache and a 10 GB build-cache target.
It does not prune volumes or containers and does not touch K3s containerd.

Node2's main consumer was a 41 GiB anonymous BuildKit cache belonging to an
exited/OOM-killed Talaria builder container. Removed that specific exited
container through `k3s crictl rm`, plus unused CRI images. After restarting the
idle builder with an explicit pod cache volume, root usage fell from 78% to
32% (71 GiB free). Talaria's `scripts/docker/setup-buildx.sh` now configures
an explicit 24 GiB emptyDir cache and BuildKit GC (2.048 GB reserved,
20.48 GB minimum node free space, 8.192 GB reclaimable-cache maximum).
Active build data is not reclaimed by GC. The backend builder is updated live;
other builders receive the same policy when setup runs next.

## Host firewall prerequisite

After a node joins, install the [host containment guard](../../infra/host-containment/README.md)
before placing production workloads on it. Reapply across the fleet when node
addresses or membership change. It persists independently of Kubernetes and
Tailscale firewall tables and is required before k3s starts at subsequent boots.
Use the installer or `systemctl reload selfhosted-host-guard`; restarting or
stopping the guard propagates to its dependent k3s service.
