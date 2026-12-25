# dev/devdb

Throwaway databases for agents. `dev-db up postgres` starts one in the `devdb`
namespace in about ten seconds, prints its URL, and the janitor deletes it when
its TTL runs out.

## Why

Agents testing a migration or a query had two choices: test against nothing, or
test against the real database. The workspace pod cannot run a second Postgres
of its own (no root, 4 cores, and its `$HOME` is the one volume every session
shares). A pod per database in its own namespace is cheap, isolated from
everything real, and cleans up after itself.

## Use

```bash
dev-db up postgres --name talaria-mig            # prints postgresql://dev:…@devdb-talaria-mig.devdb.svc.cluster.local:5432/dev
eval "$(dev-db env talaria-mig)"                 # exports DATABASE_URL
uv run alembic upgrade head
dev-db shell talaria-mig -- -c '\dt'             # psql in the pod
dev-db rm talaria-mig
```

| command | does |
|---|---|
| `up ENGINE` | `postgres`, `mariadb` or `redis`. `--version 16`, `--ttl 2h` (default 24h, max 7d), `--load dump.sql`, `--replace`, `--cpu/--mem/--mem-limit/--size` |
| `ls` | every database, its image, readiness and time left |
| `url NAME` / `env NAME [--var X]` | the connection URL, or an `export` line (`DATABASE_URL`, or `REDIS_URL` for redis) |
| `shell NAME [-- ARGS]` | psql / mariadb / redis-cli inside the pod. With ARGS it runs non-interactively |
| `load NAME FILE` | `.sql`, `.sql.gz`, or a `pg_dump -Fc` archive (detected by its magic bytes, restored with `pg_restore --no-owner`) |
| `dump NAME [-o FILE]` | plain SQL from pg_dump or mariadb-dump |
| `extend NAME --ttl 2d` | move the expiry, counted from now |
| `logs NAME [-f]` | the server log |
| `rm NAME...` | delete now |

With no `--name`, the name is `<repo>-pg` (or `-maria`, `-redis`), taken from
the current git checkout. A second `up` with the same name refuses rather than
handing two agents one database.

Previews can use a database too: `preview up --db talaria-mig` (dev/preview)
copies its URL into the preview's environment.

## Design

- **The chart is only the frame**: quota, network policy, janitor, and the
  `dev-db-config` ConfigMap holding engine images and defaults. Each database
  is a Deployment, Service and Secret that the CLI creates, all labelled
  `devdb.zachd/name=<name>`. A chart upgrade never touches a running database,
  and bumping an engine image needs no new workspace image.
- **Data is an emptyDir**, capped by `--size`. A pod restart or node drain
  empties the database. That is the trade: no PVCs to leak, no storage class
  to be slow, and nothing here is worth keeping. The quota sets
  `persistentvolumeclaims: 0` to keep it that way.
- **Restricted pod security.** Each engine runs as its image's own numeric uid
  (`engines.*.uid`) with all capabilities dropped.
- **Network**: databases accept connections from the `claude` and `preview`
  namespaces only, on their engine ports, and have no egress at all, DNS
  included. The workspace's own NetworkPolicy allows TCP to this namespace.
- **Expiry** is an epoch-seconds annotation, `devdb.zachd/expires`, which the
  janitor CronJob compares with `date +%s` every 15 minutes. It leaves alone
  anything without that annotation, since only a hand-made object lacks one.
- **Off the laptops**, and at `batch-worker` priority: a dev database never
  preempts a real application.
- **Passwords** are generated per database and live only in its Secret.

## Deploy

```bash
./upgrade.sh          # helm upgrade, then starts and checks each engine
```

`SKIP_SELFTEST=1` skips the engine check. Tests: `python3 -m unittest discover -s dev/devdb/tests`.

## Not here (yet)

- **Elasticsearch**: talaria uses it, but it wants 2 GB of heap and a
  `vm.max_map_count` the restricted profile cannot set. Add it as an engine if
  someone needs it.
- **Cloning a live database** (`--from talaria`): it would need production
  credentials in the workspace. Take a `pg_dump` where those already live and
  `--load` it instead.
