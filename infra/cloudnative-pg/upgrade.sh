#!/usr/bin/env bash
set -euo pipefail
# CloudNativePG operator. Talaria's failover plan needs >= 1.31: 1.29.1 fixed
# failover when the primary's node is unreachable, 1.30.1 demotes an
# unreachable old primary immediately, and 1.31 moved self-fencing into the
# primary lease. See plans/talaria-postgres-failover.md.
#
# 1.31 is the last minor with native Barman Cloud support; 1.32 removes it.
# Nothing here uses Barman (backups are k8up dumps), but check before 1.32.
# renovate: datasource=helm depName=cloudnative-pg registryUrl=https://cloudnative-pg.github.io/charts
CHART_VERSION="${CHART_VERSION:-0.30.0}" # operator 1.31.0
HERE="$(cd "$(dirname "$0")" && pwd)"
python3 "${HERE}/../../infra/pod-security/namespace.py" ensure cnpg-system
helm upgrade --install cnpg cloudnative-pg \
  --repo https://cloudnative-pg.github.io/charts \
  --version "$CHART_VERSION" --namespace cnpg-system \
  -f "${HERE}/values.yaml" \
  --atomic --wait --timeout 5m
