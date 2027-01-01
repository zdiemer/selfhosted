#!/usr/bin/env bash
# Scheduled drift check (#398): run check.sh across the fleet, then publish the
# report as the one open `node-drift` issue (drift_issue.py). Changes nothing
# on any node.
#
#   ./drift-issue.sh              # check every node, then open/update/close the issue
#   ./drift-issue.sh --dry-run    # check, then print what it would do on GitHub
#
# The timer runs this from a dedicated clone reset to origin/main
# (scripts/systemd/selfhosted-node-drift.service), so the inventory it compares
# against is always what is merged, never someone's working checkout.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
report="$(mktemp --suffix=.md)"
trap 'rm -f "$report"' EXIT

# check.sh exits non-zero when a node fails or is unreachable. That is part of
# the report (the Failed column), not a reason to skip publishing it.
rc=0
DRIFT_REPORT="$report" ./check.sh >"$report.log" 2>&1 || rc=$?
grep -E '^zachd' "$report.log" | awk '{print $1, $3, $5, $6}' || true
rm -f "$report.log"
if [[ ! -s "$report" ]]; then
    echo "drift-issue: check.sh (rc $rc) wrote no report; not touching the issue" >&2
    exit 1
fi
python3 drift_issue.py "$report" "$@"
