#!/usr/bin/env bash
# Apply the current chart + values.local.yaml to the running RomM release.
#
# Flow:
#   1. helm upgrade (Recreate strategy — single RWO data PVC means
#      we can never have two pods up at once)
#   2. Wait for rollout
#   3. Print pod status

set -euo pipefail

RELEASE="${RELEASE:-romm}"
NAMESPACE="${NAMESPACE:-games}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"
# The secrets are resolved from 1Password into memory for the life of this run
# and never written to a disk. Each helm call spells out its own `-f <(sv_fd)`
# rather than carrying it in VALUE_ARGS: that fd is a pipe, readable once, so a
# shared one would hand the second reader an empty values file. See
# scripts/lib/secret-values.sh.
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" || exit 1

VALUE_ARGS=(-f "$VALUES")

K="kubectl -n ${NAMESPACE}"

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

python3 "${HERE}/../../infra/pod-security/namespace.py" ensure "$NAMESPACE"
echo "==> helm upgrade ${RELEASE} ${HERE} -n ${NAMESPACE}"
helm upgrade "$RELEASE" "$HERE" -n "$NAMESPACE" "${VALUE_ARGS[@]}" -f <(sv_fd) --cleanup-on-fail

echo "==> Waiting for ${RELEASE} rollout"
$K rollout status "deployment/${RELEASE}" --timeout=2700s
if $K get "deployment/${RELEASE}-webstation" >/dev/null 2>&1; then
  $K rollout status "deployment/${RELEASE}-webstation" --timeout=2700s
fi

echo "==> Pods"
$K get pods -l app.kubernetes.io/instance="${RELEASE}"
