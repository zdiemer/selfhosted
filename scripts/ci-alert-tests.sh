#!/usr/bin/env bash
# Runs every promtool alert-rule test (infra/grafana-dashboards/tests/
# test_*alert*.py) against the expressions actually deployed in
# infra/grafana-dashboards/alerts/rules.json, so a broken alert fails CI
# instead of failing silently in Grafana Cloud (#444).
#
# promtool comes from the pinned Prometheus release, checked against that
# release's sha256sums.txt. Pinning the hash here as well would make every
# Renovate bump red until someone edited it by hand; this job holds no secrets.
set -euo pipefail

# renovate: datasource=github-releases depName=prometheus/prometheus
PROMTOOL_VERSION=3.17.0

cd "$(dirname "$0")/.."
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT

tarball="prometheus-${PROMTOOL_VERSION}.linux-amd64.tar.gz"
base="https://github.com/prometheus/prometheus/releases/download/v${PROMTOOL_VERSION}"
curl -fsSL --retry 3 -o "$dir/$tarball" "$base/$tarball"
curl -fsSL --retry 3 -o "$dir/sha256sums.txt" "$base/sha256sums.txt"
(cd "$dir" && grep " ${tarball}\$" sha256sums.txt | sha256sum -c -)
tar -xzf "$dir/$tarball" -C "$dir" --strip-components=1 "prometheus-${PROMTOOL_VERSION}.linux-amd64/promtool"
export PROMTOOL="$dir/promtool"
"$PROMTOOL" --version | head -1

failed=()
for test in infra/grafana-dashboards/tests/test_*alert*.py; do
  echo "== $test"
  python3 "$test" || failed+=("$test")
done
if [ ${#failed[@]} -gt 0 ]; then
  printf 'FAILED: %s\n' "${failed[@]}"
  exit 1
fi
