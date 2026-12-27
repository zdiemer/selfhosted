#!/usr/bin/env bash
# Restore a namespace the idle scaler put to sleep: every Deployment and
# StatefulSet it annotated goes back to its recorded replica count.
#   dev/idle-scaler/wake.sh talaria-dev
# `tilt up` does the same thing for a Tilt environment, since applying the
# manifests resets replicas.
set -euo pipefail
NS="${1:?usage: wake.sh <namespace>}"
KEY='idle-scaler\.zachd\.dev/replicas'
kubectl -n "$NS" get deployments,statefulsets \
  -o jsonpath="{range .items[*]}{.kind} {.metadata.name} {.spec.replicas} {.metadata.annotations.$KEY}{\"\n\"}{end}" |
while read -r kind name replicas saved; do
  [[ -n "${saved:-}" && "$replicas" == 0 ]] || continue
  ref="${kind,,}/$name"
  kubectl -n "$NS" scale "$ref" --replicas="$saved"
done
# KEDA-managed workers were paused through their ScaledObjects.
kubectl -n "$NS" get scaledobjects.keda.sh \
  -o jsonpath='{range .items[*]}{.metadata.name} {.metadata.annotations.idle-scaler\.zachd\.dev/paused}{"\n"}{end}' 2>/dev/null |
while read -r so paused; do
  [[ "${paused:-}" == true ]] || continue
  kubectl -n "$NS" annotate "scaledobject.keda.sh/$so" autoscaling.keda.sh/paused-replicas- idle-scaler.zachd.dev/paused-
done
# CronJobs were suspended so they would not fire into a sleeping namespace.
kubectl -n "$NS" get cronjobs \
  -o jsonpath='{range .items[*]}{.metadata.name} {.metadata.annotations.idle-scaler\.zachd\.dev/suspended}{"\n"}{end}' |
while read -r cj suspended; do
  [[ "${suspended:-}" == true ]] || continue
  kubectl -n "$NS" patch "cronjob/$cj" --type merge -p '{"spec":{"suspend":false}}'
  kubectl -n "$NS" annotate "cronjob/$cj" idle-scaler.zachd.dev/suspended-
done
kubectl -n "$NS" get pods
