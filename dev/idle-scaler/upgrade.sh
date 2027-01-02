#!/usr/bin/env bash
# Install or update the idle scaler. Safe to re-run; it changes nothing in the
# target namespaces until a target has been idle for its idleHours.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "${HERE}/../../infra/pod-security/namespace.py" ensure idle-scaler
helm upgrade --install idle-scaler "$HERE" -n idle-scaler \
  -f "$HERE/values.yaml" --cleanup-on-fail
kubectl -n idle-scaler get cronjob idle-scaler
