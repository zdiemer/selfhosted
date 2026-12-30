# infra/grafana — the Grafana Cloud stack, from the workspace

`grafana` is a CLI for the stack at `https://maroonmulberry1632.grafana.net`
(Grafana 13.4, Grafana Cloud free tier). Metrics and logs get there through
[`infra/alloy`](../alloy/); dashboards and alert rules are pushed by
[`infra/grafana-dashboards`](../grafana-dashboards/). It is on `$PATH` in the
agent workspace from v62, and runs from a checkout as `infra/grafana/grafana`.
Python stdlib only.

```
grafana whoami [--edit]            grafana prom QUERY [--since 1h]
grafana logs LOGQL [--since 1h]    grafana dashboards [TEXT]
grafana alerts                     grafana rules [--all]
grafana api METHOD PATH [JSON]     (--json on all; --edit for the Editor token)
```

## Tokens are per role, not per service

| 1Password item | Kind | Grafana principal | Role | Used by |
|---|---|---|---|---|
| `op://homelab/grafana-api-readonly` | stack service account | `agent-readonly` (id 24) | Viewer | every `grafana` command, and hatch (`infra/hatch/upgrade.sh` reads it by reference) |
| `op://homelab/grafana-api-editor` | stack service account | `agent-editor` (id 25) | Editor | `grafana … --edit` |
| `op://homelab/infra-grafana-dashboards` | stack service account | `selfhosted-dashboards` (id 18) | Admin | `infra/grafana-dashboards/upgrade.sh` only |
| `infra/alloy`'s `alloy-grafana-cloud` secret | grafana.com access policy (`glc_`) | — | `logs:write` `metrics:write` | the alloy pods; cannot query or read anything |

The two `grafana-api-*` items are the ones an agent uses. A service that needs
Grafana takes the token for its role rather than its own account: hatch
switched from its own `hatch-readonly` (deleted 2026-12-30) to the Viewer
token. Consumers reference the role item rather than copying the token (hatch's
`upgrade.sh` does `op read` on it), so rotating one is: mint a new token,
edit the item's `credential`, redeploy hatch, delete the old token. Both were created on
2026-12-30 with the Admin token, have no expiry, and follow the
`truenas-api-{readonly,admin}` item shape: `credential`, `username`,
`hostname`, `roles`. The Viewer token is cached for 12 hours in tmpfs
(`$XDG_RUNTIME_DIR/grafana/`, 0600) and re-read once if Grafana refuses it; the
Editor token is read from 1Password on every use and never written anywhere.

The Admin token stays with `grafana-dashboards` because it can mint tokens and
rewrite datasources. To issue another role token, use it once by hand:
`POST /api/serviceaccounts {"name","role"}` then
`POST /api/serviceaccounts/<id>/tokens`, and store the key straight into a new
1Password item without printing it.

## What each role can do, measured

Probed against this stack on 2026-12-30 (probe objects deleted afterwards):

| | Viewer | Editor |
|---|---|---|
| query Prometheus / Loki (datasource proxy), list datasources | yes | yes |
| read dashboards, folders, alert rules and state, silences, annotations | yes | yes |
| create annotations | 403 | yes |
| create and expire silences | 403 | yes |
| create and update dashboards | 403 | yes |
| **delete** a dashboard, even one it created | 403 | **403** |
| write alert rules (provisioning API) and contact points | 403 | yes (auth passes) |
| datasources, users, service accounts, tokens | 403 | 403 |

`grafana-dashboards`' README says Editor cannot write provisioned alert rules.
On Grafana 13.4 it can: an empty `POST /api/v1/provisioning/alert-rules` returns
400 (validation), not 403. It still must not: every rule and contact point is
owned by `grafana-dashboards` and its next push overwrites an API edit.

## Datasources are pinned by UID

`grafanacloud-prom` and `grafanacloud-logs`, the same as hatch. The stack has
three Loki datasources and the same query against
`grafanacloud-usage-insights` returns HTTP 200 with zero streams, so the wrong
one fails silently.

## An empty result usually means alloy dropped it

Alloy ships an allow-list, not everything (see `infra/alloy/README.md`): for
example kube-state-metrics' `Running` pod phase is dropped, and only some
namespaces' logs are collected. `grafana api GET
/api/datasources/proxy/uid/grafanacloud-logs/loki/api/v1/label/namespace/values`
lists the namespaces that have logs. The workspace's own namespace is `claude`.

## Tests

`python3 -m unittest discover -s infra/grafana/tests -v` (offline; also in CI).
