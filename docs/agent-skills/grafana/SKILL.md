---
name: grafana
description: Query and change the homelab's Grafana Cloud stack (maroonmulberry1632.grafana.net) with the `grafana` CLI — PromQL metrics, Loki logs, firing alerts, alert rules, dashboards, silences, annotations, or any Grafana HTTP API call. Use whenever a task involves Grafana, Prometheus, Loki, metrics, logs history, "what's firing", alert state, dashboards, or a Grafana token. You already have read AND write access; do not ask the owner for a token or tell them to look in the UI.
---

# Grafana on this pod

You have two Grafana service-account tokens in 1Password, and the `grafana` CLI
reads them for you. Never ask the owner for a token, never paste one into a
command line, and never say "I can't access Grafana".

| Role | 1Password item | How |
|---|---|---|
| Viewer (read everything, query every datasource) | `op://homelab/grafana-api-readonly` | default |
| Editor (annotations, silences, dashboards, alert rules) | `op://homelab/grafana-api-editor` | add `--edit` |

`grafana` runs `op-session.sh ensure` itself, so no `op signin` step is needed.
If it is not on PATH (workspace image before v62), use
`~/code/selfhosted/infra/grafana/grafana`.

## Reading

```bash
grafana alerts                                   # what is firing now, with namespace/app/pod
grafana rules [--all]                            # rule state (firing / pending / all)
grafana prom 'up == 0'                           # instant PromQL
grafana prom 'sum by (instance) (rate(node_cpu_seconds_total{mode!="idle"}[5m]))' --since 6h
grafana logs '{namespace="claude"} |= "error"' --since 30m --limit 50
grafana dashboards nodes                         # search by title, with URLs to hand the owner
grafana api GET /api/search?query=talaria        # anything else, raw JSON
```

Add `--json` to any command for the raw API response. Datasources are pinned
(`grafanacloud-prom`, `grafanacloud-logs`); don't pick one by type, because
the stack has three Loki datasources and the wrong one returns 200 with nothing.

An empty result usually means alloy does not ship that series or namespace,
not that nothing happened. Check `infra/alloy/README.md` (its keep-lists) before
concluding. Loki namespaces with logs:
`grafana api GET /api/datasources/proxy/uid/grafanacloud-logs/loki/api/v1/label/namespace/values`.

## Writing

Non-GET calls are refused without `--edit`, before any request is made.

```bash
grafana api POST /api/annotations '{"text":"deployed talaria 1.4.2","tags":["deploy","talaria"]}' --edit
# the body is a JSON argument, or "-" to read it from stdin
echo '{"matchers":[{"name":"alertname","value":"Job failed","isRegex":false,"isEqual":true}],
  "startsAt":"2026-12-30T20:00:00Z","endsAt":"2026-12-30T22:00:00Z",
  "createdBy":"agent","comment":"why, and who asked"}' \
  | grafana api POST /api/alertmanager/grafana/api/v2/silences - --edit
```

Where a write belongs:

- **Dashboards and alert rules that should last** go in
  `~/code/selfhosted/infra/grafana-dashboards` (JSON in the repo) and ship with
  its `./upgrade.sh`, which uses the Admin token. An API edit to a provisioned
  dashboard, rule or contact point is silently overwritten by the next push.
  The Editor token *can* write rules and contact points; don't.
- **Annotations** (deploys, incidents, maintenance windows): fine with `--edit`.
- **Silences**: only for something you are actively working on or the owner
  asked for. Match one alert narrowly, keep it short (hours, not days), and say
  why in `comment`. Tell the owner you set it.
- **Scratch dashboards** you create via the API: Editor cannot delete
  dashboards (403, even its own). Avoid making throwaway ones; if you must, say
  so and name them `zz scratch …` so the owner can remove them.
- Datasources, users, service accounts and tokens: neither token can. Needing
  that is a question for the owner, not a reason to fetch the Admin token.

## Which token is which, all of them

`grafana whoami [--edit]` prints the principal, role and the core actions it may
write. The full map (agents, hatch, alloy, grafana-dashboards) and the measured
permission table are in `~/code/selfhosted/infra/grafana/README.md`.
