# Only one control-plane node came back

The control plane is three k3s servers with embedded etcd: **zachd-ubuntu**
(192.168.4.26), **zachd-ubuntu-3** (.25) and **zachd-ubuntu-5** (.21). etcd needs
2 of 3 members to accept any write. With one server up, the API does not answer
and nothing schedules. Agents and their pods keep running on whatever state
they had, but they cannot be changed.

This runbook has not been rehearsed (#355). Read all of it before running anything.

## 0. Decide: wait or reset

**Getting a second server back is always the better option.** It needs no
data surgery and loses nothing. Try, in order:

1. The Pi relay: `ssh zachd@raspberrypi`, then `wake-cluster` for status and
   `wake-cluster wake` (see [infra/wake-relay](../infra/wake-relay/README.md)).
   zachd-ubuntu-3 can also be powered on over AMT: `wake-cluster power u-3 on`.
2. Someone at home presses the power button. On zachd-ubuntu and -3 the BIOS
   is still set to *After Power Loss = Power Off* (#330).
3. Fix whatever stops it booting (disk, IP change, boot entry), if anyone can
   get to it.

**Reset only when the other two servers will not be back for a long time**
(dead disk, nobody home for days) **and** a running cluster is worth the cost
below. Otherwise wait.

What a reset costs:
- **No data loss** if the survivor's own etcd data is intact. It holds a full,
  current replica, as of the moment power failed.
- **Every other server must be wiped and rejoined.** Until that is done, those
  servers are a split-brain hazard (step 1).

## 1. Fence the other two servers first (split-brain)

After a reset, the survivor is a one-member cluster. The other two servers
still hold the **old three-member membership**. If both come back with their
data intact, they make 2 of the old 3: they form quorum and serve the
pre-reset state as a second cluster. Agents know every server address (see
step 5), so they can end up talking to either cluster.

Before resetting:

```sh
# on the Pi: stop the relay from waking them
wake-cluster hold zachd-ubuntu-5 168     # whichever two are not the survivor
wake-cluster hold zachd-ubuntu 168
```

If either of them comes up anyway (someone at home, an AC-restore setting), the
**first thing** to do on it is:

```sh
systemctl disable --now k3s     # before anything else
```

One old server alone is harmless: 1 of 3 is no quorum. Two at once is the
danger. Wipe each one (step 4) before the next one boots.

## 2. Confirm what you have on the survivor

Everything below runs as root on the survivor. Get there with
`tailscale ssh root@<node>`. `onnode` needs the API, so it cannot be used here.
The workspace pod is probably down as well.

```sh
systemctl status k3s --no-pager | head -5
journalctl -u k3s --since -15min --no-pager | grep -i -E 'etcd|quorum|leader' | tail -20
# etcd's own view. k3s ships no etcdctl, and :2379 speaks only gRPC (plain HTTP
# gets 415). Use the plain-HTTP health/metrics listener on localhost:2381:
curl -s http://127.0.0.1:2381/health
curl -s http://127.0.0.1:2381/metrics | grep -E '^etcd_server_(has|is)_leader|^etcd_network_active_peers'
du -sh /var/lib/rancher/k3s/server/db/etcd
ls -lt /var/lib/rancher/k3s/server/db/snapshots | head    # every 12 h; copied to the NAS at :30
```

Verified on a healthy server on 2026-12-29: `/health` gives `{"health":"true"}`,
`etcd_server_has_leader 1`, and one `etcd_network_active_peers{…Remote=…}` line
per connected peer (two of them). A member left on its own reports
`has_leader 0`, `/health` false, and no active peers. That is the case this
runbook is for.

**Copy the recovery material off the node before you change anything:**
`db/snapshots/*`, `server/token` and `server/cred/encryption-config.json`
(secrets encryption is on, and a snapshot cannot be restored without the
matching token and key). The scheduled copies are already on the NAS and the
keys are in 1Password (`infra-etcd-restore-keys`, see
[infra/etcd-backup](../infra/etcd-backup/README.md)). Still take this copy:
the survivor's newest data may be newer than the last 12-hourly snapshot.
Put it on the Pi or TrueNAS:

```sh
tar -C /var/lib/rancher/k3s/server -czf /root/etcd-recovery-$(hostname)-$(date +%F).tgz db/snapshots token cred/encryption-config.json
```

## 3. Reset the survivor to a one-member cluster

```sh
systemctl stop k3s
k3s server --cluster-reset          # reads the same /etc/rancher/k3s/config.yaml(.d)
# expect: "Managed etcd cluster membership has been reset, restart without --cluster-reset flag now."
systemctl start k3s
k3s kubectl get nodes               # API answers again
```

If the survivor's own data is damaged (k3s will not start, or etcd reports
corruption), restore a snapshot instead. You lose everything after that
snapshot, up to 12 hours:

```sh
systemctl stop k3s
k3s server --cluster-reset --cluster-reset-restore-path=/var/lib/rancher/k3s/server/db/snapshots/<name>
systemctl start k3s
```

Only use a snapshot taken by a server whose token and `encryption-config.json`
you have; all three currently share the same key, and `infra/etcd-backup/vault-keys.py
check` says whether the 1Password copy still matches. If the survivor's own
snapshots are gone too, use the NAS copy (`etcd-backup/etcd-snapshots/<server>/`,
each with a `.sha256`); `restore-test.py` in that chart has restored one.

## 4. Rejoin each other server, one at a time

On each returning server, **with k3s stopped and disabled** (step 1):

```sh
mv /var/lib/rancher/k3s/server/db /var/lib/rancher/k3s/server/db.pre-reset-$(date +%F)   # keeps its snapshots
```

Then make it join **the survivor**. The join addresses are a chain today, so
check and edit the one on the node you're rejoining:

- **-3 and -5: the `--server` flag in `/etc/systemd/system/k3s.service`.** -3
  joins via `https://192.168.4.26:6443` (zachd-ubuntu) and -5 via
  `https://192.168.4.25:6443` (-3). The CLI flag overrides any `server:` in
  config.yaml, so edit the unit.
- **zachd-ubuntu: `server:` in `/etc/rancher/k3s/config.yaml`.** It joins via
  `https://192.168.4.25:6443` (-3). Its unit has no `--server` flag. Until
  2027-01-01 it had `cluster-init: true` there instead, which on an empty
  `db/` initialises a brand-new cluster (#423). No flag at all is just as
  wrong: k3s then starts a new SQLite datastore. With etcd data on disk, k3s
  ignores both and uses the data, and it doesn't need the join URL to answer
  (`pkg/cluster/bootstrap.go`, "this will break cold cluster restart").

Point it at the survivor's LAN IP (the API certificate covers the LAN IPs, not
-3's or -5's tailnet IPs):

```sh
# -3 / -5
grep -n -A1 "'--server'" /etc/systemd/system/k3s.service
sed -i "s#'https://192.168.4.[0-9]*:6443'#'https://<SURVIVOR_IP>:6443'#" /etc/systemd/system/k3s.service
systemctl daemon-reload
# zachd-ubuntu
sed -i 's#^server: https://192.168.4.[0-9]*:6443#server: https://<SURVIVOR_IP>:6443#' /etc/rancher/k3s/config.yaml
# then, on either
systemctl enable --now k3s
journalctl -u k3s -f       # wait for "etcd member added" / node Ready
```

The token (`K3S_TOKEN` in `/etc/systemd/system/k3s.service.env`) and
`encryption-config.json` must match the survivor's. They do today.

After both have rejoined, on the survivor: `/health` is true, `has_leader 1`, and
there are two `etcd_network_active_peers` lines (step 2).
`k3s kubectl get nodes -l node-role.kubernetes.io/etcd=true` lists all three as
Ready. Then `wake-cluster unhold` both.

## 5. Agents and the rest

- Agents start against `K3S_URL=https://100.121.136.39:6443`, zachd-ubuntu's
  **tailnet** address. They also cache all three servers' LAN addresses in
  `/var/lib/rancher/k3s/agent/etc/k3s-agent-load-balancer.json`, so they find
  whichever server is up. A **reinstalled** agent only knows `K3S_URL` and
  cannot join while zachd-ubuntu is down.
- A server that came back on a **different IP** breaks both the join chain and
  the agents' cached list. DHCP reservations prevent it; otherwise see
  [cold-start.md](cold-start.md) §3.
- Then continue with [cold-start.md](cold-start.md) from §4 (platform
  singletons, Traefik, CrowdSec).

## Afterwards

- Restore the original join layout, or record the new one here.
- Take a fresh `k3s etcd-snapshot save` on every server and run
  `infra/etcd-backup/upgrade.sh`, which copies it off-node and checks the vault keys.
- Write down what happened and what this runbook got wrong.
