#!/usr/bin/env bash
# Build the audio-defaults image and push it to the in-cluster registry.
# Bump audioDefaults.tag in ../values.yaml first: the CronJob uses
# imagePullPolicy IfNotPresent, so a reused tag is never re-pulled.
#
# Inside the workspace pod this goes through the shared buildkitd
# (infra/buildkit) with the registry credential in ~/.docker/config.json.

set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/../values.yaml"
REPO="$(awk '/^audioDefaults:/{f=1} f&&/^  image:/{print $2; exit}' "$VALUES" | tr -d '"')"
TAG="$(awk '/^audioDefaults:/{f=1} f&&/^  tag:/{print $2; exit}' "$VALUES" | tr -d '"')"
IMAGE="${REPO}:${TAG}"

if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  echo "==> Building ${IMAGE} (docker)"
  docker build -t "${IMAGE}" "${HERE}"
  docker push "${IMAGE}"
elif command -v buildctl >/dev/null; then
  echo "==> Building + pushing ${IMAGE} (buildctl -> ${BUILDKIT_HOST:-unset})"
  buildctl build \
    --frontend dockerfile.v0 \
    --local context="${HERE}" \
    --local dockerfile="${HERE}" \
    --output "type=image,\"name=${IMAGE}\",push=true"
else
  echo "docker or buildctl required"; exit 1
fi
echo "==> Done. Run ../upgrade.sh to roll the CronJob onto ${TAG}."
