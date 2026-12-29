# Notification routing

ntfy is primary; SMS is selected only when ntfy publication fails. Grafana Cloud
email is reserved for an explicit unhealthy ntfy check lasting five minutes.
Critical severity and missing telemetry alone do not trigger email.

## What pages

A push means something is down or about to break and will not fix itself.
Since 2026-12-02 that is the whole policy; before it, the phone got several
alerts a day, almost all routine.

| Pages | Stays quiet (dashboard, task log or journal) |
|---|---|
| Node down 10 min; public hostname down 10 min; tunnel down; whole-cluster telemetry gone | Pod, Deployment, StatefulSet, DaemonSet and CronJob churn; OOMs; failed Jobs; 5xx |
| Disk, volume or Postgres SSD filling; weekly backup overdue; secrets backup failed | Messaging gateway, notification-path and metrics-pipeline health; Arr |
| TLS, Tailscale key, provider API token and Claude token deadlines; NVMe overheating | CrowdSec bans of known scanner scenarios (the ban is the response) |
| SMS handset down 15 min (Talaria customer SMS depends on it) | secrets-check, submodules-sync and versions-report failures |
| Talaria: three or more sources failing at once, or queued work with no worker | Single-source Talaria failures, queue backlogs; recoveries arrive silent (below) |

Grafana's list lives in `infra/grafana-dashboards/notification_policy.py`
(`PAGE`); a rule not on it is quiet. The host timers' list is `PAGE_UNITS` in
`scripts/notify-failure.sh`. Talaria's is in its `scraper_failure_alerts.py`.

## Topics and owners

Subscribe on `https://ntfy.zachd.duckdns.org`.

| Source | Topic | Delivery owner |
|---|---|---|
| Secrets backup failures (other timers: journal only) | `alerts` | Local sender and relay |
| CrowdSec remediation for scenarios not on the routine list | `security` | Aggregate for five minutes or 20 alerts; routine scanners stay silent |
| Talaria fleet outage or lost queue consumers | `talaria` | Talaria monitor; one message per incident, four-hour reminders |
| Talaria customer listings and verification | SMS only | SMS relay; no ntfy route |
| SMS handset outage | `alerts` | `cluster-status-sms-monitor` CronJob; 15-minute debounce, daily reminders, silent recovery |
| Node outage (ten minutes, per node, including cordoned nodes) | `alerts` | Grafana `sh-node-notready`; replaces Talaria SMS task |
| Grafana rules on the `PAGE` list | `alerts` | `ntfy-primary` webhook to relay; every other rule is dashboard-only |
| free-games-claimer: a store failed, or is waiting for a login (owner asked, 2026-12-29: claims expire) | `alerts` | The CronJob's own wrapper, as the `alerts` publisher; one push per event, no recovery |
| Claude workspace login expiry (refresh token, seven-day window) | `alerts` | `claude-workspace-token-expiry` CronJob; daily, stateless, silent outside the window |
| Provider API token expiry (DigitalOcean, Tailscale; 14-day window) | `alerts` | Grafana `sh-credential-expiring` on `home_credential_expiry_timestamp_seconds` from `infra/health-exporter` `credentialExpiries`; daily repeat |
| whatnow.gg production errors (deduplicated in the app) | `whatnowgg` | The whatnow app on its droplet, via `notify.diemer.codes/whatnowgg` with the scoped `whatnowgg` user |
| ntfy explicitly unavailable for five minutes | Email | Grafana Cloud `notification-path-email` |

All Talaria listing notifications, verification codes, and admin messages retain
SMS behavior. Routine downloads do not notify. See
[health alert coverage](../infra/health-exporter/README.md) for workload, backup,
connection, and delivery checks.

The relay stores one message and its selected transport. Acknowledged ntfy
publishes become `published`; SMS is selected after publication fails. Once
selected, SMS retries do not retry ntfy too. HTTP 202 means queued, and
`published` means ntfy accepted the message, not that a phone received it.
A lost response or crash between acceptance and commit can still duplicate a
notification. SMS fallback requires a reachable handset; see
[SMS recovery](sms-gateway-recovery.md).

## Public webhook

The existing home Cloudflare Tunnel exposes this route:

| Setting | Value |
|---|---|
| Hostname / HTTP Host Header | `notify.diemer.codes` |
| Origin | `https://traefik.kube-system.svc.cluster.local:443` |
| No TLS Verify | On, matching the tunnel-origin TLS setup |
| Interactive Access login | None; the webhook requires a dedicated bearer credential |

Route through Traefik. It exposes two things:

- `/api/v1/grafana` to sms-relay, with a 64 KiB body limit and rate limit of
  30 requests/minute, burst 10. The app accepts POST only and checks the
  dedicated credential.
- `/whatnowgg` (Exact) to ntfy, from `infra/ntfy`'s `publicPublish`, with a
  16 KiB body limit and 10 requests/minute, burst 5. The only credential that
  can publish there is the `whatnowgg` user, write-only on that one topic.

This hostname does not expose the SMS API or ntfy subscriptions. Keep ntfy's
private hostname separate.

The tunnel hostname normally creates its DNS record; if managing DNS separately,
point the proxied record to the existing tunnel UUID target. No webhook credential
belongs in Cloudflare configuration.

## Provisioning

The Grafana contact point uses `https://notify.diemer.codes/api/v1/grafana`.
Its credential comes from `op://homelab/infra-sms-relay/values.local.yaml`.

```sh
infra/grafana-dashboards/configure-notifications.sh --activate
```

Activation checks the public route with an authenticated invalid payload and
requires the application's 400 response without queuing a message. It uses
Grafana's User-Agent because Cloudflare can reject Python's default User-Agent.
It then enables the owned rules and records notification activation in
`infra/grafana-dashboards/notifications.json`; commit that configuration change.
Dashboard upgrades preserve the routing.

The SMS handset rule remains non-notifying because its local monitor owns
delivery. The generic probe rule excludes `sms-gateway` to avoid duplicate alerts.

## Grouping and email fallback

Grafana waits 30 seconds for grouping, groups changes for five minutes, repeats
ongoing incidents every 24 hours, and sends a recovery for every paging rule at
a priority that never buzzes (see the relay paragraph below). The dedicated
ntfy-unavailable email receiver retains recovery messages. Related
instances group by rule rather than pod. Rules not on the `PAGE` list evaluate
in Grafana but use the non-notifying `unwired` receiver. Arr alert identities
use cluster, namespace, and app; changing check names or exporter pods cannot
create a new incident. Bounded check identifiers remain in the source metrics
for diagnosis. Delivery checks aggregate into one incident per cluster, so
changing failure types do not create new alert instances. A failed
delivery aging out of the one-hour metric window does not prove the gateway is
healthy; the independent handset monitor tracks connectivity. It waits 15 minutes
before notifying, reminds daily, and requires 15 minutes of sampled health before
silently rearming. Brief reconnects preserve the existing incident cooldown.

CrowdSec also bans path-traversal probing, CVE probing, backdoor/webshell path
scans, and generic HTTP 403 brute-force scans silently, alongside the existing routine scanner list. Other
scenarios still notify. `infra/crowdsec/values.yaml` owns the list, applied after
vault overrides by the post-renderer; enforcement decisions are unchanged.

The relay sends one notification per Grafana group, with order-independent
idempotency, titled `Firing: <rule>` / `Resolved: <rule>` (`(+N more)` for a
group) and linking to the rule in Grafana. Grafana webhook contact points send
resolved messages (`send_resolved: true` in `notifications.json`). From
2026-11-02 to 2026-12-24 they were off, which left a page like "Node not Ready"
with no word that the node came back; the relay now sends recoveries at ntfy
priority 2 (critical) or 1 (warning), which make no sound or vibration, so the
"never buzz on recovery" rule holds. A `DatasourceNoData` or `DatasourceError`
is named by its rule and reads `Stopped reporting` at priority 3 instead of
repeating the rule's summary: on 2026-12-24 node-3's exporter went down with
it, and the SSD rule's no-data alert reported "less than 20% free space" for a
disk 41% full. Mixed groups retain the highest member priority. Priority
is persisted with queued messages and survives retries. Phone notification
settings can override how priorities are presented.

Talaria queue recovery requires fifteen continuously observed healthy minutes.
Firing cooldowns survive recovery, and reminders occur at most every four hours.
Routine OfferUp queue waits use low priority. Expired work and repeatedly missing
responding consumers use high priority with a separate escalation cooldown.
An unavailable consumer-inspection response is unknown, not proof of no consumers.
Existing stale-source checks and critical Grafana thresholds remain unchanged. It sees
the relay's queue acknowledgement, not eventual ntfy delivery.

Only `sh-ntfy-unreachable` uses `notification-path-email`. Missing metrics or a
query error are not evidence of ntfy failure. It sends one notification-path
outage email directing the owner to the firing alerts. The destination is the
sole Grafana administrator; provisioning rejects zero or multiple candidates.
Grafana Cloud handles SMTP; no public Grafana route or home SMTP service is needed.

A total home cluster outage can also remove ntfy and SMS delivery. Missing
telemetry alone deliberately does not activate email. Extending this coverage
requires an independent ntfy reachability probe that respects the same policy.

## Validation

Run the [relay tests](../infra/sms-relay/README.md) and notification policy tests
in [Grafana configuration](../infra/grafana-dashboards/README.md). Verify the public
route rejects unauthenticated requests and an authenticated malformed payload
returns 400 without a queued notification. Use explicitly authorized test
notifications to check delivery and fallback; distinguish provider acceptance
from actual receipt.
