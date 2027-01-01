# actions-runner — self-hosted GitHub Actions runners

[Actions Runner Controller](https://github.com/actions/actions-runner-controller)
(ARC) on the cluster, one runner scale set per **private** repo, scaling to
zero between jobs. Private repos are the only ones GitHub meters, and they are
the only ones that should ever get a self-hosted runner (see `values.yaml`).

```
GitHub ◀─long-poll─ listener pod   ns arc-systems
GitHub ◀─long-poll─ listener pod   ns arc-systems
GitHub ◀─long-poll─ listener pod   ns arc-systems            │ job queued
                                                       ▼
                                    runner pod (no Docker daemon), gone after
                           ▲
   arc-systems: gha-runner-scale-set-controller watches AutoscalingRunnerSets
```

## Deploy

1. Create a fine-grained PAT (`values.local.yaml.example` says which
   permissions) and store it: `secrets new infra/actions-runner`.
2. `./upgrade.sh`. Installs the controller, then this chart (a namespace,
   Secret and ServiceAccount per repo), then a scale set per repo in `repos:`. Each appears under that repo's Settings → Actions →
   Runners as `arc` (Idle, until a job arrives).
3. In each repo's workflow: `runs-on: arc`. That is the whole migration.

Add a repo: append to `repos:` in values.yaml, add it to the PAT's repository
list, `./upgrade.sh`. Remove one: delete the entry, `./upgrade.sh` uninstalls
its release and namespace.

## Linux only — where Windows jobs go

Everything here is a pod, so everything here is Linux. A Windows runner pod
would need a Windows node and all ten in this cluster are Linux, and a KubeVirt
VM is not something a runner scale set can schedule. `runs-on: arc` therefore
never satisfies a Windows job.

Windows is the ordinary runner agent installed inside the `dev/win11` guest and
registered as a service — `runs-on: win11`. See that chart's README §A Windows
Actions runner. It is long-lived rather than ephemeral, which is exactly why
the same public-repo prohibition applies there, harder.

macOS has no self-hosted answer at all: no mac in the cluster, and Apple's
licensing rules out a VM. Those legs stay on GitHub's meter.

## What a job gets

`ghcr.io/actions/actions-runner` — Ubuntu with the runner, git, docker CLI,
and not much else. **No node, no python**: `ubuntu-latest` has them preinstalled
and workflows written against it lean on that silently (whatnowgg's
`node --test` did). `actions/setup-python`, `setup-node`, `setup-uv` download
what they need on first use, every job — a runner pod lives for exactly one.

It *does* ship `sudo`, passwordless for the `runner` user, so a workflow that
apt-installs system libraries works unchanged (romnas installs Qt runtime libs
that way). Verified against `ghcr.io/actions/actions-runner:latest`.

**Image builds** go to the in-cluster buildkitd, not a daemon on the runner:

```yaml
- uses: docker/setup-buildx-action@v4
  with:
    driver: remote
    endpoint: tcp://buildkitd.buildkit.svc.cluster.local:1234
    driver-opts: |
      cacert=/var/run/buildkit-client/ca.crt
      cert=/var/run/buildkit-client/tls.crt
      key=/var/run/buildkit-client/tls.key
```

then `docker buildx build` / `docker/build-push-action` as usual. `infra/buildkit`'s
NetworkPolicy admits the `arc-*` namespaces for this. Persistent layer cache
on buildkitd's PVC (drop any `cache-from/to: type=gha`), a memory-hungry build
lands on buildkitd's 16Gi rather than the runner's limit, and the runner pod
is not privileged. `runners.dind: true` is the fallback for a workflow that
still runs plain `docker build`/`docker run` — a privileged dind sidecar with
a cold cache every job.

**Timing-sensitive tests** will be slower than on a hosted runner: these pods
share nodes with everything else. talaria's "5000 categories in under 15ms"
came in at 17.

## Where runners land

Runner pods prefer the two older laptops (`zachd-ubuntu-laptop`,
`-laptop-2`, host_vars `ci_runner: true`). Ansible's `cluster_labels` role labels them `infra.zachd.dev/ci-runner=preferred`
and taints them `PreferNoSchedule` with the same key. Runner pods prefer the
label and tolerate the taint, and long-lived workloads drift off. It keeps CI
bursts off the memory-tight servers. Both are soft: with the laptops full or
down, a runner schedules on a server rather than queueing.

talaria opts out (`preferCiNodes: false`). Its 8Gi limit is above a laptop's
~6.4Gi allocatable, so a heavy Frontend Checks run could push the whole laptop
out of memory. Opting out only drops the preference, so it also lists all three
laptops in `avoidNodes` (a required hostname anti-affinity): at a cap of 5 it
otherwise spilled onto laptop-6. laptop-6 is left out of the CI nodes because it
is on Wi-Fi and gets unplugged.

Jobs there run on 2015-16 mobile CPUs, so expect them to be slower than on the
servers.

## Failure modes

- **Jobs sit on "Waiting for a runner"** with listeners Running: the PAT has
  expired or lost a repo. `kubectl -n arc-systems logs -l app.kubernetes.io/component=runner-scale-set-listener`.
- **One job sits queued with zero runners and an idle listener**, usually the
  job behind `needs` that queued the instant its predecessor finished. That's
  [actions/actions-runner-controller#4776](https://github.com/actions/actions-runner-controller/issues/4776),
  open and unfixed in 0.15.1. GitHub's broker never offers the job: the
  listener's `lastMessageID` stops moving, `assigned job` stays 0, and the
  scale-set service itself reports `totalAvailableJobs: 0` while the REST API
  shows the job queued. Restarting the listener alone is not reliable. Changing
  the scale set's capacity releases it, and **the watchdog does that
  automatically** (`templates/watchdog.yaml`, `files/watchdog.py`). Once a job
  with exactly this scale set's label has been queued 90 s while its namespace
  has no EphemeralRunner, it flips `maxRunners` between the chart's value and
  value + 1, at most every 3 min, and records each nudge in the
  `actions-runner.zachd/watchdog-last-nudge` annotation. It never touches a
  scale set that has runners, because a new listener session can get busy
  runners deleted (#4756). After a nudge the live value can stay at value + 1
  until the next nudge flips it back. `./upgrade.sh` does **not** reset it,
  because Helm only patches fields whose chart value changed, so it never
  overwrites a live edit to an unchanged `maxRunners`. To reset by hand, with no
  EphemeralRunner in the namespace: `kubectl -n arc-<repo> patch
  autoscalingrunnerset arc --type merge -p '{"spec":{"maxRunners":<value>}}'`.
  `kubectl -n arc-systems logs deploy/actions-runner-watchdog` shows what it
  saw. It needs **Actions: read** on the PAT and says `GITHUB DENIED` if that's
  missing. By hand: `kubectl -n arc-<repo> patch autoscalingrunnerset arc
  --type merge -p '{"spec":{"maxRunners":N+1}}'`, or cancel and re-run.
  Delete the watchdog once an ARC release fixes #4776.
- **A job waits ~50 s with zero runners, then starts**: not the bug above. When
  the listener's scale-up lands while the controller is still cleaning up the
  previous finished runner, the controller waits for the listener's next poll
  ("Skipping scale up until listener publishes a fresh desired state"). The
  watchdog's 90 s grace stays above this.
- **Listener CrashLoops right after upgrade**: controller and scale set from
  different ARC versions. `upgrade.sh` pins both to `ARC_VERSION`.
- **A runner pod is Pending**: `resources.requests` don't fit; maxRunners ×
  requests is the worst case per repo.
- **A runner landed on a server while the laptops were idle**: check
  `kubectl get node -l infra.zachd.dev/ci-runner`. An empty result means
  `ansible/apply.sh <node>` has not run there since `ci_runner` changed.

## Network boundary

This chart now creates a namespace-wide NetworkPolicy for every configured
runner namespace: no inbound connections; outbound DNS, public HTTP/HTTPS,
BuildKit mTLS on 1234 and Traefik HTTPS for the registry only. The Traefik rule
permits its other HTTPS routes too; it cannot enforce the registry hostname.
LAN services, Kubernetes API, metadata and tailnet destinations are excluded.
No SSH egress or private dependency registries are allowed without an explicit
policy update. Test with `python3 ../shared-isolation/verify.py --ci`.

The controller and listeners actually run in `arc-systems`; their API/GitHub
network policy is managed by `infra/shared-isolation`. These controls supplement
runner RBAC and BuildKit authentication; trusted private repositories remain a
requirement for sharing the builder.
