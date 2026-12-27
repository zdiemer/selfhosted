# dev/idle-scaler

Scales on-demand environments to zero once nobody has used them for a while.
The first target is `talaria-dev`, the Tilt environment behind
`dev.talaria.deals`, which reserved 22.5Gi of memory and 4.9 CPU while sitting
untouched for days (measured 2026-12-25).

## What counts as idle

A CronJob runs every 15 minutes. For each target it records:

- **HTTP traffic**: the summed `traefik_service_requests_total` for Traefik
  services named `<traefikServicePrefix>*`, scraped from each Traefik pod's
  metrics entrypoint (`:9100`). Pod IPs come from the `traefik` Service's
  EndpointSlices, so the job needs no access to pods in kube-system. A Traefik
  restart resets the counters, and the fingerprint includes each pod IP, so a
  restart reads as activity. If no Traefik pod answers, the run judges nothing.
- **Deploys**: the newest pod start time in the namespace, so a `tilt up` or a
  manual restart resets the clock.

When neither has changed for `idleHours` (12 for talaria-dev), every Deployment
and StatefulSet with replicas above zero is annotated
`idle-scaler.zachd.dev/replicas=<n>` and scaled to 0. Workloads owned by a KEDA
ScaledObject (talaria-dev's five Celery workers) are not scaled directly, since
KEDA would undo it: their ScaledObject gets `autoscaling.keda.sh/paused-replicas: "0"`
plus an `idle-scaler.zachd.dev/paused` marker instead. CronJobs are suspended
and marked `idle-scaler.zachd.dev/suspended`, and any Job they have running is
deleted: talaria-dev's `db-refresh` and `es-reindex` otherwise kept firing and
hung for days on an init container waiting for the sleeping Postgres
(2026-12-27). A namespace that is already at zero still gets its CronJobs
suspended on the next run. PVCs stay; Postgres and
Elasticsearch come back with their data. Nothing else in the namespace changes.
State lives in the `idle-scaler-state` ConfigMap.

## Waking it

- `tilt up` from the talaria checkout. Applying the manifests resets replicas;
  the next run (within 15 minutes) sees the workloads back and lifts the KEDA
  pauses and CronJob suspensions it placed, so the workers and schedules follow.
- `dev/idle-scaler/wake.sh talaria-dev` restores the recorded counts without
  Tilt.

While asleep, `dev.talaria.deals` answers 503. There is no wake-on-visit: KEDA's
HTTP add-on could do that, but it needs Traefik to allow cross-namespace
service references for every Ingress in the cluster. That trade was declined
on 2026-12-25.

## Operating

```bash
./upgrade.sh                                     # install / update
kubectl -n idle-scaler create job --from=cronjob/idle-scaler idle-check-$(date +%s)
kubectl -n idle-scaler logs job/<name>           # one line per target
kubectl -n idle-scaler patch cronjob idle-scaler -p '{"spec":{"suspend":true}}'   # keep everything awake
```

A dry run reports without scaling or writing state: create a Job from the
CronJob and set `DRY_RUN=1` on its container.

To add a target, append to `targets` in `values.yaml`. Its RBAC (list pods;
get/patch/scale Deployments and StatefulSets; get/patch ScaledObjects and
CronJobs; delete Jobs) is created in that namespace only.
