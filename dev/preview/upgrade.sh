#!/usr/bin/env bash
# Apply the chart to the preview release, then prove a preview serves and that
# its public URL is behind Authelia.
#
# Running previews are not disturbed: they are objects `preview` created, not
# children of anything this chart templates.
#
# SKIP_SELFTEST=1 skips the end-to-end check (about 30 seconds).
set -euo pipefail

RELEASE="${RELEASE:-preview}"
NAMESPACE="${NAMESPACE:-preview}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"

# No secrets (see values.local.yaml.example); sourced for the shared shape.
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" || exit 1

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

# Baseline, the cluster default, so no labels: previews run whatever image a
# repo builds, and many of those start as root (README "Pod security").
kubectl get namespace "$NAMESPACE" >/dev/null 2>&1 || kubectl create namespace "$NAMESPACE"

echo "==> helm upgrade --install ${RELEASE} ${HERE} -n ${NAMESPACE}"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" -f "$VALUES" -f <(sv_fd) --cleanup-on-fail

if [[ "${SKIP_SELFTEST:-0}" != "1" ]]; then
  echo "==> Self-test: a preview serves, and its public URL asks for a login"
  IMAGE="$(awk '/^selftest:/{f=1} f && /^  image:/{print $2; exit}' "$VALUES")"
  PORT="$(awk '/^selftest:/{f=1} f && /^  port:/{print $2; exit}' "$VALUES")"
  URL="$("${HERE}/preview" up --name selftest --image "$IMAGE" --port "$PORT" --ttl 30m)"
  # Unauthenticated, through Traefik, exactly as a browser would arrive.
  read -r code location < <(curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' --max-time 15 "$URL" || true)
  "${HERE}/preview" rm selftest --keep-image >/dev/null
  case "$code" in
    302|303|401)
      echo "    ${URL} → ${code} ${location} (gated: ok)" ;;
    *)
      echo "FAIL: ${URL} answered ${code:-nothing} without a login (want a redirect to Authelia)"; exit 1 ;;
  esac
fi
echo "==> Done"
