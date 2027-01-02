#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "${HERE}/../../infra/pod-security/namespace.py" ensure infra
helm upgrade --install application-isolation "$HERE" -n infra --wait --timeout 120s
