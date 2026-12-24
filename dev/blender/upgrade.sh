#!/usr/bin/env bash
# Apply the chart to the blender release, then prove a job works end to end.
#
# Running jobs are not disturbed: they are Jobs created by blender-run, not
# children of anything this chart templates. The files pod restarts on an image
# bump, so an upload or fetch in flight at that moment fails and must be rerun.
#
# SKIP_SELFTEST=1 skips the end-to-end render (it takes a minute or two).
set -euo pipefail

RELEASE="${RELEASE:-blender}"
NAMESPACE="${NAMESPACE:-blender}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"

# No secrets (see values.local.yaml.example); sourced for the shared shape.
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" || exit 1

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

echo "==> Pre-flight"
STORAGE_CLASS="$(awk '/^  storageClass:/{print $2; exit}' "$VALUES")"
kubectl get storageclass "$STORAGE_CLASS" >/dev/null 2>&1 || {
  echo "FAIL: storage class ${STORAGE_CLASS} does not exist (work.storageClass)"; exit 1; }
echo "    work volume class: ${STORAGE_CLASS}"

if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  kubectl create namespace "$NAMESPACE"
  # infra/pod-security/policy.json lists this namespace as restricted, but its
  # apply.py labels existing namespaces only. Label it now rather than leave it
  # at the cluster default until someone reruns that.
  kubectl label namespace "$NAMESPACE" \
    pod-security.kubernetes.io/enforce=restricted \
    pod-security.kubernetes.io/enforce-version=v1.35 \
    pod-security.kubernetes.io/warn=restricted \
    pod-security.kubernetes.io/warn-version=v1.35 \
    pod-security.kubernetes.io/audit=restricted \
    pod-security.kubernetes.io/audit-version=v1.35
fi

echo "==> helm upgrade --install ${RELEASE} ${HERE} -n ${NAMESPACE}"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" -f "$VALUES" -f <(sv_fd) --cleanup-on-fail

echo "==> Rollout"
kubectl -n "$NAMESPACE" rollout status "deployment/${RELEASE}-files" --timeout=300s

GPUS="$(kubectl get nodes -o jsonpath='{range .items[*]}{.status.allocatable.nvidia\.com/gpu}{"\n"}{end}' | grep -c '[1-9]' || true)"
echo "    nodes advertising nvidia.com/gpu: ${GPUS:-0} (blender-run --gpu needs >= 1; README \"GPU\")"

if [[ "${SKIP_SELFTEST:-0}" != "1" ]]; then
  echo "==> Self-test (Cycles + EEVEE render, network isolation)"
  "${HERE}/blender-run" selftest
fi
echo "==> Done"
