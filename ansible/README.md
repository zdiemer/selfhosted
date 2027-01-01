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
./apply.sh zachd-ubuntu-4 --upgrade # also Tailscale, k3s and kernel to the inventory's versions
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

Missing packages are installed (apt, never upgraded). Config.yaml's container
log rotation is added with `k3s_config_args.py`, which appends only the missing
`kubelet-arg` entries and leaves the rest of the file, join token included,
byte for byte; kubelet reads them at the next k3s restart.

Some tasks still only report: package purges, the boot target, NTP, the IQN,
live network state, memory-tier labels (`apply.py`) and the running kernel's
command line. After an apply, `-after.md` should list only those, plus any pending
change.

Rollout order: workers first, one at a time, then the servers, one at a time.

### Versions

The `versions` role checks these on every run:

- **Kernel:** each node's `kernel_version` (host_vars). The check compares it
  with the running kernel and with the newest one in `/boot`, which is what
  the next boot runs with `GRUB_DEFAULT=0`. Kernels are approved per machine,
  because one that runs fine on one box has panicked another (`kernel.sh`).
- **k3s:** `k3s_version` (group_vars), against the Node's kubelet version and
  the binary on disk. If the two differ, a restart is pending.
- **Tailscale:** `tailscale_version`, against the running daemon and the
  package.

### Upgrading

To upgrade, bump the version in the inventory, then run
`./apply.sh <node> --upgrade` one node at a time. The `upgrade` role runs last
and acts only where a version differs. Every step refuses a downgrade.

| Step | What it does | Disruption |
|---|---|---|
| Tailscale | `apt install tailscale=<tailscale_version>`, then waits for `BackendState: Running` | tailscaled restarts for a few seconds, a blip for exit-node users. k3s only `Wants=` tailscaled, so it keeps running. |
| k3s | `scripts/k3s/k3s-upgrade.sh --prepare`, then `--execute` (docs/k3s-upgrade.md) | That script owns the lock, etcd snapshot, recovery archive, skew rules, cordon and health checks. **Servers first:** it refuses an agent ahead of the servers. |
| Kernel | Installs the approved kernel's packages (the same set the running one has), drains with `_common.sh drain_node`, reboots, waits for Ready with a new boot ID, uncordons | A drain and a reboot. It refuses a node without `GRUB_RECORDFAIL_TIMEOUT` and `panic=`, and a node whose next boot would not be the approved kernel. A failure after the drain leaves the node cordoned. |

The k3s step uses `tailscale ssh`, which is what `--execute` requires, and the
recovery archive goes to `~/.local/state/k3s-upgrade/`. When k3s differs,
`apply.sh` first opens `onnode <node> --via ssh` in the foreground. If
Tailscale's check mode wants the owner, the login link prints there. Approve it
and the upgrade continues.

Order: for a k3s bump, the servers go first, one at a time, then the workers.
For everything else, the workers go first and the servers last.
`scripts/k3s/versions-report.sh` still reports what is *available*.

### Scheduled drift issue

`scripts/systemd/selfhosted-node-drift.timer` runs `drift-issue.sh` daily at
06:00 on zachd-ubuntu, from its own clone of main (`~/.cache/selfhosted-drift`).
It runs `check.sh` on every node, then `drift_issue.py` keeps one open GitHub
issue labelled `node-drift`:

- drift or a failed node, and no open issue: it opens one
- the issue is open: it rewrites the body every run, and comments (new and
  resolved lines) only when the drift changed, so a steady state is silent
- every node clean: it comments and closes the issue

The repo is public. Lines are redacted (`password`, `secret`, `token`, `key` …
assignments), and it refuses to post anything shaped like a k3s join token, a
private key, or a GitHub, 1Password or Tailscale token. `./drift-issue.sh
--dry-run` checks the fleet and prints what it would do on GitHub.

## Layout

| Path | What |
|---|---|
| `inventory/hosts.yml` | The nodes and their groups: `servers` (etcd voters), `agents`, `laptops` |
| `inventory/group_vars/all.yml` | Fleet defaults, each with where it came from |
| `inventory/host_vars/<node>.yml` | One node's hardware, quirks and every override, with the reason beside it |
| `site.yml` | Reads the Node objects, starts the helper pods, runs the roles |
| `roles/` | `base`, `hardening`, `storage_clients`, `earlyoom`, `networking`, `power`, `k3s_node`, `versions`, `watchdogs`, `laptop`, `host_files`, `cluster_labels`, `unmanaged`, `upgrade` |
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
battery fitted), firmware settings (#330, #331, #333), and a whole-fleet
rolling upgrade (`--upgrade` is one node per run, on purpose).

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
