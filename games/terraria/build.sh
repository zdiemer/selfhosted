#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG=$(awk -F'"' '/^  tag:/{print $2; exit}' "$HERE/values.yaml")
REGISTRY=registry.zachd.duckdns.org/zdiemer
python3 "$HERE/../../scripts/check-release.py" "$HERE" "$REGISTRY/terraria-server:$TAG" "$REGISTRY/terraria-claude:$TAG" "$@"
for target in server bridge; do
  name=terraria-server
  [[ $target != bridge ]] || name=terraria-claude
  image="$REGISTRY/$name:$TAG"
  if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
    docker build --target "$target" -t "$image" "$HERE"
    docker push "$image"
  else
    buildctl build --frontend dockerfile.v0 --local context="$HERE" --local dockerfile="$HERE" \
      --opt "target=$target" --output "type=image,name=$image,push=true"
  fi
done
