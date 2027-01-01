# Service-scoped secrets

Status: design agreed with the owner 2027-01-01. Nothing built yet. #630.
Companion: [`gitops-cd.md`](gitops-cd.md). That plan cannot deploy a chart through
Argo CD until this plan has moved the chart's secrets out of Helm values.

## Where this starts from

- **One vault.** Every chart's secrets are in `op://homelab/<area>-<chart>`:
  39 charts in this repo with a `values.local.tpl.yaml`, plus the app repos
  (money, gamedex, smitele-bot, sms-relay, …). Item names are already per
  service. Access isn't: whoever can read one can read all of them.
- **Secrets enter the cluster as Helm values.** `upgrade.sh` resolves the
  template with `op inject` into tmpfs, and the chart renders `kind: Secret`
  from those values. 55 templates do that. So every deploy needs a signed-in
  1Password session and sees every secret of the chart it deploys.
- **The agent workspace signs in as the owner.** `scripts/op-session.sh` drives
  `op signin` with a stored account password. Any agent session, and anything
  that compromises one, can read the whole account, including personal vaults.
  This is the largest gap, bigger than anything inside the cluster.
- **Already good, and unchanged by this plan:** k3s encrypts Secrets at rest.
  The etcd restore key is kept away from the snapshots (`infra/etcd-backup`).
  An age-encrypted vault backup goes to the NAS (`secrets backup`).

## Target

```mermaid
flowchart LR
    subgraph 1Password
      V1[svc-* vaults]
      V2[k8s-apps / k8s-infra]
      V3[ci]
      BG[break-glass]
    end
    C[Connect server<br/>ns onepassword] -->|first fetch and changes only| V1 & V2 & V3
    subgraph cluster
      E[External Secrets Operator] --> C
      N1[ns finance: SecretStore<br/>token scoped to svc-money] --> E
      N2[ns media: SecretStore<br/>token scoped to k8s-apps] --> E
    end
    W[agent workspace] -->|reads: Connect token| C
    W -->|writes: own service account| V1 & V2 & V3
    B[NAS backup timer on zachd-ubuntu<br/>own read-all service account] --> V1 & V2 & V3 & BG
```

### Vaults are the unit of access

| Vault | Holds | Read by |
|---|---|---|
| `svc-<name>` | One sensitive service each: authelia, money, registry, cloudflared, traefik-certs/duckdns, democratic-csi, actions-runner | That service's namespace only |
| `k8s-apps` | Lower-risk app credentials | App namespaces bound to it |
| `k8s-infra` | Lower-risk infra credentials | Infra namespaces bound to it |
| `ci` | Registry push robot, the bump-PR GitHub App key, runner PAT | ARC runner namespaces, argocd |
| `break-glass` | etcd restore keys, the NAS backup age key, internal CA material, the Connect credentials file | Nothing automated except the NAS backup |

Which item goes where is step 1, decided by the owner. A service gets its own
vault when reading another service's secrets through it would matter. Everything
else goes in a tier vault. That's cheaper, because each `svc-*` vault costs a Connect grant and a token.

### Cluster reads go through a 1Password Connect server

The account's plan caps service accounts at **1,000 requests per 24 hours
across the whole account** (1,000 reads and 100 writes per hour per token)
([rate limits](https://developer.1password.com/docs/service-accounts/rate-limits/)).
About 45 services, each with an ExternalSecret refreshing hourly, would use all of
that. Connect keeps its own copy of the vaults in the cluster and talks to 1Password only on a first
fetch or a change ([Connect](https://developer.1password.com/docs/connect/)).
ESO's refreshes then cost 1Password nothing.

- Connect runs in namespace `onepassword`. Its NetworkPolicy allows ingress only
  from ESO and the workspace, and egress only to 1Password.
- Connect has access to every vault except `break-glass`. Its credentials file
  sits in the cluster and in `break-glass`. Loss of the cluster is recovered
  from `break-glass`, by hand.
- **One `SecretStore` per namespace, no `ClusterSecretStore`.** Each store holds
  a Connect access token scoped to that namespace's vaults. A compromised
  namespace, or a chart that asks for someone else's item, gets refused by
  Connect and not just by RBAC. Tokens can be revoked one at a time without
  touching the server. A `secrets bind <namespace> <vault>…` verb creates the
  token and the store.

**Fallback if Connect is not available on this account.** The staff answer is
that it is, but no current plan matrix confirms it. Step 1 checks in the
1Password UI. Without Connect, each namespace gets its own service account
instead, and ESO refreshes once a day or only when the ExternalSecret spec
changes. That's about 50–100 requests a day. It fits, but rotations take up to a
day to arrive, and service-account vault access is fixed once created, so
a new vault means a new service account.

### Charts stop carrying secrets

Each `kind: Secret` rendered from values becomes an `ExternalSecret`. Helm
values carry no secrets at all, and `values.local.tpl.yaml` goes away per chart.
A chart that embeds a secret inside a config file uses an ExternalSecret
`template` to render the whole file, rather than passing the value through Helm.

Pods restart when the materialized Secret's content changes (a checksum
annotation or Reloader), not on every refresh.

Secrets that only the cluster ever uses (database passwords, internal
tokens between its own services) come from ESO generators or CNPG-managed
Secrets and never go into 1Password. One is copied to `break-glass` only
if restoring from a backup needs it.

### The agent workspace gets its own credentials

- **Reads** go through Connect, with a token scoped to the service and tier vaults. `op read` and
  `op inject` work against `OP_CONNECT_HOST`/`OP_CONNECT_TOKEN`, so agent reads
  stay off the service-account daily cap. This matters while charts are mid-migration,
  because a single `secrets check` across every chart is well over 100 requests.
- **Writes** go through a workspace service account with write access to the service and tier
  vaults. **Owner decision: agents may create and rotate secrets directly in
  service vaults.** `break-glass` is excluded. Service-account vault access is
  fixed once created
  ([service accounts](https://developer.1password.com/docs/service-accounts/get-started/)),
  so it also gets permission to create vaults. It then has access to the vaults it
  creates. Connect still needs `op connect vault grant` from the owner for a
  new `svc-*` vault. That grant is the one owner step when adding a sensitive service.
  Services in a tier vault need none.
- Then the stored owner password is deleted from the workspace and
  its bundle. `op-session.sh` already prefers `OP_SERVICE_ACCOUNT_TOKEN`.

An agent write now reaches production without a deploy, because ESO picks up the
changed item on its next refresh. That is the cost of the owner's choice. It is
limited by the refresh interval, by restarting only on an actual change, and by 1Password's
item history as the rollback.

### Backup

The weekly NAS backup has to read everything, `break-glass` included, so it gets its
own service account and runs as a host systemd timer on zachd-ubuntu, not in
the cluster. No cluster credential can read `break-glass`.

## Steps

1. **Owner decisions** (#632). Confirm Connect is available. Approve the vault layout. Sign
   off the item-by-item classification table, which an agent drafts from
   `secrets show`.
2. **Foundation** (#633). In an owner session: create the vaults, move the items and create the Connect server.
   Then new chart `infra/external-secrets` (ESO, Connect, NetworkPolicies),
   the `secrets bind` verb, and `secrets status`/`check` that recognize
   ExternalSecret-backed charts.
3. **money pilot** (#634). money's Secrets become ExternalSecrets, its template and
   `op inject` path are deleted, and it restarts only on change. This is also the
   pilot for `gitops-cd.md` step 3.
4. **Workspace credentials** (#635). A Connect token for reads, a service account for
   writes, and a separate read-all service account for the NAS backup. Delete the owner password.
   Update `docs/code-tree-CLAUDE.md` and the `secrets` skill.
5. **Everything else** (#636). One chart per PR. Simple Secrets first; charts that put
   secrets into config files last. Then in-cluster generated secrets. When
   `homelab` is empty: retire the `op inject` helper, update the conventions,
   move the durable parts into `infra/external-secrets/README.md`, and delete
   this file and the `homelab` vault.

Steps 3 and 4 only depend on step 2 and can run in parallel.

## Ruled out

- **One ClusterSecretStore with a read-all credential.** It's simpler, but any namespace
  that can create an ExternalSecret could read any service's secrets. That's the
  flat access this plan exists to remove.
- **ESO straight to 1Password with service accounts, hourly refresh.** It goes over the
  daily cap on this plan. Kept only as the slow-refresh fallback above.
- **The 1Password Kubernetes Operator instead of ESO.** It works with Connect too,
  but ESO has generators, templating for config files, and the same shape for
  any future non-1Password secret source. Argo also handles ESO resources
  without special cases.
- **SOPS or sealed secrets in git.** This would move the source of truth out of
  1Password, where the owner, the phone and the NAS backup already look, and
  put an encryption key in the cluster to protect.
