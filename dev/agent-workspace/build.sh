#!/usr/bin/env bash
# Build the claude-workspace image and push it to the in-cluster registry (infra/registry). We ship via
# the in-cluster registry (infra/registry) rather than side-loading into containerd — a side-loaded image with pullPolicy: Never
# gets reclaimed by kubelet image GC while the pod is down and can never be
# pulled back (see minecraft/claude-bridge/build.sh for the war story).
#
# Re-run whenever you edit the Dockerfile, then run upgrade.sh (the static
# tag + pullPolicy: Always means a pod restart picks up the new image).
#
# Requires: docker login registry.zachd.duckdns.org on a laptop, or —
# inside the workspace pod, where there is no docker — buildctl + the
# in-cluster buildkitd (infra/buildkit) + the registry credential in ~/.docker/config.json
# (see README "Cluster powers").

set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(awk -F'"' '/^  repository:/{print $2; exit}' "${HERE}/values.yaml")"
TAG="$(awk -F'"' '/^  tag:/{print $2; exit}' "${HERE}/values.yaml")"
IMAGE="${REPO}:${TAG}"
ROOT="$(cd "${HERE}/../.." && pwd)"

# The `secrets` CLI is generated into the build context, because the context is
# this directory and dist/ is at the repo root. Named without a .sh suffix on
# purpose: .dockerignore excludes *.sh, and a COPY of an ignored path fails in a
# way that reads like a missing file.
CLI="${HERE}/secrets-cli"
echo "==> Bundling the secrets CLI into the build context"
OUT="$CLI" "${ROOT}/scripts/build-secrets-cli.sh" >/dev/null
# blender-run likewise: its source is dev/blender, outside this context.
BLENDER_CLI="${HERE}/blender-run-cli"
cp "${ROOT}/dev/blender/blender-run" "$BLENDER_CLI"
# dev-db and preview likewise (dev/devdb, dev/preview).
DEVDB_CLI="${HERE}/dev-db-cli"
PREVIEW_CLI="${HERE}/preview-cli"
cp "${ROOT}/dev/devdb/dev-db" "$DEVDB_CLI"
cp "${ROOT}/dev/preview/preview" "$PREVIEW_CLI"
WIN_CLI="${HERE}/win-cli"
cp "${ROOT}/dev/win11/win" "$WIN_CLI"
ONNODE_CLI="${HERE}/onnode-cli"
cp "${ROOT}/dev/onnode/onnode" "$ONNODE_CLI"
# nas (infra/truenas) and the NAS certificate it verifies TLS against.
NAS_CLI="${HERE}/nas-cli"
NAS_CA="${HERE}/truenas-api.crt"
cp "${ROOT}/infra/truenas/nas" "$NAS_CLI"
cp "${ROOT}/infra/democratic-csi/trust/truenas-api.crt" "$NAS_CA"
# grafana (infra/grafana): the Grafana Cloud stack, Viewer token by default.
GRAFANA_CLI="${HERE}/grafana-cli"
cp "${ROOT}/infra/grafana/grafana" "$GRAFANA_CLI"
trap 'rm -f "$CLI" "$BLENDER_CLI" "$DEVDB_CLI" "$PREVIEW_CLI" "$WIN_CLI" "$ONNODE_CLI" "$NAS_CLI" "$NAS_CA" "$GRAFANA_CLI"' EXIT INT TERM

if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  echo "==> Building ${IMAGE} (docker)"
  docker build -t "${IMAGE}" "${HERE}"

  echo "==> Pushing ${IMAGE}"
  docker push "${IMAGE}"
elif command -v buildctl >/dev/null; then
  # Workspace-pod path: remote build on the in-cluster buildkitd, which pushes
  # straight to the registry. Auth is forwarded per-session from ~/.docker/config.json.
  [[ -f "${HOME}/.docker/config.json" ]] || {
    echo "missing ~/.docker/config.json — add the registry credential first (selfhosted/infra/registry/README.md)"
    echo "(see selfhosted/infra/registry/README.md)"; exit 1; }

  echo "==> Building + pushing ${IMAGE} (buildctl → ${BUILDKIT_HOST:-unset})"
  buildctl build \
    --frontend dockerfile.v0 \
    --local context="${HERE}" \
    --local dockerfile="${HERE}" \
    --output "type=image,\"name=${IMAGE}\",push=true"
else
  echo "docker or buildctl required"; exit 1
fi

echo "==> Done. Run upgrade.sh (or delete the pod) to roll onto the new image."
