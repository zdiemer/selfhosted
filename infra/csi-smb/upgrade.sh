#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# renovate: datasource=helm depName=csi-driver-smb registryUrl=https://raw.githubusercontent.com/kubernetes-csi/csi-driver-smb/master/charts
CHART_VERSION="${CHART_VERSION:-1.20.4}"
helm repo add csi-driver-smb https://raw.githubusercontent.com/kubernetes-csi/csi-driver-smb/master/charts --force-update >/dev/null
helm repo update csi-driver-smb >/dev/null
# helm 4 takes a post-renderer plugin name, not a path; this works on 3 and 4.
PR_ARGS="$(python3 "${HERE}/../../scripts/lib/helm_post_renderer.py" "${HERE}/post-render.py")" || exit 1
eval "$PR_ARGS"
helm upgrade --install csi-driver-smb csi-driver-smb/csi-driver-smb \
  --version "$CHART_VERSION" -n kube-system -f "$HERE/values.yaml" \
  "${HELM_POST_RENDER_ARGS[@]}"
kubectl -n kube-system rollout status deployment/csi-smb-controller --timeout=300s
kubectl -n kube-system rollout status daemonset/csi-smb-node --timeout=600s
