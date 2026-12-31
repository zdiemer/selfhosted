# Node host configuration

Every setting on a k3s node's host is declared here and checked against the
fleet with one command (#386). This is phase 1 (#395): an inventory and a
**check-only** playbook. It changes nothing on any node, and `site.yml` refuses
to run without `--check`. Applying the roles is phase 2 (#396).

```bash
./check.sh                          # every node; writes drift-report.md
./check.sh --limit zachd-ubuntu-6   # one node
./check.sh --limit laptops -v       # a group, with task output
python3 -m unittest discover -s tests   # inventory and template checks, no cluster
```

A full run takes about eight minutes from the workspace. Each line of
`drift-report.md` is one place where a host differs from the inventory. The
report says whether a file differs only in comments, and which settings
differ when it doesn't.

## Layout

| Path | What |
|---|---|
| `inventory/hosts.yml` | The nodes and their groups: `servers` (etcd voters), `agents`, `laptops` |
| `inventory/group_vars/all.yml` | Fleet defaults, each with where it came from |
| `inventory/host_vars/<node>.yml` | One node's hardware, quirks and every override, with the reason beside it |
| `site.yml` | Reads the Node objects, starts the helper pods, runs the roles |
| `roles/` | `base`, `hardening`, `storage_clients`, `earlyoom`, `networking`, `power`, `k3s_node`, `watchdogs`, `laptop`, `host_files`, `cluster_labels`, `unmanaged` |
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
battery fitted), firmware settings (#330, #331, #333) and the k3s version (#397).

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
