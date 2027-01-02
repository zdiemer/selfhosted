#!/usr/bin/env bash
# Apply the chart. No secrets: the store sessions live in the browser profile on
# the PVC, put there by logging in once over noVNC (README.md).
#
# Extra arguments pass straight through to `helm upgrade`, e.g.
#   ./upgrade.sh --set extraEnv.DRYRUN=1

set -euo pipefail

RELEASE="${RELEASE:-free-games-claimer}"
NAMESPACE="${NAMESPACE:-games}"
HERE="$(cd "$(dirname "$0")" && pwd)"

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

echo "==> ntfy publisher Secret (copied from infra/ntfy-seed)"
NAMESPACE="$NAMESPACE" python3 "${HERE}/provision-ntfy-secret.py"

python3 "${HERE}/../../infra/pod-security/namespace.py" ensure "$NAMESPACE"
echo "==> helm upgrade --install ${RELEASE} ${HERE} -n ${NAMESPACE} $*"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" -f "${HERE}/values.yaml" "$@" --cleanup-on-fail

echo "==> CronJob"
kubectl -n "$NAMESPACE" get cronjob "$RELEASE"

HOST="$(helm get values "$RELEASE" -n "$NAMESPACE" --all -o json \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["ingress"]["host"])' 2>/dev/null || true)"
cat <<EOF

To run now (and to log in the first time):

    kubectl -n ${NAMESPACE} create job --from=cronjob/${RELEASE} fgc-manual-\$(date +%s)
    kubectl -n ${NAMESPACE} logs -f job/fgc-manual-...

When the log says "Waiting for you to login in the browser", open
    https://${HOST:-<ingress.host>}/?autoconnect=true
EOF
