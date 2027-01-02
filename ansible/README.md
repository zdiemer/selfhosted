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

Apply also does what `infra/node-configuration/apply.py` did on the live
node, so a new node needs nothing else:

- the boot target, NTP, and an IQN where there is none (never a replacement)
- Apport off
- `tailscale set --accept-dns=false`, `--auto-update=false` (the version is
  `tailscale_version`, moved with `--upgrade`), and exactly the inventory's
  advertised routes (`exit_node`)
- Wake-on-LAN, through `wake_on_lan.py apply`, which validates, backs up to
  `/run` and restores itself if cni0 loses a port or the default route moves
- the power profile's live values and thermald, through `power_profile.py`
- the memory-tier and CI-runner labels and taint, with `kubectl` where the
  playbook runs

Some tasks still only report: package purges, swap, the running kernel's
command line, live IPv6 forwarding, the InternalIP address checks and the node-ip
pin (`apply.py --node-ip` restarts k3s with a health gate and auto-revert;
Ansible doesn't). After an apply, `-after.md` should list only those, plus any
pending change.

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
| `roles/` | `base`, `hardening`, `storage_clients`, `data_mounts`, `earlyoom`, `networking`, `power`, `k3s_node`, `versions`, `watchdogs`, `laptop`, `host_files`, `cluster_labels`, `unmanaged`, `upgrade` |
| `plugins/connection/nodehost.py` | The transport (below) |
| `plugins/callback/drift.py` | Writes `drift-report.md` |

The inventory is the source of truth for per-node values.
`infra/node-configuration/apply.py`, which keeps only `--node-ip`, `--hardening`
and `--wake-on-lan` (changes that need a health gate or a rollback), reads
`node_ip_v6` from it.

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
- **base (packages):** installs `base_packages`; reports any package apt marks
  manual that nothing declares (`base_image_packages`, `base_laptop_packages`,
  `host_packages`, other roles' own); purges the absent lists on apply, only
  when `apt-get -s purge` shows nothing else would go with them (#566).
- **storage_clients:** iSCSI initiator name, `iscsid.conf`, iscsid OOM shield.
- **data_mounts:** local data disks from host_vars `data_mounts` (#566): the
  fstab line by UUID, the mount, and `RequiresMountsFor=` for the units listed
  in `required_by`. It reports a disk that isn't attached, a path that holds
  the wrong disk, and any local fstab mount that host_vars doesn't declare.
  Network mounts (CIFS, NFS) and swap aren't in its scope.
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
reaches a joined, Ready node. `join.yml` reaches a machine that isn't a Node
yet with the `tailssh` plugin (`plugins/connection/tailssh.py`): each command
is `tailscale ssh root@<host> <command>`. The tailnet's SSH rule is in check
mode, so `join.sh` makes one connection in the foreground first, where the
owner can approve the browser link; the rest of the join rides that check
period. A `tag:ansible` identity that needs no approval is #394.

## Adding a node

`join-cluster.sh` asked 17 questions and left its answers nowhere. Now the
answers are the inventory, and the only part that runs on the machine itself
is the part nothing else can reach (#397):

1. **On the machine**, as root, after an Ubuntu Server install:
   `k3s-cluster/bootstrap.sh <node>`. It installs a Broadcom Wi-Fi driver if
   one is needed, connects Wi-Fi if there is no cable, sets the hostname, and
   installs the inventory's `tailscale_version` with `tailscale up --ssh
   --accept-dns=false`.
2. **In the inventory**: add `<node>` to `inventory/hosts.yml` under `servers`
   or `agents` *and* under `joining`, and write `inventory/host_vars/<node>.yml`
   (`hardware`, `kernel_version`, `kubelet_args`, and anything that differs
   from group_vars: `swap`, `power_profile`, `exit_node`, `ci_runner`). The
   tests fail without the required keys. `check.sh` skips a `joining` host
   until it is a Node, so this can merge first.
3. **From the workspace**: `./join.sh <node>`. It runs `join.yml`, which:
   - runs the roles that need no Node (base, hardening, storage clients,
     earlyoom, power, watchdogs, laptop, host files) over tailnet SSH
   - writes k3s's config before its first start: `config.yaml` (servers add
     `secrets-encryption: true`), the node-ip pin, the image-GC and Tailscale
     drop-ins, `/etc/hosts`' `k3s-api` block, and for a server `10-join.yaml`
     and `40-tls-san.yaml`
   - installs `k3s_version` with `host_vars` `kubelet_args` as flags, joining
     `https://k3s-api:6443`. The token is read from a Ready server's
     `node-token` at that moment (no_log), and is stored nowhere but the new
     node's k3s env file, which is where the installer keeps it on every node.

   Then `join.sh` cordons the Node, runs `./apply.sh <node>` for the roles that
   need it (networking, k3s_node, labels), applies `registries.yaml` and the
   host guard across the fleet (every node's guard lists every InternalIP),
   reboots it, uncordons it and checks it.
4. Take `<node>` out of `joining`, so a Node that later goes missing fails the
   check again.
