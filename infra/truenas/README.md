# infra/truenas — the NAS's API, from the repo

`nas` is a CLI for the TrueNAS at `192.168.4.36` (TrueNAS SCALE 25.10.3.1
Community Edition, UGREEN DXP8800 Plus, pool `vault`: 8× 28 TB RAIDZ2 with
every bay full). It is on `$PATH` in the agent workspace from v60, and runs
from a checkout as `infra/truenas/nas`. Python stdlib only.

```
nas version | whoami [--admin] | pools | datasets [PREFIX] [-d N]
nas snapshots [DATASET] | alerts [--all] | shares [--all] | services
nas disks | tasks | methods [REGEX] | call METHOD [JSON]      (--json on all)
```

It is the first half of [#328](https://github.com/zdiemer/selfhosted/issues/328).
The second half, declarative settings with `nas plan` / `nas apply` using the
admin key, isn't built yet.

## Two keys, two users

| 1Password item | TrueNAS user | Role | Used by |
|---|---|---|---|
| `op://homelab/truenas-api-readonly` | `nas-readonly` (uid 3003) | `READONLY_ADMIN` | every `nas` command |
| `op://homelab/truenas-api-admin` | `nas-admin` (uid 3004) | custom, see below | `nas whoami --admin` only, for now |

Each user has no password, no shell, no SMB access, and its own group, which is
what the privilege attaches to. Both were created on 2026-12-30. Neither key
expires.

The **read-only key** is cached for 12 hours in tmpfs
(`$XDG_RUNTIME_DIR/nas/` or `/dev/shm/selfhosted-<uid>/nas/`, mode 0600). If
the NAS refuses a cached key, `nas` fetches it again from 1Password once. The
**admin key** is read from 1Password on every use and never written anywhere.
Both reads go through `op`, and `nas` runs `scripts/op-session.sh ensure` itself
when there is no session.

The `nas-admin` privilege is `READONLY_ADMIN, SERVICE_WRITE, SHARING_NFS_WRITE,
SHARING_SMB_WRITE, DATASET_WRITE, SNAPSHOT_TASK_WRITE, POOL_SCRUB_WRITE,
ALERT_WRITE, ALERT_LIST_WRITE`. The NAS itself therefore refuses, whatever a
client sends:

- deleting datasets, zvols or snapshots (`*_DELETE`)
- rolling back or bulk-destroying snapshots (`SNAPSHOT_WRITE`, see below)
- anything touching pool layout, including starting a scrub (`POOL_WRITE`)
- iSCSI, which is democratic-csi's (`SHARING_ISCSI_*`)
- accounts, privileges, API keys, file ACLs, disks, updates, reboot

### Role names that mislead

These come from `core.get_methods` on 25.10, checked with role inheritance
resolved. They shaped the list above.

| Role | Sounds like | Also grants |
|---|---|---|
| `SNAPSHOT_WRITE` | create snapshots | `pool.snapshot.rollback`, `pool.dataset.destroy_snapshots`. Kept out. |
| `POOL_SCRUB_WRITE` | run scrubs | scrub *schedules* only; `pool.scrub.run` needs `POOL_WRITE` |
| `SNAPSHOT_TASK_WRITE` | snapshot schedules | `rsynctask.*` and `vmware.*` too. Kept, because the pool has no snapshot tasks and adding them is the first job; plan/apply must refuse rsync tasks. |
| `DATASET_WRITE` | properties | rename, lock, change_key, promote, `systemdataset.update` |
| `SERVICE_WRITE` | settings | stopping NFS or iSCSI, which takes every PVC down |
| `READONLY_ADMIN` | read only | `api_key.create/update/delete` (its own keys), `support.new_ticket` |

`config.save` (a full config backup) needs `FULL_ADMIN`, so no key here can
take one.

## Network and TLS

The workspace NetworkPolicy has one rule for this: `networkPolicy.nasIP`
(`dev/agent-workspace/values.yaml`), TCP 443 to that address only. NFS, SMB
and iSCSI stay unreachable from the workspace. The democratic-csi controllers
are the only other API client
([shared-isolation](../shared-isolation/README.md#storage-controllers)).

TLS is verified against the NAS's own certificate,
`infra/democratic-csi/trust/truenas-api.crt`. It is self-signed, carries the
IP as a SAN, and expires 2027-11-22. The image copies it to
`/usr/local/share/selfhosted/truenas-api.crt`. `nas` looks for it in this
order: `$NAS_CA`, that path, then the repo next to the script, then
`~/code/selfhosted` and `~/Code/selfhosted`. When the cert is renewed, update
the repo copy and rebuild the image.

## The API

JSON-RPC 2.0 over `wss://192.168.4.36/api/v25.10.2`, with login through
`auth.login_ex` (`API_KEY_PLAIN`). The version is pinned
(`NAS_API_VERSION`) so a NAS upgrade can't change method shapes under us.
`/api/versions` lists what the NAS still serves. Bump the pin deliberately
after an upgrade.

The REST API (`/api/v2.0`) **is removed in TrueNAS 26.04**. democratic-csi
still uses it: the NAS's `RESTAPIUsage` alert counts about 10,600 REST logins a
day. Before upgrading the NAS to 26.04, find out whether democratic-csi has a
JSON-RPC (WebSocket) TrueNAS driver. If it doesn't, that blocks the upgrade,
because every truenas-iscsi and truenas-nfs volume operation would fail.

## Things worth knowing

- **Logins are rate-limited.** Every `nas` command is one login, and a burst
  of a few dozen in a minute gets `EBUSY: Rate Limit Exceeded`. `nas` says so
  and doesn't retry, since a retry only extends the limit. In a script, make
  one `nas call … --json` rather than a loop of commands.
- **Jobs aren't visible.** A key sees only the jobs it started itself, so
  `core.get_jobs` is always empty for `nas-readonly`. Use the UI's task
  manager.
- **`methods` lists only what the key can call.** For the roles behind a
  write method, check the table above, or run `core.get_methods` with a key
  that has the role.
- **No SMART data.** 25.10 removed the SMART API (`smart.test.*`), so drive
  ages aren't readable here. `nas disks` shows temperatures.

## Used by health-exporter

`infra/health-exporter` imports this file as `nas.py` (a chart symlink) and
polls the NAS every five minutes with the same nas-readonly key, resolved from
the same 1Password item, for the pool, disk and alert metrics behind
`sh-nas-pool-degraded` (#479). Keep `WebSocket`, `Client`, `find_ca`, `HOST`
and `API_VERSION` importable; its tests check for them. Rotating the read-only
key means re-running `infra/health-exporter/upgrade.sh` as well.

## Rotating or revoking a key

**Rotate:**

1. In the UI, go to *Credentials → Users →* `nas-readonly` or `nas-admin`
   *→ API Keys → Add*.
2. Replace the `credential` field of `truenas-api-<role>` in 1Password. Use
   the app, or `op item edit --template <file>` from a tmpfs file. Never pass
   it as an argv assignment (`credential=...`), which lands in `/proc` and in
   shell history.
3. Delete the old key in the UI.

The workspace cache refreshes itself the first time the NAS refuses the old
key.

**Revoke:** delete the key in the UI. For the admin user, also remove the
`nas-admin` privilege, so a new key can't be issued and inherit its roles.
