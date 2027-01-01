#!/usr/bin/env bash
# helm lint + helm template every first-party chart with its tracked values.
# Charts whose templates `required`-gate on values.local.yaml secrets can't
# render from tracked values alone and are listed in TEMPLATE_SKIP (lint still
# runs for them — LINT_SKIP is the smaller set whose lint itself needs
# secrets or gitignored subchart tarballs). Submodule charts are skipped:
# they have their own repos/CI and aren't present in a non-recursive checkout.

set -euo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"

# lint renders too, so secret-gated + vendored-dependency charts can't lint
# from a clean checkout (Chart.lock/charts/*.tgz are gitignored local state).
LINT_SKIP=(
  infra/democratic-csi
  infra/k8up
  infra/renovate
)

# `required` secrets in values.local.yaml block a default render.
TEMPLATE_SKIP=(
  # secretKey is `required` (op://homelab/ai-open-webui).
  ai/open-webui
  auth/authelia
  # auth.password is `required` (op://homelab/dev-guacamole).
  dev/guacamole
  # unattend.password is `required` while unattend.enabled (op://homelab/dev-win11).
  dev/win11
  auth/keepass
  dev/happy-server
  discord/vocard
  docs/paperless-ngx
  games/romm
  games/cloud-game
  # admin.password is `required` (op://homelab/games-smt-imagine).
  games/smt-imagine
  # userPassword and sunshine.password are `required` (op://homelab/games-steam-headless).
  games/steam-headless
  infra/actions-runner
  infra/cloudflared
  # secrets.ingestToken / secrets.smsApiKey / sms.to all `fail` — an ingest
  # port with no token, or a detector that texts nobody.
  life/laundry
  infra/democratic-csi
  infra/duckdns
  infra/egress-proxy
  # nas.username and nas.apiKey are `required` (op://homelab/truenas-api-readonly);
  # infra/health-exporter/tests renders it with placeholders instead.
  infra/health-exporter
  infra/k8up
  infra/renovate
  # registry.auth.password is `required` (op://homelab/infra-registry).
  infra/registry
  # db.password, db.rootPassword and gateway.privateToken are `required`
  # (op://homelab/infra-sms-gate).
  infra/sms-gate
  # Added dee5b0d, which made crowdsec.bouncerKey a `required` — templating from
  # tracked values alone has failed since, and this list is where that belongs.
  infra/traefik
  media/arr
  # postgres.password is `required` (op://homelab/media-bitmagnet).
  media/bitmagnet
  web/apartment-watch
  web/kelsey-green
  # payloadSecret and postgres.password are `required`, so a render from tracked
  # values alone cannot succeed.
  web/rachel-freeman
)

in_list() {
  local needle=$1; shift
  local x
  for x in "$@"; do [[ $x == "$needle" ]] && return 0; done
  return 1
}

submodules=$(git config --file .gitmodules --get-regexp path | awk '{print $2}')
is_submodule() {
  local d=$1 s
  for s in $submodules; do
    [[ $d == "$s" || $d == "$s"/* ]] && return 0
  done
  return 1
}

fail=0
linted=0
templated=0
for chart_yaml in $(find . -mindepth 3 -maxdepth 4 -name Chart.yaml -not -path "*/charts/*" | sort); do
  d=${chart_yaml#./}
  d=${d%/Chart.yaml}
  is_submodule "$d" && continue

  # Chart.lock / charts/*.tgz are gitignored, so a clean checkout must fetch
  # declared dependencies before the chart can render. This also makes a
  # chart-bump PR prove the new version actually resolves from its repo.
  if grep -q "^dependencies:" "$chart_yaml" && ! in_list "$d" "${LINT_SKIP[@]}"; then
    if ! helm dependency update "$d" >/tmp/dep-out 2>&1; then
      echo "FAIL helm dependency update $d"; cat /tmp/dep-out; fail=1
      continue
    fi
  fi

  if ! in_list "$d" "${LINT_SKIP[@]}"; then
    if ! helm lint "$d" --quiet >/tmp/lint-out 2>&1; then
      echo "FAIL helm lint $d"; cat /tmp/lint-out; fail=1
    fi
    linted=$((linted + 1))
  fi

  if ! in_list "$d" "${TEMPLATE_SKIP[@]}"; then
    if ! helm template "$d" -f "$d/values.yaml" >/dev/null 2>/tmp/tmpl-out; then
      echo "FAIL helm template $d"; cat /tmp/tmpl-out; fail=1
    fi
    templated=$((templated + 1))
  fi
done

echo "helm lint: ${linted} charts, helm template: ${templated} charts"
exit $fail
