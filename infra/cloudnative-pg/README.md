# CloudNativePG operator

`./upgrade.sh` installs the CloudNativePG operator (Helm release `cnpg` in
`cnpg-system`) with the chart's CRDs and admission webhook. It is pinned to
chart 0.30.0 / operator 1.31.0. That is the minimum the Talaria failover plan
accepts, for the reasons in
[`plans/talaria-postgres-failover.md`](../../plans/talaria-postgres-failover.md).

The operator creates no databases. Each `Cluster` lives in its application's
namespace and chart. Installed 2026-12-24 for the storage test in that plan;
no production database runs on it yet.

Notes:
- **Kubernetes API access.** The operator and every instance pod use the
  Kubernetes API (instances renew the primary lease through it). An
  application namespace with egress NetworkPolicies, Talaria's included, must
  allow instance pods to reach the API servers. The operator must also reach
  instance pods on TCP 8000 (status) from `cnpg-system`.
- **Always set `imageName`.** Since 1.31, a Cluster without one gets a
  PostgreSQL 19 image.
- **Before 1.32:** native Barman Cloud support is removed. Nothing here uses
  it; backups stay with k8up.
- **Upgrading the operator restarts the instance manager in every Cluster.**
  Plan it like a database maintenance window, and read the release notes
  first.

Verify after an upgrade:

```sh
kubectl -n cnpg-system rollout status deploy/cnpg-cloudnative-pg
kubectl get crd clusters.postgresql.cnpg.io
```
