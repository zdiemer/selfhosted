# Talaria PostgreSQL automatic failover (CloudNativePG)

Status: design agreed 2026-12-24. Not started. Nothing is installed.

## Why

On 2026-12-24 zachd-ubuntu-3 went NotReady from 02:14 to 02:32 UTC. A global
OOM had killed `dbus-daemon`, which took NetworkManager down with it, and the
DHCP lease ran out two hours later. `talaria-postgres-0` can run only on that
node, so for those 18 minutes Talaria had no writable database. Every worker
crash-looped on `connection refused`.

A streaming hot standby was already running on zachd-ubuntu-5, about 0.2 s
behind. Nothing could promote it. No one noticed the standby existed until
after the outage, so a manual failover was never an option.

The goal is to fail over to the standby without a human, while making sure two
primaries can never take writes at once.

## Measured state (2026-12-24)

| | Primary | Standby |
|---|---|---|
| Object | `talaria/talaria-postgres` StatefulSet | `talaria/talaria-postgres-replica` StatefulSet |
| Node | ubuntu-3 (HP EliteDesk 800 G4, 6 cores, 31 GiB) | ubuntu-5 (Minisforum MS-A2, 32 cores, 60 GiB) |
| Storage | Static local PV `talaria-postgres-ssd-node3` on its own 1 TB SSD (`/var/lib/talaria-postgres-ssd`, see [`infra/postgres-storage`](../infra/postgres-storage/README.md)). 381 GB used, 556 GB free | local-path on the shared root NVMe. 721 GB used, **181 GB free** |
| Resources | requests 1 CPU / 20 Gi, limits 3 / 28 Gi | requests 1 / 16 Gi, limits 8 / 32 Gi |
| Replication | `talaria_replica` physical slot, async, `synchronous_commit=off` | `pg_basebackup` bootstrap, rebuilds itself when the slot is lost |

Database facts:
- PostgreSQL 15.19, `postgres:15-alpine`. The only tablespace is the default.
- Extensions: `pg_stat_statements`, `pg_trgm`.
- Roles: superuser `zachd`, `talaria_migrate`, `talaria_backend`,
  `talaria_scraper`, `talaria_logstash`, `talaria_dev_reader`.
- `auction_watcher` is **376 GB**. It was 123 GiB at the 2026-10-23 restore
  drill, so it grows by roughly 3–4 GiB a day.
- Largest tables: `auction_items` 150 GB and `auction_snapshots_legacy` 135 GB.
  The legacy table is not dead. It is the first partition of `auction_snapshots`
  (`MINVALUE` to 2026-12-16, about 397M rows from 2026-11-10 onward), and price
  history reads its last 30 days. Talaria's partition manager drops it under
  the 30-day retention on 2027-01-15. (The 0 live rows came from
  `pg_stat_user_tables` on the standby, which does not track the primary's
  activity.)

Who connects, and how:
- Through the `talaria-postgres` Service: `DATABASE_URL*` in
  `helm/talaria/templates/secrets.yaml`, Logstash's `POSTGRES_HOST`, and the
  weekly k8up dump (`PGHOST: talaria-postgres` in
  [`infra/k8up/templates/talaria-atomic-backup.yaml`](../infra/k8up/templates/talaria-atomic-backup.yaml)).
- Through `talaria-postgres-replica`: `DATABASE_REPLICA_URL_*` and the
  talaria-dev refresh. The app falls back to the primary when the replica is
  missing or lagging (`core/database/replica.py`).
- Access rules: the `talaria-postgres` NetworkPolicy lists every client
  component. `talaria-application-egress` restricts egress for every pod in the
  namespace.

## Decision: CloudNativePG

Kubernetes is the witness. SQL Server's Availability Groups lean on Windows
failover clustering for quorum, and a two-node cluster adds a file share or
cloud witness. Here the equivalent is the K3s control plane: a three-member
etcd quorum on ubuntu, ubuntu-3 and ubuntu-5, which survived the 2026-12-24
outage. CloudNativePG records the current primary in the Kubernetes API, so a
partitioned node cannot win the vote.

Alternatives considered:
- **A scripted promotion** (`pg_promote` plus a Service switch). Simplest, but
  it still needs someone to notice and run it. That is what failed this time.
- **Patroni** with the Kubernetes API as its store. Proven, but it needs a
  Spilo-style image and hand-built Services and fencing. That is everything
  CNPG already ships.
- **pg_auto_failover** needs a separate monitor node, which becomes the new
  single point of failure. **repmgr** has no Kubernetes-native fencing.

### What we depend on CNPG to do

These come from the CNPG docs and release notes. Confirm each one in the
failover drill below; don't assume them.

- **Services that follow the primary.** It maintains `<cluster>-rw` (the
  primary), `-ro` (standbys only) and `-r` (any instance).
- **Detection.** It decides the primary is unhealthy from the pod's Ready
  condition, so a dead node does not have to wait for eviction. The docs give
  roughly 40–55 s from node loss to "unready". Failover then starts after
  `failoverDelay`, which defaults to 0.
- **Self-fencing.** An isolated primary shuts itself down. This mechanism is
  changing:
  - Up to 1.30 it was a liveness-probe check (no API server and no peers
    reachable means restart).
  - In 1.31 it moved into the primary lease: when the lease can't be renewed,
    it checks its peers and shuts down fast.
  - Known gap (issue #11280): an isolated primary can keep writing on sessions
    that are already open for up to `smartShutdownTimeout` (180 s by default).
- **Version floor.** Fixes we need: 1.29.1 (failover did not trigger when the
  primary's node became unreachable) and 1.30.1 (an unreachable old primary is
  demoted immediately). **Install 1.31.x or later.**
- **Bootstrap.** `bootstrap.pg_basebackup` from an `externalClusters` entry
  needs the same major version, architecture and tablespaces, and a role with
  `REPLICATION`. A replica cluster (`spec.replica.enabled: true`) keeps
  streaming from the external source until it is promoted, which is what makes
  a short cutover possible.

## Target shape

- One `Cluster` named `talaria-db` in namespace `talaria`, running
  `ghcr.io/cloudnative-pg/postgresql:15.x`. Same major version: the clone
  requires it. A later major upgrade is a separate change.
- **Two instances**, one on ubuntu-3 and one on ubuntu-5. Use node affinity for
  those two hosts plus required pod anti-affinity. CNPG places instances by
  scheduling; it does not pin an instance number to a node.
- **Async replication**, matching today. Switch to
  `synchronous: {method: any, number: 1, dataDurability: preferred}` only if
  losing the last fraction of a second of writes on failover stops being
  acceptable. `preferred` drops back to async when the standby is down, so the
  primary never blocks on it.
- **Fencing settings:** `smartShutdownTimeout: 0` to close the write window
  above. `failoverDelay` stays at 0 unless the drill shows flapping.
- **Resources:** keep the primary at 20 Gi requested / 28 Gi limit. The standby
  gets the same, so it can actually serve as primary. ubuntu-3 needs room for
  that after the OOM work (see [Risks](#risks)).
- **Postgres settings:** carry over the measured ones from
  [`infra/postgres-storage/talaria-values.yaml`](../infra/postgres-storage/talaria-values.yaml):
  - `shared_buffers`, `max_connections=250`, statement and idle timeouts,
    `pg_stat_statements`, `random_page_cost`;
  - `max_slot_wal_keep_size=64GB`;
  - the standby's `max_standby_streaming_delay=15min`.

  CNPG controls replication, `listen` and `hba`. Talaria's own hba ConfigMap
  goes away.
- **Roles:** the physical clone carries every role and password across. Moving
  them into CNPG's `managed.roles` is optional follow-up work.

### Storage: the open decision

CNPG creates its own PVCs (`talaria-db-1`, `-2`, and so on). After a rebuild
the number goes up, so static PVs bound to fixed claim names break on the first
rebuild. Options:

1. **A local-path StorageClass with a per-node path.** It would map ubuntu-3 to
   the dedicated SSD (`/var/lib/talaria-postgres-ssd/cnpg`) and ubuntu-5 to
   `/var/lib/talaria-db`. First check that the k3s-bundled local-path
   provisioner supports per-class node paths. Older versions only take one
   global `nodePathMap`.
2. **Labelled static local PVs** plus `storage.pvcTemplate.selector`. A new PVC
   binds to any free PV carrying the label, so each node needs a spare PV
   created before a rebuild.
3. **A small dedicated provisioner**, such as the sig-storage
   local-static-provisioner, over a mounted directory on each node.

Whatever is chosen has to keep the
[`infra/postgres-storage`](../infra/postgres-storage/README.md) rule: a missing
SSD must make the instance fail. It must never quietly write to the root
filesystem underneath. The `nofail` mount and the `.talaria-volume-id` marker
exist for exactly this. CNPG's init will not check that marker, so the
directory path itself has to be the guard, for example a subdirectory that
exists only on the mounted SSD.

## Risks

- **Disk headroom on ubuntu-5.** The database (376 GB, growing 3–4 GiB a day)
  will fill ubuntu-5's root NVMe in a couple of months. The 135 GB
  `auction_snapshots_legacy` partition ages out on 2027-01-15, and weekly
  snapshot partitions run about 3–4 GB, so the steady state is far smaller.
  Run the base backup after that drop rather than copying data due for
  deletion. Either way, add disk-free alerting for both database nodes.
- **OOM on ubuntu-3.** The outage started with a node-level OOM, made worse by
  `vm.oom_kill_allocating_task=1` from `k3s-cluster`'s `join-cluster.sh` and
  `apply-updates.sh`. With that setting the kernel kills whichever process
  happened to ask for memory, `dbus-daemon` included. Fix it fleet-wide first,
  as a separate `k3s-cluster` change. Otherwise ubuntu-3 can still drop out,
  just with a failover instead of an outage.
- **Losing the standby's node can restart a healthy primary.** One third-party
  report (spatiumddi #3021): the primary's API connection went through the node
  that was lost, so the isolation check fired. Both database nodes here also
  run K3s API servers. Include this case in the drill.
- **Both database nodes are etcd members.** Losing ubuntu-3 and ubuntu-5
  together also loses quorum. That is acceptable: it is a two-node outage
  either way.
- **Network policy.** CNPG pods need:
  - egress to the API server (the node IPs on 6443) for the instance manager;
  - the operator reaching each instance's status port (8000);
  - instances reaching each other on 5432;
  - every current client reaching the new pods, which carry the
    `cnpg.io/cluster: talaria-db` label rather than Talaria's component labels.

  kube-router rejects new pods for about the first 15–30 s (see the comment in
  `talaria-postgres`'s NetworkPolicy). That will look like refused connections
  during drills.

## Migration

The order avoids running two full instances on ubuntu-3 at once. It would not
have the memory: 31 GiB, and the current primary already requests 20.

0. **Prerequisites.** All of these must be in place before anything changes:
   - the OOM sysctl fix is deployed on ubuntu-3 and ubuntu-5;
   - the storage option is chosen and tested with a throwaway Cluster;
   - the operator (≥ 1.31) is installed as a selfhosted chart, e.g.
     `infra/cloudnative-pg`;
   - a fresh validated k8up dump exists.
1. **Retire the hand-built standby.**
   - Set `postgresReplica.enabled: false` and drop its slot on the primary.
   - That frees about 376 GB and 16 Gi of requests on ubuntu-5.
   - Talaria falls back to the primary for reads in the meantime.
2. **Seed the new cluster as a replica cluster.**
   - Create `talaria-db` with one instance on ubuntu-5 and
     `replica.enabled: true`, cloning from `talaria-postgres` over a
     `REPLICATION` role. The hba file and NetworkPolicy must allow it.
   - At about 125 MB/s on 1 GbE, the copy takes at least an hour.
   - Then watch it stay current for a day.
3. **Cutover.** Expect minutes of downtime:
   1. Scale every Talaria writer to zero.
   2. Confirm the new cluster has replayed up to the primary's
      `pg_current_wal_lsn()`.
   3. Promote it (`replica.enabled: false`).
   4. Point Talaria at `talaria-db-rw` / `talaria-db-ro`: secrets, Logstash,
      k8up `PGHOST`, the dev refresh source.
   5. Scale the writers back up.

   The primary is now on ubuntu-5.
4. **Stop the old primary.** Scale `talaria-postgres` to 0 and keep its data
   directory as the stale rollback copy, as with the Kioxia copy today.
5. **Add the second instance.** Set `instances: 2`. CNPG clones the new standby
   onto ubuntu-3's SSD, where 556 GB is free beside the 381 GB rollback copy.
6. **Choose where the primary normally lives.**
   - ubuntu-5 is the stronger machine (32 cores, 60 GiB).
   - ubuntu-3 has the dedicated SSD and less memory pressure.
   - Run `kubectl cnpg promote talaria-db <instance>` to put it on the chosen
     side.
   - CNPG has no "preferred primary" setting. After any failover the primary
     stays where it landed, so switching back is a deliberate step in the
     runbook.
7. **Clean up.**
   - Remove the old StatefulSets, Services and hba ConfigMap from the Talaria
     chart.
   - Move the durable parts of this plan into the Talaria chart's README and
     `infra/postgres-storage/README.md`, then delete this file.

**Rollback:**
- **Before step 3:** delete `talaria-db`. Nothing has changed.
- **Between steps 3 and 4:** the old primary is intact but missing every write
  since the cutover. Rolling back means losing those writes, and doing it
  before the first write gives you the old database unchanged.
- **After step 5:** restore from the k8up dump or the stale copy, following
  [`infra/k8up/recovery`](../infra/k8up/recovery/README.md).

## Acceptance drills

Run each with Talaria live, and record the measured failover times in the
README:

- [ ] Planned switchover (`kubectl cnpg promote`). Writers reconnect without
      help.
- [ ] Delete the primary pod. A standby is promoted and the old primary
      rejoins as a standby.
- [ ] **Partition the primary's node** (block its IPv4 the way 2026-12-24 did,
      or stop k3s on it). Check that:
      - the standby is promoted within the documented window;
      - the isolated primary stops accepting writes, including on sessions
        that were already open;
      - it rejoins as a standby, or is rebuilt, once the network returns;
      - nothing ends up with two primaries.
- [ ] Partition the **standby's** node. The primary must stay up. This is the
      spatiumddi case.
- [ ] Full reboot of each database node.
- [ ] Weekly k8up dump succeeds against `talaria-db-rw`, and an isolated
      restore passes.

## Monitoring

- Scrape CNPG's metrics (port 9187) into the existing stack.
- Dashboard: replication lag, instance count, last failover.
- Per [alerts policy](../infra/grafana-dashboards/alerts/rules.json) and the
  "emergencies only" rule, page only when there is **no writable primary**
  or **no standby for more than 30 min**. A completed failover is a dashboard
  event, not a page.

## Sources

- [CNPG automated failover (1.28)](https://cloudnative-pg.io/docs/1.28/failover/)
  and [1.30](https://cloudnative-pg.io/docs/1.30/failover/)
- [CNPG instance manager: primary isolation](https://cloudnative-pg.io/docs/1.28/instance_manager/)
- [Move isolation check to the primary lease, PR #11357](https://github.com/cloudnative-pg/cloudnative-pg/pull/11357)
  and [issue #11738](https://github.com/cloudnative-pg/cloudnative-pg/issues/11738)
- [Isolated primary still accepts writes, issue #11280](https://github.com/cloudnative-pg/cloudnative-pg/issues/11280)
- [Isolation check restarts primary when one replica is unreachable, issue #11641](https://github.com/cloudnative-pg/cloudnative-pg/issues/11641)
- [spatiumddi #3021: losing a replica's node restarts the primary](https://github.com/spatiumnorth/spatiumddi/issues/3021)
- Release notes: [1.29](https://cloudnative-pg.io/docs/1.30/release_notes/v1.29/),
  [1.30](https://cloudnative-pg.io/docs/1.30/release_notes/v1.30/),
  [1.31](https://cloudnative-pg.io/docs/1.31/release_notes/v1.31/)
- [CNPG bootstrap (1.28)](https://cloudnative-pg.io/docs/1.28/bootstrap/) and
  [replica clusters](https://cloudnative-pg.io/docs/1.29/replica_cluster/)
