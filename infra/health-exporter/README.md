# Health alert coverage

`./upgrade.sh` deploys a read-only exporter with permission to list K8up
Schedules and Backups. It resolves the NAS collector's read-only key from
1Password (`values.local.tpl.yaml`), so a bare `helm upgrade` refuses to render.
It checks ntfy availability and exports each expected namespace's age since its
last successful full backup. Failed runs do not reset that age. Expected
namespaces are explicit so deletion of a schedule cannot silently remove its
alert; update `backupNamespaces` alongside `infra/k8up/values.yaml` schedules.
One full repository policy per namespace is assumed, matching current K8up setup.
This checks successful backup completion, not restore integrity or NAS replication.

Alloy scrapes annotated dedicated port 9105 endpoints once per minute:

- This exporter, NAS part (#479): every five minutes, on its own thread, it
  logs in to TrueNAS with the nas-readonly key and exports `home_nas_*`: pool
  ONLINE and healthy, pool size and allocation, usable used and available,
  member disks and online disks per vdev, each disk's read/write/checksum
  errors, and counts of TrueNAS's active alerts by level. A failed poll keeps
  the last values and sets `home_nas_collection_success 0`;
  `home_nas_last_success_timestamp_seconds` is what the stale rule reads. The
  client is `infra/truenas/nas` itself (`scripts/nas.py` and
  `trust/truenas-api.crt` are symlinks), so an edit to the CLI changes the
  exporter too: `tests/test_nas.py` loads it as a module. Disks are counted
  per vdev rather than alerted per disk, because a pulled disk loses its device
  name in the topology. Egress to the NAS API is allowed in
  `infra/shared-isolation` (`infra-health-exporter-egress`).
- This exporter: ntfy health, backup age and collector success, and the expiry
  date of each credential in `credentialExpiries` (values, not secrets: the
  providers will not report these tokens' expiry to the token itself). An
  unparseable date exports as already expired. Update the date whenever the
  credential is replaced.
- SMS relay: oldest queued/sending message, failed messages updated in the last
  hour, and messages switched to SMS fallback created in the last hour. No phone
  numbers, keys, message bodies, or service labels are exposed.
- Arr sidecars: local authenticated `/api/v1/health` (Prowlarr) or
  `/api/v3/health` (Sonarr/Radarr). Keys are read from the existing read-only
  config volume, never copied into metrics or logs. Exported warning/error
  counts omit raw health messages.
- Messaging gateway: enabled transport connection states. WhatsApp uses live
  open/close events; Signal uses its local signal-cli socket connection. This
  does not prove upstream Signal connectivity, authorization policy correctness,
  or end-to-end message delivery. A missing exporter also alerts.

No metrics Service or public ingress is created for these listeners. The
workspace and relay allow Alloy ingress only on the dedicated monitoring port;
the workspace terminal remains inaccessible from Alloy.

## Routing and thresholds

Rules live in `infra/grafana-dashboards/alerts/rules.json`:

| Condition | Threshold/pending | Destination |
|---|---|---|
| Notification degradation | ntfy down, queue older than 10m, recent failure/fallback; 5m pending | ntfy/SMS |
| ntfy explicitly unhealthy | 5m | Grafana Cloud email only |
| Missing health exporter | 10m | ntfy/SMS |
| Weekly backup stale | 9 days; 15m pending | ntfy/SMS |
| Backup status collection unavailable | 10m | ntfy/SMS |
| Deployment/StatefulSet replicas missing | 10m | ntfy/SMS |
| DaemonSet coverage missing | 15m | ntfy/SMS |
| Startup failure / CrashLoop | 10m | ntfy/SMS |
| Recurring OOM | observed restart count delta >1 in 30m, last exit OOMKilled; 2m pending | ntfy/SMS |
| Messaging transport disconnected | 5m | ntfy/SMS |
| Arr health warning | 1h | ntfy/SMS |
| Arr health error | 15m | ntfy/SMS |
| Provider credential expiring (`sh-credential-expiring`) | under 14 days, per credential; 1h pending, 24h repeat | ntfy/SMS |

Existing four-hour repeat and recovery notifications apply. Only the dedicated
ntfy-unreachable rule uses email, after five minutes of explicit unhealthy checks.
Missing telemetry alone never triggers email. Other delivery failures use ntfy/SMS. Historical
failed messages outside the one-hour window do not page indefinitely. OOM is a
correlation of restart count with last exit reason, not an exact OOM event count.

## Validation

Run `python3 -m unittest discover -s infra/health-exporter/tests -v`,
`python3 infra/grafana-dashboards/tests/test_notification_policy.py`, and
`scripts/ci-lint-dashboards.sh`. Live metrics were verified in Grafana Cloud.

### Activation record, 2026-10-19

All 26 Grafana rules evaluated with health `ok`; all new metric families arrived
in Grafana Cloud. Relay tests passed (51), gateway tests passed (172), and both
repository CI runs passed. The email-only contact point accepted its test.
Sonarr reported Internet Archive and Uindex indexer warnings during validation;
the alert reports these existing conditions rather than suppressing them.

The gateway was updated in place because the operational session lives in the
same workspace pod. Helm was upgraded while the Deployment was paused, and its
owning ReplicaSet template was reconciled to the verified image/metrics changes
before resuming. The live messaging Secret matched the running environment; only
its historical checksum differed. Deployment rollout status passed, both
transports reported connected, and the Deployment was left unpaused. Current
pod port metadata still predates the metrics port; Alloy selects the gateway
container explicitly, so scraping works now and after normal pod recreation.
Future Helm changes retain their normal Recreate behavior.
