#!/usr/bin/env bash
# Notify when a systemd unit fails. The relay routes selfhosted-timers to ntfy
# alerts first, with SMS fallback on publish failure. Wired as OnFailure= on secret and
# submodule timers.
#
# WHY
# scripts/systemd/README.md already makes the argument for the backup timer: a
# scheduled job that fails silently is worse than no job, because you stop
# checking. The sync timer has the same shape — it is the thing that keeps
# 1Password and the working copies converged, and if it stops, nothing else
# notices. So it says so, out loud, once per failure.
#
# Configuration lives in ~/.config/selfhosted/alert.env (0600):
#
#     SMS_RELAY_URL=https://sms-relay.zachd.duckdns.org
#     SMS_RELAY_KEY=<a key from sms-relay's SMS_RELAY_API_KEYS map>
#     ALERT_TO=2025550101
#
# Absent that file this exits 0 after saying so in the journal. Alerting is
# opt-in; a missing config must not turn one failure into two.

set -euo pipefail

UNIT="${1:-unknown.service}"
ENV_FILE="${ALERT_ENV:-$HOME/.config/selfhosted/alert.env}"

# Only these failures reach a phone: the weekly secrets backup (the only copy
# of the vault outside 1Password). The trading dead-man's switch paged too
# until the agent was retired on 2026-12-08. The rest
# stay in the journal. secrets-check ran hourly into ntfy for a whole day on
# 2026-11-29 over one stale reference, and submodules-sync and versions-report
# failures are bookkeeping. A reference that stops resolving is still caught:
# it makes Sunday's backup refuse to write a partial archive, which pages.
PAGE_UNITS=(
  selfhosted-secrets-backup.service
)
if [[ " ${PAGE_UNITS[*]} " != *" ${UNIT} "* ]]; then
  echo "notify-failure: ${UNIT} failed; not a paging unit, see journalctl --user -u ${UNIT}" >&2
  exit 0
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "notify-failure: ${UNIT} failed, but ${ENV_FILE} does not exist — no SMS sent" >&2
  exit 0
fi

# shellcheck source=/dev/null
set -a; . "$ENV_FILE"; set +a

: "${SMS_RELAY_URL:?SMS_RELAY_URL missing from ${ENV_FILE}}"
: "${SMS_RELAY_KEY:?SMS_RELAY_KEY missing from ${ENV_FILE}}"
: "${ALERT_TO:?ALERT_TO missing from ${ENV_FILE}}"

# Scope diagnostics to this invocation so a successful/interleaved run cannot
# hide the actual error. Manager exit-code boilerplate is not the cause.
INVOCATION="$(systemctl --user show "$UNIT" -p InvocationID --value 2>/dev/null || true)"
JOURNAL_ARGS=(-u "$UNIT")
[[ "$INVOCATION" =~ ^[0-9a-f]{32}$ ]] && JOURNAL_ARGS=("_SYSTEMD_INVOCATION_ID=$INVOCATION")
DETAIL="$(journalctl --user "${JOURNAL_ARGS[@]}" -n 120 --no-pager -o cat 2>/dev/null \
  | python3 "$(dirname "$0")/lib/failure-detail.py" || true)"
BODY="$(printf '%s failed on %s\n\n%s' "$UNIT" "$(hostname -s)" "${DETAIL:-no journal output}")"

# One notification per unit per hour. The sync timer runs every 15 minutes, and a
# persistent failure would otherwise send 96 messages a day — which is exactly
# how an alert becomes something you mute. sms-relay dedupes on
# idempotency_key (a repeat POST returns the original message instead of
# sending), so bucketing the key by hour does the rate limiting server-side,
# with no state to keep here.
IDEM="${UNIT}-$(date -u +%Y%m%dT%H)"

# SMS_RELAY_KEY comes through the ENVIRONMENT, not argv. `set -a` above already
# exported it, so putting it on the command line was both redundant and the more
# exposed of the two: /proc/<pid>/cmdline is world-readable, while
# /proc/<pid>/environ is readable only by the owning user. Every other secret in
# this repo is kept off argv for the same reason — see the note in
# scripts/lib/op-signin-pty.py, which takes file paths rather than values.
python3 - "$SMS_RELAY_URL" "$ALERT_TO" "$BODY" "$IDEM" <<'PY'
import json, os, sys, urllib.request, urllib.error
url, to, body, idem = sys.argv[1:5]
key = os.environ["SMS_RELAY_KEY"]
req = urllib.request.Request(
    url.rstrip("/") + "/api/v1/messages",
    data=json.dumps({"to": to, "body": body, "idempotency_key": idem}).encode(),
    headers={"X-API-Key": key, "Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f"notify-failure: notification relay accepted ({r.status})", file=sys.stderr)
except urllib.error.HTTPError as e:
    sys.exit(f"notify-failure: sms-relay returned {e.code}: {e.read()[:200]!r}")
except Exception as e:
    sys.exit(f"notify-failure: could not reach sms-relay: {e}")
PY
