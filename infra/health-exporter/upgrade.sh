#!/usr/bin/env bash
# Apply the current chart to the running health-exporter release.
#
# The NAS collector's read-only key (#479) is resolved from 1Password into
# memory for the life of this run and never written to a disk; see
# scripts/lib/secret-values.sh.
set -euo pipefail

RELEASE="${RELEASE:-health-exporter}"
NAMESPACE="${NAMESPACE:-infra}"
HERE="$(cd "$(dirname "$0")" && pwd)"
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" || exit 1

if ! sv_has; then
  echo "no NAS key resolved from 1Password; the pool and disk alerts need it."
  echo "  check with:  secrets check infra/health-exporter"
  exit 1
fi

python3 "${HERE}/../../infra/pod-security/namespace.py" ensure "$NAMESPACE"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" \
  -f "${HERE}/values.yaml" -f <(sv_fd) --wait --timeout 3m
kubectl -n "$NAMESPACE" rollout status deploy/health-exporter --timeout=2m
