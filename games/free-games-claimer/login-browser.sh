#!/usr/bin/env bash
# Open a plain Chromium on the claimer's browser profile, for logging in to a
# store whose login page rejects the automated browser. GOG's login form is
# behind Cloudflare Turnstile, which fails inside the claimer's
# patchright-driven Chromium but passes in the same Chromium with nothing
# attached to it. The session lands in the same profile, so the next run
# finds you signed in.
#
#   ./login-browser.sh [gog|epic|prime|psn|<url>]   start, wait for Enter, stop
#   ./login-browser.sh start [gog|epic|prime|psn|<url>]
#   ./login-browser.sh stop                     close Chromium cleanly, remove the job
#
# Interactive use is the first form. `start`/`stop` are for scripts and agents
# with no terminal to press Enter in. Stop is what saves the session: Chromium
# writes its cookie database when it exits, so close it with `stop`, not by
# deleting the pod.

set -euo pipefail

NAMESPACE="${NAMESPACE:-games}"
RELEASE="${RELEASE:-free-games-claimer}"
JOB="${RELEASE}-login-browser"
DEADLINE="${DEADLINE:-1800}"

command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }
command -v python3 >/dev/null || { echo "python3 required"; exit 1; }

target_url() {
  case "${1:-gog}" in
    gog)   echo "https://www.gog.com/en/" ;;
    epic)  echo "https://store.epicgames.com/en-US/free-games" ;;
    prime) echo "https://luna.amazon.com/claims/home" ;;
    psn)   echo "https://www.playstation.com/en-us/ps-plus/whats-new/" ;;
    http://*|https://*) echo "$1" ;;
    *) echo "unknown target '$1': use gog, epic, prime, psn or a URL" >&2; exit 2 ;;
  esac
}

pod_name() {
  kubectl -n "$NAMESPACE" get pods -l "job-name=$JOB" \
    --field-selector=status.phase=Running -o name 2>/dev/null | head -1
}

start() {
  local url
  url="$(target_url "${1:-gog}")"

  if kubectl -n "$NAMESPACE" get job "$JOB" >/dev/null 2>&1; then
    echo "FAIL: job/$JOB already exists. Use it, or run: $0 stop"; exit 1
  fi
  # One profile on one RWO volume. A running claimer holds it, and two
  # Chromiums on one profile corrupt it.
  local busy
  busy="$(kubectl -n "$NAMESPACE" get pods -l "app.kubernetes.io/name=$RELEASE" \
          --field-selector=status.phase=Running -o name)"
  if [ -n "$busy" ]; then
    echo "FAIL: a claimer pod is running and holds the profile:"
    while read -r p; do echo "  $p"; done <<<"$busy"
    echo "Wait for it to finish, or delete its job, then retry."
    exit 1
  fi

  # The pod spec comes from the CronJob, so it gets the same image, volume,
  # labels (the noVNC Service and NetworkPolicy select on them) and security
  # context. Only the command changes: the image entrypoint still starts the
  # VNC display and noVNC, then runs this instead of the claimers.
  # --password-store=basic and --use-mock-keychain are what Playwright
  # passes, so the cookies are encrypted the way the claimer reads them.
  # shellcheck disable=SC2016  # the $ expansions are for the pod's bash, not this one
  kubectl -n "$NAMESPACE" get cronjob "$RELEASE" -o json \
    | JOB="$JOB" DEADLINE="$DEADLINE" URL="$url" python3 -c '
import json, os, sys
cj = json.load(sys.stdin)
spec = cj["spec"]["jobTemplate"]["spec"]
spec["activeDeadlineSeconds"] = int(os.environ["DEADLINE"])
spec["ttlSecondsAfterFinished"] = 600
spec["backoffLimit"] = 0
c = spec["template"]["spec"]["containers"][0]
c["args"] = ["bash", "-c",
  "chrome=$(ls -d /root/.cache/ms-playwright/chromium-*/chrome-linux/chrome | sort -V | tail -1)\n"
  "rm -f /fgc/data/browser/Singleton*\n"
  "exec \"$chrome\" --no-sandbox --password-store=basic --use-mock-keychain"
  " --user-data-dir=/fgc/data/browser --no-first-run --no-default-browser-check"
  " --start-maximized \"$0\"", os.environ["URL"]]
job = {"apiVersion": "batch/v1", "kind": "Job",
       "metadata": {"name": os.environ["JOB"],
                    "labels": cj["metadata"].get("labels", {})},
       "spec": spec}
json.dump(job, sys.stdout)
' | kubectl -n "$NAMESPACE" create -f - 2>&1 | grep -v 'would violate PodSecurity' || true

  echo "==> waiting for the browser pod"
  kubectl -n "$NAMESPACE" wait --for=condition=Ready pod -l "job-name=$JOB" --timeout=300s >/dev/null

  local host
  host="$(kubectl -n "$NAMESPACE" get ingress "$RELEASE" -o jsonpath='{.spec.rules[0].host}' 2>/dev/null || true)"
  cat <<EOF

Chromium is open on the claimer's profile at $url
Open  https://${host:-<ingress.host>}/?autoconnect=true  and sign in.
Tick "remember me" where offered; click "Never" if Chrome offers to save the
password. The pod stops itself after $((DEADLINE / 60)) minutes.
EOF
}

stop() {
  local pod
  pod="$(pod_name)"
  if [ -n "$pod" ]; then
    echo "==> closing Chromium (writes the session to the profile)"
    # SIGTERM to the browser process (the oldest chrome) makes it flush and
    # exit; the container then ends with it, which can cut this exec short.
    # shellcheck disable=SC2016  # runs in the pod's shell
    kubectl -n "$NAMESPACE" exec "$pod" -- sh -c '
      pkill -TERM -o -f "[c]hrome-linux/chrome"
      for _ in $(seq 1 30); do
        pgrep -f "[c]hrome-linux/chrome" >/dev/null || exit 0
        sleep 1
      done
      echo "chrome still running after 30s" >&2; exit 1' 2>&1 | grep -v 'exit code 137' >&2 || true
    kubectl -n "$NAMESPACE" wait --for=condition=Complete "job/$JOB" --timeout=60s >/dev/null 2>&1 \
      || echo "WARN: job did not complete cleanly; the session may not have been saved."
  fi
  kubectl -n "$NAMESPACE" delete job "$JOB" --ignore-not-found --wait=true >/dev/null
  echo "==> done. The next run (or: kubectl -n $NAMESPACE create job --from=cronjob/$RELEASE fgc-manual-\$(date +%s)) uses the new session."
}

case "${1:-}" in
  start) shift; start "${1:-gog}" ;;
  stop)  stop ;;
  -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *)
    start "${1:-gog}"
    [ -t 0 ] || { echo; echo "No terminal: run '$0 stop' after signing in."; exit 0; }
    echo
    read -r -p "Press Enter once you are signed in... " _
    stop
    ;;
esac
