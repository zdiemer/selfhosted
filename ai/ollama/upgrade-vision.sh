#!/usr/bin/env bash
# Apply this chart as the in-cluster vision release (values-vision.yaml).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
RELEASE=ollama-vision OVERLAY="${HERE}/values-vision.yaml" exec "${HERE}/upgrade.sh" "$@"
