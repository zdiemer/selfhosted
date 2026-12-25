# dev/preview

Branch previews. `preview up` builds the current checkout on the in-cluster
BuildKit and runs it at `https://pv-<name>.zachd.duckdns.org`, behind
Authelia, for a day. Running it again rolls the new build in place.

## Why

An agent working on a site or an app could open a PR and nothing else. Nobody
could see the change running until it merged and deployed. A preview gives the
agent a real deploy to test end to end (with `shot`, or against a `dev-db`
database), and gives you a link to open on your phone before anything merges.

## Use

```bash
cd ~/code/diemer.codes          # on any branch, uncommitted changes included
preview up                      # → https://pv-diemer-codes-topo-sf.zachd.duckdns.org/
preview shot diemer-codes-topo-sf / -- --mobile
preview rm diemer-codes-topo-sf
```

| command | does |
|---|---|
| `up [DIR]` | build `DIR/Dockerfile` (`--dockerfile`, `--context`, `--target`, `--build-arg K=V`), push it to `zdiemer/preview/<name>`, run it. `--image REF` runs an existing image instead. `--port` (default: the Dockerfile's first `EXPOSE`, else 80), `--health /path` (default: a TCP check), `--env K=V`, `--db NAME[:VAR]`, `--ttl` (24h default, 7d max), `--cpu/--mem/--mem-limit` |
| `ls` | every preview, readiness, time left, URL, and the repo/branch/sha it came from |
| `url NAME` | the public URL; also prints the in-cluster one |
| `shot NAME [PATH] [-- ARGS]` | `shot` against the in-cluster URL, so no login is needed |
| `logs NAME [-f]` | the app's log |
| `extend NAME --ttl 2d` | move the expiry, counted from now |
| `rm NAME... [--keep-image]` | delete the preview and every tag in its registry repository |

With no `--name`, the name is `<repo>-<branch>` (just `<repo>` on main),
trimmed to 40 characters.

`--db` takes a database made with `dev-db up` (dev/devdb) and sets
`DATABASE_URL` in the app, or `REDIS_URL` for redis, or the variable you name.

## Design

- **The chart is only the frame**: quota, network policy, the forward-auth
  Middleware, the janitor, and the `preview-config` ConfigMap. Each preview is
  a Deployment, Service, Ingress and env Secret that the CLI creates, all
  labelled `preview.zachd/name=<name>`.
- **Always behind Authelia.** Every Ingress names the `preview-forwardauth`
  Middleware, and the self-test in `upgrade.sh` checks that an unauthenticated
  request is redirected to the login. The session cookie covers
  `*.zachd.duckdns.org`, so a phone that is already signed in sees no prompt.
- **One DNS label**, `pv-<name>`: the wildcard certificate covers one level
  only, and CoreDNS plus DuckDNS already answer any name under it.
- **Network**: previews run unreviewed code, so they get the internet and the
  dev databases, and nothing else: no LAN, no tailnet, no other namespace.
  Inbound comes only from Traefik and the workspace. The workspace reaches a
  preview directly at `http://pv-<name>.preview.svc.cluster.local`, which is
  how agents test it without a browser login.
- **Pod security is baseline**, the cluster default, not restricted. A preview
  runs whatever image a repo builds, and many of those (anything `FROM
  nginx:alpine`) start as root. Each pod still has no service-account token,
  no privilege escalation and the runtime seccomp profile.
- **Env goes in a Secret**, not the Deployment, and a hash of it in the pod
  template rolls the pod when it changes. That keeps a database URL out of
  `kubectl get deploy -o yaml`; it does not make a preview a safe place for a
  production credential. Do not pass one.
- **Images** go to one registry repository per preview,
  `zdiemer/preview/<name>`, tagged with the commit (plus `-d<time>` when the
  tree is dirty). `preview rm` deletes that repository's tags by digest, which
  cannot touch any other repository (infra/registry README "Pruning" explains
  why per-repository matters). The janitor has no registry credential, so an
  expired preview leaves its repository behind: the next prune can drop
  `zdiemer/preview/*` wholesale.
- **Expiry** works as in dev/devdb: an epoch-seconds annotation the janitor
  checks every 15 minutes.
- **Off the laptops**, at `batch-worker` priority, under a namespace quota.

## Deploy

```bash
./upgrade.sh     # helm upgrade, then runs a preview and checks it is gated
```

`SKIP_SELFTEST=1` skips the check. Tests: `python3 -m unittest discover -s dev/preview/tests`.

## Not here (yet)

- **A repo's whole chart.** A preview is one container. Apps that need a
  worker, Elasticsearch or a chart's worth of config are not covered; their
  own dev environments are (talaria's `tilt up`).
- **Secrets.** There is no way to hand a preview a vault secret, on purpose.
  An app that cannot start without one needs a dev-mode default.
