#!/usr/bin/env bash
# Build and push the Blender job image (image/). Bump image.tag in values.yaml
# and appVersion in Chart.yaml first: tags are immutable here, because job pods
# use imagePullPolicy IfNotPresent and a reused tag would leave nodes running
# different images under one name.
#
# To move to a new Blender release, change BLENDER_VERSION and BLENDER_SHA256
# in image/Dockerfile (the sha256 is in blender-<ver>.sha256 next to the
# tarball on download.blender.org) and reset the tag revision: 5.3.1-1.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(awk '/^  repository:/{print $2; exit}' "${HERE}/values.yaml" | tr -d '"')"
TAG="$(awk -F'"' '/^  tag:/{print $2; exit}' "${HERE}/values.yaml")"
IMAGE="${REPO}:${TAG}"
[[ -n "$REPO" && -n "$TAG" ]] || { echo "could not read image repository/tag from values.yaml"; exit 1; }

DF_VERSION="$(awk -F= '/^ARG BLENDER_VERSION=/{print $2; exit}' "${HERE}/image/Dockerfile")"
if [[ "${TAG%-*}" != "$DF_VERSION" ]]; then
  echo "FAIL: image.tag ${TAG} does not start with BLENDER_VERSION ${DF_VERSION} (image/Dockerfile)"
  exit 1
fi

# Refuse to overwrite a tag. Asked of the registry directly, so the check also
# runs in the workspace pod, which has buildctl but no docker.
tag_exists() {
  local host="${REPO%%/*}" path="${REPO#*/}" auth
  auth="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["auths"][sys.argv[2]]["auth"])' \
          "${HOME}/.docker/config.json" "$host" 2>/dev/null || true)"
  [[ -n "$auth" ]] || return 1
  [[ "$(curl -s -o /dev/null -w '%{http_code}' -I -H "Authorization: Basic ${auth}" \
        -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
        "https://${host}/v2/${path}/manifests/${TAG}")" == 200 ]]
}
if [[ "${BLENDER_ALLOW_TAG_OVERWRITE:-0}" != "1" ]] && tag_exists; then
  echo "FAIL: ${IMAGE} already exists. Bump image.tag and Chart.yaml appVersion."
  exit 1
fi

if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  echo "==> Building + pushing ${IMAGE} (docker)"
  docker build -t "${IMAGE}" "${HERE}/image"
  docker push "${IMAGE}"
elif command -v buildctl >/dev/null; then
  [[ -f "${HOME}/.docker/config.json" ]] || {
    echo "missing ~/.docker/config.json — buildctl needs registry credentials"; exit 1; }
  echo "==> Building + pushing ${IMAGE} (buildctl -> ${BUILDKIT_HOST:-unset})"
  buildctl build \
    --frontend dockerfile.v0 \
    --local context="${HERE}/image" \
    --local dockerfile="${HERE}/image" \
    --output "type=image,\"name=${IMAGE}\",push=true"
else
  echo "docker or buildctl required"; exit 1
fi

echo "==> Done. Run upgrade.sh to point blender-run-config at it."
