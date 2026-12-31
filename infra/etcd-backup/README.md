# etcd-backup — the control plane's off-node copy

k3s snapshots etcd every 12 hours (00:00 and 12:00 Pacific) on each of the three
servers, into that server's own `/var/lib/rancher/k3s/server/db/snapshots`. Until
this chart (#356), that was the only copy: lose a server's disk and its
snapshots went with it; lose all three and there was nothing to restore.

| Piece | Where | Why there |
|---|---|---|
| Snapshots | NFS volume `etcd-backup/etcd-snapshots` on TrueNAS, one directory per server | a different disk and machine from every server |
| Server token + `encryption-config.json` | 1Password document `infra-etcd-restore-keys` (homelab vault) | **not** next to the snapshots: without the key, a copied snapshot exposes no Secret |

A snapshot alone does not restore this cluster. Secrets encryption is on, so the
restore needs the matching server token and encryption key. All three servers
share them (key dated 2026-08-13).

```sh
./upgrade.sh                 # install/update, run every server's copy once, check the vault copy
./vault-keys.py check        # servers agree, 1Password copy matches (sha256 prefixes only)
./vault-keys.py backup       # store/update the 1Password copy, read it back
./restore-test.py            # restore the newest NAS copy into a throwaway k3s and check it
```

`vault-keys.py` and `restore-test.py` need a 1Password session:
`eval "$(~/Code/selfhosted/scripts/op-session.sh ensure)"`.

## The copy

One CronJob per server (`etcd-backup-<node>`), pinned to it, at :30 past each
snapshot. It mounts only the snapshot directory, read-only. It runs as root
because the snapshots are `root:root 0600`, with every capability dropped, a
read-only root filesystem, no service account token, and a deny-all
NetworkPolicy. It needs no network: the NFS mount is the kubelet's. That is
also why the namespace has a Pod Security exception (hostPath) and must hold
nothing else.

Each new snapshot is copied once. The copy is re-read from the NAS and checked
against the source's sha256, then published by rename with a `.sha256` beside
it, so a partial copy never has a real snapshot's name. Retention on the NAS,
per server: the newest 14 scheduled snapshots (a week) and the newest 4
others (`pre-upgrade-*`/`upgrade-*` from `scripts/k3s/k3s_upgrade.py`, and
on-demand ones). The server's own retention is k3s's and is not touched.
`STATUS.json` in each server's directory records the last run.

A run **fails** if the server's newest scheduled snapshot is older than 13 h.
Then k3s has stopped snapshotting, and copying old files would look like
success.

The volume's PV is set to `Retain` by `upgrade.sh` (the class's policy is
Delete), and the PVC carries `helm.sh/resource-policy: keep`. Uninstalling the
chart leaves the backups. ZFS snapshots of the dataset (democratic-csi) add
point-in-time copies on top.

Each copy flushes and drops its page cache every 8 MiB. Dirty NFS pages count
against the pod's memory limit and can't be reclaimed until written back. The
first version flushed only at the end and was OOM-killed at 128 Mi on a
115 MB snapshot.

## Alert

`sh-etcd-backup-overdue` (infra/grafana-dashboards) fires when any server's
CronJob has not succeeded in 26 h, two missed runs. It covers both failure
modes: the copy failing, and k3s no longer snapshotting. Like most rules it
shows on the dashboards but does not page. Add it to `PAGE` in
`notification_policy.py` if it should.

## Restore test

`restore-test.py` proves the off-node copy restores, using the keys from
1Password rather than the servers' own copies. It runs a Job in this namespace,
so the deny-all policy isolates the restored control plane from everything:

1. Picks the newest scheduled snapshot for `--node` (default `zachd-ubuntu`)
   and checks it against its `.sha256`.
2. `k3s server --cluster-reset --cluster-reset-restore-path` into an emptyDir,
   with the vault's token and encryption config, matching the live k3s version.
3. Starts a server-only k3s on loopback: no agent, so nothing is scheduled.
   The restored cluster's controllers act only on that copy.
4. A sidecar reads every Secret back through the restored API, which fails if
   the key is wrong. It compares each Secret unchanged since the snapshot
   (same resourceVersion) with the live cluster.

It prints counts only, never a value or a digest of one, because pod logs
reach Grafana Cloud. The live-side digests travel in a temporary Secret
together with the keys, and that Secret and the Job are deleted at the end.

Last run, 2026-12-31, k3s v1.35.9+k3s1, the 12:00 snapshot of zachd-ubuntu
(115 MiB): 47 namespaces, 129 Deployments, 915 Secrets decrypted; the 913
unchanged since the snapshot match the live cluster exactly, 0 differ. About
four minutes end to end. Re-run it after a k3s minor upgrade or an
encryption-key rotation.

What the restored server does while it runs, and why it is harmless: it dials
the real servers' supervisor port (192.168.4.x:6443) and the live cluster's
webhook and aggregated-API pods; the deny-all NetworkPolicy refuses every
connection. With no agent, nothing it schedules can run.

## Restoring for real

The real procedure (fencing the other servers, `--cluster-reset`, rejoining)
is in [docs/etcd-single-survivor.md](../../docs/etcd-single-survivor.md) and
[docs/disaster-recovery.md](../../docs/disaster-recovery.md). This chart
supplies the inputs those runbooks need when a server's own disk is gone:

```sh
# On the surviving/rebuilt server, as root. The NAS volume is the dataset
# behind the PV (kubectl get pv -o wide); mount it read-only, or copy the file
# over from any machine that can reach it.
op document get infra-etcd-restore-keys --vault homelab > /dev/shm/keys.json   # from a workstation
# put "token" in /var/lib/rancher/k3s/server/token and "encryption-config.json"
# in /var/lib/rancher/k3s/server/cred/ (0600 root), then:
k3s server --cluster-reset --cluster-reset-restore-path=<snapshot>
```
