#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
CHART="${ROR2_CHART:-${HOME}/Code/ror2-unofficial-dedicated-server-docker/charts/ror2-server}"

python3 "${HERE}/../../infra/pod-security/namespace.py" ensure games
helm upgrade --install ror2 "$CHART" -n games \
  -f "$HERE/values.yaml" --cleanup-on-fail
kubectl -n games rollout status deployment/ror2-ror2 --timeout=600s
kubectl -n games get service ror2-ror2
