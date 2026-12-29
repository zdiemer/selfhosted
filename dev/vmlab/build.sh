#!/usr/bin/env bash
# Build and push the vmlab image. Run this before upgrade.sh whenever anything
# under app/ changes, and bump image.tag first — imagePullPolicy is
# IfNotPresent, so reusing a tag will not re-pull on the other nine nodes.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"

REPO="$(awk '/^  repository:/{print $2; exit}' "${HERE}/values.yaml" | tr -d '"')"
TAG="$(awk -F'"' '/^  tag:/{print $2; exit}' "${HERE}/values.yaml")"
IMAGE="${REPO}:${TAG}"
python3 "$HERE/../../scripts/check-release.py" "$HERE" "${IMAGE}" "$@"

if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  echo "==> Building + pushing ${IMAGE} (docker)"
  docker build -t "${IMAGE}" "${HERE}"
  docker push "${IMAGE}"
elif command -v buildctl >/dev/null; then
  [[ -f "${HOME}/.docker/config.json" ]] || {
    echo "missing ~/.docker/config.json — buildctl needs registry credentials"; exit 1; }
  echo "==> Building + pushing ${IMAGE} (buildctl -> ${BUILDKIT_HOST:-unset})"
  buildctl build \
    --frontend dockerfile.v0 \
    --local context="${HERE}" \
    --local dockerfile="${HERE}" \
    --output "type=image,\"name=${IMAGE}\",push=true"
else
  echo "docker or buildctl required"; exit 1
fi

echo "==> Done. Run upgrade.sh to roll the Deployment onto it."
