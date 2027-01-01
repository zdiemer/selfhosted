# Node host configuration

Every setting on a k3s node's host is declared here and checked against the
fleet with one command (#386). `./check.sh` changes nothing, on any number of
nodes (#395). `./apply.sh <node>` applies the roles to exactly one node (#396),
and `site.yml` refuses any other combination.

```bash
./check.sh                          # every node; writes drift-report.md
./check.sh --limit zachd-ubuntu-6   # one node
./check.sh --limit laptops -v       # a group, with task output
./apply.sh zachd-ubuntu-4           # check, apply, check again; one node only
python3 -m unittest discover -s tests   # inventory and template checks, no cluster
```

A full check takes about eight minutes from the workspace. Each line of
`drift-report.md` is one place where a host differs from the inventory. The
report says whether a file differs only in comments, and which settings
differ when it doesn't.

### Applying

`apply.sh` writes `drift-<node>-before.md`, `-applied.md` and `-after.md`. A
changed file takes effect through a handler: `sysctl --system`, a journald
restart, `daemon-reload`, or a logind or NetworkManager reload. Some changes
are only reported as pending, because they need a drained node:

- a k3s unit or config change (the next k3s restart picks it up)
- `iscsid.conf` (existing sessions keep their settings until a reboot)
- the GRUB command line (`update-grub` runs, then a reboot is needed)

Some tasks still only report: packages, the boot target, NTP, the IQN, live
network state, memory-tier labels (`apply.py`) and the running kernel's command
line. After an apply, `-after.md` should list only those, plus any pending
change.

Rollout order: workers first, one at a time, then the servers, one at a time.

### Versions

The `versions` role checks, and never installs:

- **Kernel:** each node's `kernel_version` (host_vars). The check compares it
  with the running kernel and with the newest one in `/boot`, which is what
  the next boot runs with `GRUB_DEFAULT=0`. Kernels are approved per machine,
  because one that runs fine on one box has panicked another (`kernel.sh`).
- **k3s:** `k3s_version` (group_vars), against the Node's kubelet version and
  the binary on disk. If the two differ, a restart is pending.
- **Tailscale:** `tailscale_version`, against the running daemon and the
  package.

Upgrades still go through the one-node tools: `scripts/k3s/update.sh` (with
`kernel.sh --no-auto-kernel` keeping kernels out of unattended-upgrades),
`scripts/k3s/k3s_upgrade.py --version`, and apt for Tailscale. Bump the
inventory once an upgrade has landed, and the check flags any node that was
missed. `scripts/k3s/versions-report.sh` still reports what is *available*.

## Layout

| Path | What |
|---|---|
| `inventory/hosts.yml` | The nodes and their groups: `servers` (etcd voters), `agents`, `laptops` |
| `inventory/group_vars/all.yml` | Fleet defaults, each with where it came from |
| `inventory/host_vars/<node>.yml` | One node's hardware, quirks and every override, with the reason beside it |
| `site.yml` | Reads the Node objects, starts the helper pods, runs the roles |
| `roles/` | `base`, `hardening`, `storage_clients`, `earlyoom`, `networking`, `power`, `k3s_node`, `versions`, `watchdogs`, `laptop`, `host_files`, `cluster_labels`, `unmanaged` |
| `plugins/connection/nodehost.py` | The transport (below) |
| `plugins/callback/drift.py` | Writes `drift-report.md` |

The inventory is the source of truth for per-node values.
`infra/node-configuration/apply.py` reads `ci_runner`, `power_profile`,
`exit_node`, `node_ip_v6` and the memory-tier threshold from it, so the two
can't disagree while `apply.py` still applies them.

## What it checks

Everything `infra/node-configuration/apply.py` and
`k3s-cluster/join-cluster.sh` Steps 6–10 set, plus `scripts/k3s/apt-harden.sh`,
`kernel.sh --protect` and the pod-DNS bounding in `scripts/k3s/`:

- **base:** packages, `99-k3s-node.conf` sysctls, limits, journald, unattended-upgrades
  kernel blacklist, APT reliability, NetworkManager/tailscaled restart drop-ins,
  sleep masks, logind, boot target, NTP, desktop services, fstrim, GRUB command
  line (also against the running kernel), swap.
- **hardening:** `99-z-k3s-security.conf` and the live kernel values, no core
  dumps, Apport off, `config.yaml` 0600.
- **storage_clients:** iSCSI initiator name, `iscsid.conf`, iscsid OOM shield.
- **earlyoom:** thresholds and service.
- **networking:** NetworkManager unmanaged interfaces, resolv.conf, Tailscale
  DNS, the default-route source address, exit-node sysctls and advertised
  routes, and Wake-on-LAN (by running `wake_on_lan.py check` unchanged).
- **power:** the profile script and unit (byte-for-byte what `power_profile.py`
  writes, held to it by `tests/`), live RAPL/governor/EPP/boost/thermald, and
  `/etc/default/cpufrequtils`.
- **k3s_node:** the Tailscale drop-in, image GC, the unit's `--kubelet-arg`
  flags against host_vars `kubelet_args`, container-log flags, node-ip (by
  running `node_ip.py check`), pod-DNS bounding where enabled.
- **watchdogs, laptop:** Tailscale and Wi-Fi watchdogs, Bluetooth, TLP.
- **host_files:** per-node files declared in host_vars, and `retire_files`,
  hand-made files the inventory now covers another way.
- **cluster_labels:** memory tier and CI runner label/taint on the Node object.
- **unmanaged:** config files in the usual hand-edit places that no package, no
  role and no other selfhosted tool owns. Declare such a file in host_vars or
  retire it.

Not here yet: `registries.yaml` (owned by `infra/registry/apply-node-config.py`),
the host guard (`infra/host-containment`), battery charge caps (no node has a
battery fitted), firmware settings (#330, #331, #333), and *performing* kernel,
k3s or Tailscale upgrades (checked above; a rolling `serial: 1` upgrade is #397).

## Transport

Ansible reaches a node through dev/onnode's helper pod,
`kube-system/onnode-<node>`: privileged and hostPID, started by the first play
with `onnode <node> --via pod true`. The `nodehost` connection plugin is the
`kubernetes.core.kubectl` connection with every command, file transfers
included, wrapped in `nsenter -t 1 -m -u -i -n -p`. Modules, temp files and the
Python interpreter are the host's, and the pod is only a doorway. It retries an
exec the API server's proxy dropped before it started (a 502), which happens
under ten parallel streams.

This needs no SSH and no human, the same trust `onnode` already has. It only
reaches a joined, Ready node. Bootstrapping a new node (#397) needs SSH: the
owner chose a `tag:ansible` Tailscale identity in #394. Tagged sources can only
SSH into tagged devices, so that means tagging the nodes, which changes their
grants, exit-node auto-approval and key expiry. #394 has the details.

## Adding a node

Add it to `inventory/hosts.yml` and write `inventory/host_vars/<node>.yml` with
its `hardware` and `kubelet_args` (the tests fail without them). Then run
`./check.sh --limit <node>`. Until phase 3 the node still joins through
`join-cluster.sh`; this shows what that left different from the inventory.
