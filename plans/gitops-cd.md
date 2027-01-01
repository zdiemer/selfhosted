# GitOps CD: build on PR, deploy merged images through Argo CD

Status: design agreed with the owner 2027-01-01. Nothing built yet. #631.
Depends on [`secrets-scoping.md`](secrets-scoping.md) for every chart that carries
secrets, because Argo CD cannot run `op inject`.

## Where this starts from

Builds are mostly in place already:

- **ARC runners** (`infra/actions-runner`): one scale set per private repo,
  `runs-on: arc`, scale to zero, no GitHub minutes.
- **Shared buildkitd** (`infra/buildkit`), which those runners use through buildx's remote driver,
  with a persistent layer cache.
- **Registry** at `registry.zachd.duckdns.org`.
- PR workflows already build images (money's `build.yml`). They just don't push them.

What's manual is the rest. `build.sh` on a laptop or in the workspace
pushes a fixed tag (money: `pullPolicy: Always`, same tag every time). Then
`upgrade.sh` resolves secrets and runs `helm upgrade`. The submodule pins in
this repo record what was deployed, after the fact.

## Decisions

| Question | Decision | Why |
|---|---|---|
| Build platform | Keep ARC + buildkitd. No Buildkite | Buildkite's free tier still needs self-hosted agents. ARC already does the same job |
| Deploy model | GitOps with **Argo CD** | The cluster follows git, drift is visible, and rollback is a revert. The owner chose Argo over Flux for its UI, accepting about 0.7–1 GiB of memory |
| Approval | **Merging a bump PR in selfhosted** | One tap from the phone. The approval, the audit log and the rollback are all git |
| Scope | App repos **and** infra charts | Imperative infra charts are manual sync until their pre-flight becomes hooks |
| Pilot | money | Private repo (ARC already), already builds in CI, one image, a fixed tag that needs fixing anyway |

## The flow

```mermaid
sequenceDiagram
    participant Dev as PR in app repo
    participant CI as ARC runner + buildkitd
    participant Reg as registry
    participant SH as selfhosted
    participant Owner
    participant Argo as Argo CD
    Dev->>CI: pull_request: build + test, push nothing
    Dev->>CI: merge to main
    CI->>Reg: push app:<sha>
    CI->>SH: open bump PR (pin, targetRevision, image.tag = <sha>)
    SH->>SH: CI: pin, revision and tag agree, tag exists
    Owner->>SH: merge bump PR
    Argo->>SH: sees main change
    Argo->>Argo: sync app at <sha>, image <sha>
```

### Images: immutable tags

Every build pushes `<app>:<sha>` and no tag is pushed twice. Charts switch to
`IfNotPresent`. What's running is then a fact recorded in git, not whatever
was pushed last. `check-release.py` and `check-appversion-drift.sh` change to
match.

The push credential is a registry robot login. Private repos get it in their ARC
runner namespace via ESO (from the `ci` vault). The public repos (gamedex,
smitele-bot, sms-relay) have no ARC runner, on purpose: a fork's PR would run
in the cluster. They build on GitHub-hosted runners and push over the public
registry hostname with a repository secret, **only on `push` to main**, never on
`pull_request`, so fork code never sees the credential.

### Bump PRs

A GitHub App that can open PRs in selfhosted and cannot merge them.
Coordinate with #502 (the cluster agent's app). Reuse it only if its
permissions can stay that narrow. The key lives in the `ci` vault.

After its push, the app repo's workflow opens one PR, or updates the open one
for that app, that changes together:

- the submodule pin → the merged sha. That keeps "the pins record what the
  cluster is running" true, now *before* the deploy instead of after it.
- `deploy/apps/<app>.yaml`, the Argo `Application`: `targetRevision: <sha>`
  and the Helm parameter `image.tag: <sha>`.

A selfhosted CI check asserts that the three agree and that the tag is in the
registry. The pin is a sha that already exists on the app repo's remote, so the
submodule-pin `pre-commit` hook is satisfied.

### Argo CD

- **Lean, because memory is tight until the node RAM upgrade.** One replica of each
  component. No Dex, because Authelia forward-auth sits in front of the UI as it
  does for the other UIs. No notifications or ApplicationSet controllers. Requests come from
  a measured week. It is pinned to a server node, not a CI laptop.
- **Sources.** An app's `Application` points at **the app repo at a sha**, not at
  selfhosted's submodule path. Argo never does a recursive submodule checkout, so
  it doesn't fetch all 18 private submodules on every refresh. Git credentials
  are read-only and come from ESO.
- **AppProjects by tier.** Each project may deploy only into its own namespaces.
  Only the infra project may create cluster-scoped resources. Together with the
  per-namespace SecretStores, a chart cannot request another service's secrets.
- **Sync policy.** Apps get automatic sync, because the merge was the approval.
  `prune` and `selfHeal` stay **off** at first: drift shows up in the UI, but
  Argo doesn't revert a live patch made during an incident (#503 requires such
  patches to reach git before the incident closes). Each gets turned on per app
  once that app is stable.
- **Observability.** Argo's metrics go to Grafana. A failed or degraded sync is a
  dashboard panel, not a page (ntfy is for emergencies only).

### Charts that stay manual

Argo still tracks these and shows their drift, but their `upgrade.sh` keeps
applying them until each pre-flight has become a PreSync hook or is gone:

- `infra/registry` and `infra/buildkit`: node configuration Jobs, PKI, security profiles
- `minecraft`: flushes the world and takes a backup before any change
- `infra/actions-runner`: installs upstream ARC charts in order, pinned to one version
- `infra/etcd-backup`, `infra/grafana-dashboards` (pushes to the Grafana API), `infra/egress-proxy`,
  `infra/alloy`, `infra/democratic-csi`, `infra/coredns-config`, and whatever else
  step 4's survey of all 79 `upgrade.sh` scripts turns up
- `dev/agent-workspace`: **always** manual. Syncing it restarts the pod the
  sessions run in, so it is deployed last and announced, as it is today.

talaria's database migrations become a PreSync Job at the new sha.

## Steps

1. **Immutable tags, push on merge** (#637). money first, then the other builders.
2. **Bump PRs** (#638). The GitHub App, the app-repo workflow and the selfhosted
   agreement check. Needs the owner to create the app.
3. **Argo CD + money pilot** (#640). `infra/argocd`, the AppProjects, money's
   Application. Needs secrets step 3 (#634). Done when a money PR goes from
   merge to bump PR to one tap to synced and Healthy with no laptop or
   1Password session, and a revert rolls it back.
4. **Rollout** (#641). The other apps, then the plain-Helm infra charts on automatic sync, and the
   imperative charts on manual sync with hooks as they're ported. #503 deploys
   through this pipeline. Retire `build.sh`'s push, update the Deploying section of
   `docs/code-tree-CLAUDE.md`, move the durable parts to
   `infra/argocd/README.md`, delete this file.

## Ruled out

- **Buildkite (free tier).** It needs self-hosted agents anyway, so it would be a
  second control plane doing ARC's job.
- **The runner runs `upgrade.sh`.** It would be the least migration, but CI
  becomes deploy access. The runner namespaces' NetworkPolicy blocks the
  Kubernetes API on purpose, and their service account has no permissions.
- **Flux.** About a third of Argo's memory, and its image automation
  writes tags back to git by itself. The owner preferred Argo's UI and per-app
  controls. Revisit only if memory forces it.
- **Argo Image Updater writing tags straight to main.** Main would get ahead of what the owner has
  approved. The bump PR *is* the approval.
