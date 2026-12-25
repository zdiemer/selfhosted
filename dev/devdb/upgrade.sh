#!/usr/bin/env bash
# Apply the chart to the devdb release, then prove each engine starts.
#
# Running databases are not disturbed: they are objects dev-db created, not
# children of anything this chart templates.
#
# SKIP_SELFTEST=1 skips the end-to-end check (about a minute).
set -euo pipefail

RELEASE="${RELEASE:-devdb}"
NAMESPACE="${NAMESPACE:-devdb}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"

# No secrets (see values.local.yaml.example); sourced for the shared shape.
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" || exit 1

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  kubectl create namespace "$NAMESPACE"
  # infra/pod-security/policy.json lists this namespace as restricted, but its
  # apply.py labels existing namespaces only.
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

if [[ "${SKIP_SELFTEST:-0}" != "1" ]]; then
  echo "==> Self-test: each engine starts, answers, and is deleted"
  CLI="${HERE}/dev-db"
  ok=1
  for engine in postgres mariadb redis; do
    name="selftest-${engine}"
    "$CLI" up "$engine" --name "$name" --ttl 30m --replace >/dev/null || { ok=0; continue; }
    case "$engine" in
      postgres) out="$("$CLI" shell "$name" -- -tAc 'select 40 + 2')" ;;
      mariadb)  out="$("$CLI" shell "$name" -- -N -e 'select 40 + 2')" ;;
      redis)    out="$("$CLI" shell "$name" -- incrby n 42)" ;;
    esac
    if [[ "$(echo "$out" | tr -d '[:space:]')" == 42 ]]; then
      echo "    ${engine}: ok"
    else
      echo "    ${engine}: FAILED (got: ${out})"; ok=0
    fi
    "$CLI" rm "$name" >/dev/null
  done
  [[ "$ok" == 1 ]] || { echo "FAIL: self-test"; exit 1; }
fi
echo "==> Done"
