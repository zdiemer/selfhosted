#!/usr/bin/env bash
# Apply the current chart to the running sms-gate release.
#
# The check that matters is not "pods are Running" but "the phone could reach
# it": so after the rollout this probes the device API through the public
# Cloudflare hostname. An unauthenticated device registration (POST
# /api/mobile/v1/device without the private token) must be refused by the
# SERVER (401) — that proves tunnel, Traefik route and app in one request.
# (GET on the same path is anonymous by design: it only echoes the caller's IP.) Anything else (a Cloudflare 404/530, a Traefik 404) means the phone
# will fail to register or check in, however healthy the pods look.

set -euo pipefail

RELEASE="${RELEASE:-sms-gate}"
NAMESPACE="${NAMESPACE:-infra}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"
# Secrets are resolved from 1Password into memory for the life of this run and
# never written to a disk. See scripts/lib/secret-values.sh.
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" || exit 1

K="kubectl -n ${NAMESPACE}"

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

python3 "${HERE}/../../infra/pod-security/namespace.py" ensure "$NAMESPACE"
echo "==> helm upgrade --install ${RELEASE} ${HERE} -n ${NAMESPACE}"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" \
  -f "$VALUES" -f <(sv_fd) --cleanup-on-fail

echo "==> Waiting for rollout"
$K rollout status "deployment/${RELEASE}-db" --timeout=300s
$K rollout status "deployment/${RELEASE}" --timeout=300s
$K rollout status "deployment/${RELEASE}-worker" --timeout=300s

echo "==> Pods"
$K get pods -l app.kubernetes.io/instance="${RELEASE}"

HOST="$($K get ingress "$RELEASE" -o jsonpath='{.spec.rules[0].host}' 2>/dev/null || true)"
if [[ -n "$HOST" ]] && command -v curl >/dev/null; then
  echo "==> Probing the device API at https://${HOST}/api/mobile/v1/device"
  # curl prints 000 itself when it cannot connect; `|| true` keeps set -e from
  # firing without appending a second 000 to it.
  CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -X POST \
          -H 'Content-Type: application/json' -d '{}' \
          "https://${HOST}/api/mobile/v1/device" || true)"
  case "$CODE" in
    401) echo "    ok (401 from the server: tunnel, route and app all answer)" ;;
    *)   echo "    !! got HTTP ${CODE}, expected 401. The phone cannot reach this server."
         echo "       Missing Cloudflare Public Hostname? See README.md (Cloudflare)."
         ;;
  esac
  # The send API must NOT be reachable from outside.
  CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://${HOST}/api/3rdparty/v1/messages" || true)"
  if [[ "$CODE" == "401" || "$CODE" == "200" ]]; then
    echo "    !! /api/3rdparty answered ${CODE} on the public host — it should not be routed at all"
    exit 1
  fi
fi
