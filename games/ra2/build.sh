#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
readarray -t CONFIG < <(python3 - "$HERE/values.yaml" <<'PY'
import sys, yaml
v = yaml.safe_load(open(sys.argv[1]))
print(v['source']['commit'])
print(v['image']['repository'] + ':' + v['image']['tag'])
print(v['nas']['buildPath'])
PY
)
for exe in game.exe gamemd.exe; do
  [[ -s "${CONFIG[2]}/$exe" ]] || { echo "Missing retail input: ${CONFIG[2]}/$exe" >&2; exit 1; }
done
RETAIL_CONTEXT="$(mktemp -d /tmp/ra2-retail-build.XXXXXX)"
trap 'rm -rf "$RETAIL_CONTEXT"' EXIT
cp "${CONFIG[2]}/game.exe" "${CONFIG[2]}/gamemd.exe" "$RETAIL_CONTEXT/"
python3 "$HERE/../../scripts/check-release.py" "$HERE" "${CONFIG[1]}" "$@"
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  docker build --build-arg "SOURCE_COMMIT=${CONFIG[0]}" \
    --build-context "retail=$RETAIL_CONTEXT" -t "${CONFIG[1]}" "$HERE"
  docker push "${CONFIG[1]}"
else
  buildctl build --frontend dockerfile.v0 --local context="$HERE" --local dockerfile="$HERE" \
    --local retail="$RETAIL_CONTEXT" --opt context:retail=local:retail \
    --opt "build-arg:SOURCE_COMMIT=${CONFIG[0]}" --output "type=image,name=${CONFIG[1]},push=true"
fi
