#!/usr/bin/env bash
# Daily provider IaC drift check (infra/provider-iac/drift.py --report).
#
# It runs in this pod because everything it needs lives here and nowhere else:
# the encrypted OpenTofu state and the pinned tofu on the home PVC, the
# 1Password credentials, and gh's login. A second runner elsewhere would need
# its own state copy, which the local backend forbids.
#
# It plans what origin/main says, from a fresh `git archive` in scratch: never
# from ~/code/selfhosted's worktree, whose HEAD other sessions move around.
# It never applies (drift.py has no apply path, and run.py's drift action saves
# no plan file). Clean runs change nothing on GitHub.
set -uo pipefail

repo="${PROVIDER_DRIFT_REPO:-$HOME/code/selfhosted}"
at="${PROVIDER_DRIFT_AT_UTC:-14:00}"
ref="${PROVIDER_DRIFT_REF:-origin/main}"  # another ref only to test a branch
scratch="${WORKSPACE_SCRATCH:-/tmp}"
export PATH="$HOME/.local/bin:$PATH"

log() { printf '%s provider-drift: %s\n' "$(date -u +%FT%TZ)" "$*"; }
trap 'log stopping; exit 0' TERM INT

run_once() {
  local work
  work="$(mktemp -d "$scratch/provider-drift-XXXXXX")" || { log "no scratch dir"; return; }
  # A failed fetch still leaves the last fetched origin/main, which is the
  # better thing to check than nothing. Say so and carry on.
  git -C "$repo" fetch -q origin main || log "fetch failed; checking the last fetched origin/main"
  # infra/whatnow-droplet/config.yml: the digitalocean stack reads its Cloudflare ranges.
  if git -C "$repo" archive "$ref" infra/provider-iac infra/whatnow-droplet/config.yml \
      scripts/op-session.sh scripts/lib scripts/drift-issue.py \
      | tar -x -C "$work"; then
    log "checking $ref at $(git -C "$repo" rev-parse --short "$ref")"
    python3 "$work/infra/provider-iac/drift.py" --report
    log "exit $?"
  else
    log "could not export $ref from $repo"
  fi
  rm -rf "$work"
}

case "${1:-}" in
  --once) run_once; exit 0 ;;
esac

log "armed: daily at $at UTC"
while true; do
  now="$(date -u +%s)"
  next="$(date -u -d "today $at" +%s)"
  (( next > now )) || next="$(date -u -d "tomorrow $at" +%s)"
  sleep "$((next - now))" &
  wait $!
  run_once
done
