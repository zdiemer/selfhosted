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
kubectl -n "$NS" get pods
