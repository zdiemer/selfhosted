#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
RELEASE=${RELEASE:-terraria}
NAMESPACE=${NAMESPACE:-games}
if [[ ${1:-} == --build ]]; then "$HERE/build.sh"; fi
helm lint "$HERE"
python3 "${HERE}/../../infra/pod-security/namespace.py" ensure "$NAMESPACE"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" \
  -f "$HERE/values.yaml" --wait --timeout 35m --cleanup-on-fail
kubectl -n "$NAMESPACE" get pods -l "app.kubernetes.io/instance=$RELEASE"
kubectl -n "$NAMESPACE" rollout status "deployment/$RELEASE" --timeout=35m
# tModLoader can listen successfully after falling back to vanilla.
kubectl -n "$NAMESPACE" logs "deployment/$RELEASE" -c server --tail=-1 |
  python3 "$HERE/check-startup.py"
