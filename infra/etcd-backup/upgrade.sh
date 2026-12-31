#!/usr/bin/env bash
# Install or update the etcd snapshot copy (#356), then prove it: run every
# server's CronJob once and check that its newest snapshot reached the NAS.
#
# No secrets: the copy needs none, and the restore keys (server token,
# encryption-config.json) are kept in 1Password by ./vault-keys.py, not here.

set -euo pipefail

RELEASE="${RELEASE:-etcd-backup}"
NAMESPACE="${NAMESPACE:-etcd-backup}"
HERE="$(cd "$(dirname "$0")" && pwd)"
K="kubectl -n ${NAMESPACE}"

for c in helm kubectl python3; do command -v "$c" >/dev/null || { echo "$c required"; exit 1; }; done

python3 "${HERE}/tests/test_copy.py" >/dev/null

if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  kubectl create namespace "$NAMESPACE"
  # Label it before any pod exists (infra/pod-security/README.md).
  python3 "${HERE}/../pod-security/apply.py" --apply
fi

echo "==> helm upgrade --install ${RELEASE} -n ${NAMESPACE}"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" -f "${HERE}/values.yaml" --cleanup-on-fail

# truenas-nfs reclaims with Delete. The PVC is helm-kept already; this makes
# deleting the PVC by hand keep the dataset too.
for _ in $(seq 30); do
  PV="$($K get pvc etcd-snapshots -o jsonpath='{.spec.volumeName}')"
  [[ -n "$PV" ]] && break
  sleep 2
done
[[ -n "$PV" ]] || { echo "FAIL: PVC etcd-snapshots did not bind"; exit 1; }
kubectl patch pv "$PV" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}' >/dev/null
echo "    ${PV}: $(kubectl get pv "$PV" -o jsonpath='{.spec.persistentVolumeReclaimPolicy}')"

echo "==> Test run on every server"
STAMP="$(date +%s)"
JOBS=()
for CJ in $($K get cronjob -l app.kubernetes.io/name=etcd-backup -o name); do
  J="${CJ#cronjob.batch/}-verify-${STAMP}"
  $K create job "$J" --from="$CJ" >/dev/null
  JOBS+=("$J")
done
SUMMARY='import json, sys
s = json.load(sys.stdin)
age = (s["newest_source_age_s"] or 0) // 3600
print("    %s: newest %s (%dh old), copied %d, holding %d" % (
    s["node"], s["newest_source"], age, len(s["copied"]), len(s["held"])))'
# Complete or Failed, whichever comes first (kubectl wait takes only one).
finished() {
  local j="$1" state
  for _ in $(seq 180); do
    state="$($K get job "$j" -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type} {end}')"
    case "$state" in *Complete*) return 0 ;; *Failed*) return 1 ;; esac
    sleep 5
  done
  return 1
}
FAIL=0
for J in "${JOBS[@]}"; do
  if finished "$J"; then
    $K logs "job/${J}" | tail -1 | python3 -c "$SUMMARY"
    $K delete job "$J" >/dev/null
  else
    echo "    FAIL ${J}:"; $K logs "job/${J}" --tail=20 || true; FAIL=1
  fi
done
[[ "$FAIL" == 0 ]] || exit 1

echo "==> Restore keys in 1Password"
python3 "${HERE}/vault-keys.py" check || echo "    (run ./vault-keys.py backup with a 1Password session; see README)"
