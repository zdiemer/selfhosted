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
#
# `psn` is different. Sony's sign-in page (my.account.sony.com) crashes the
# image's Chromium 136 with SIGSEGV, with or without JIT, GPU or WebGPU. So
# psn opens a current Chrome for Testing on a throwaway profile instead, and
# `stop` copies the Sony/PlayStation cookies from it (over its loopback-only
# DevTools port) into the claimer's profile with the claimer's own Chromium.
# Opening the profile in the newer Chrome would upgrade its databases past
# what Chromium 136 can read and cost every store's session.

set -euo pipefail

NAMESPACE="${NAMESPACE:-games}"
RELEASE="${RELEASE:-free-games-claimer}"
JOB="${RELEASE}-login-browser"
DEADLINE="${DEADLINE:-1800}"
# Chrome for Testing for the psn login. Any current stable works; pinned so a
# login is reproducible. Versions: googlechromelabs.github.io/chrome-for-testing
CFT_VERSION="${CFT_VERSION:-159.0.8154.112}"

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
  local mode=profile
  [ "${1:-gog}" = psn ] && mode=psn
  # shellcheck disable=SC2016  # the $ expansions are for the pod's bash, not this one
  kubectl -n "$NAMESPACE" get cronjob "$RELEASE" -o json \
    | JOB="$JOB" DEADLINE="$DEADLINE" URL="$url" MODE="$mode" CFT_VERSION="$CFT_VERSION" python3 -c '
import json, os, sys
cj = json.load(sys.stdin)
spec = cj["spec"]["jobTemplate"]["spec"]
spec["activeDeadlineSeconds"] = int(os.environ["DEADLINE"])
spec["ttlSecondsAfterFinished"] = 600
spec["backoffLimit"] = 0
c = spec["template"]["spec"]["containers"][0]
if os.environ["MODE"] == "psn":
  # Chrome for Testing on a throwaway profile, in the background so stop can
  # still exec into the pod after it. DevTools listens on loopback only.
  c["args"] = ["bash", "-c",
    "set -e\ncd /tmp\n"
    "curl -sSfLo cft.zip https://storage.googleapis.com/chrome-for-testing-public/$1/linux64/chrome-linux64.zip\n"
    "python3 -c \"import zipfile; zipfile.ZipFile(\x27cft.zip\x27).extractall(\x27/tmp\x27)\"\n"
    "rm cft.zip; chmod +x /tmp/chrome-linux64/chrome /tmp/chrome-linux64/chrome_crashpad_handler\n"
    "/tmp/chrome-linux64/chrome --no-sandbox --user-data-dir=/tmp/psn-profile --no-first-run"
    " --no-default-browser-check --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222"
    " --start-maximized \"$0\" &\nwait $!", os.environ["URL"], os.environ["CFT_VERSION"]]
else:
  c["args"] = ["bash", "-c",
    "chrome=$(ls -d /root/.cache/ms-playwright/chromium-*/chrome-linux/chrome | sort -V | tail -1)\n"
    "rm -f /fgc/data/browser/Singleton*\n"
    "exec \"$chrome\" --no-sandbox --password-store=basic --use-mock-keychain"
    " --user-data-dir=/fgc/data/browser --no-first-run --no-default-browser-check"
    " --start-maximized \"$0\"", os.environ["URL"]]
job = {"apiVersion": "batch/v1", "kind": "Job",
       "metadata": {"name": os.environ["JOB"],
                    "labels": cj["metadata"].get("labels", {}),
                    "annotations": {"free-games-claimer/login-mode": os.environ["MODE"]}},
       "spec": spec}
json.dump(job, sys.stdout)
' | kubectl -n "$NAMESPACE" create -f - 2>&1 | grep -v 'would violate PodSecurity' || true

  echo "==> waiting for the browser pod"
  kubectl -n "$NAMESPACE" wait --for=condition=Ready pod -l "job-name=$JOB" --timeout=300s >/dev/null

  local host
  host="$(kubectl -n "$NAMESPACE" get ingress "$RELEASE" -o jsonpath='{.spec.rules[0].host}' 2>/dev/null || true)"
  if [ "$mode" = psn ]; then
    cat <<EOF

Chrome for Testing is open (throwaway profile) at $url
Open  https://${host:-<ingress.host>}/?autoconnect=true  and click Sign In.
When playstation.com shows your avatar, run stop: it copies the PSN cookies
into the claimer's profile. The pod stops itself after $((DEADLINE / 60)) minutes.
EOF
    return
  fi
  cat <<EOF

Chromium is open on the claimer's profile at $url
Open  https://${host:-<ingress.host>}/?autoconnect=true  and sign in.
Tick "remember me" where offered; click "Never" if Chrome offers to save the
password. The pod stops itself after $((DEADLINE / 60)) minutes.
EOF
}

# Copy the Sony/PlayStation cookies out of Chrome for Testing (DevTools,
# Storage.getCookies) and into the claimer's profile with patchright's own
# Chromium. One process, so the cookie values never touch a file. Session
# cookies get 30 days, or they would vanish when this context closes.
PSN_IMPORT='
const v = await (await fetch("http://127.0.0.1:9222/json/version")).json();
const ws = new WebSocket(v.webSocketDebuggerUrl);
await new Promise((ok, err) => { ws.onopen = ok; ws.onerror = err; });
ws.send(JSON.stringify({ id: 1, method: "Storage.getCookies" }));
const all = await new Promise(ok => ws.onmessage = e => ok(JSON.parse(e.data).result.cookies));
ws.close();
const mine = /(^|\.)(playstation\.com|playstation\.net|sony\.com|sonyentertainmentnetwork\.com)$/;
const month = Math.floor(Date.now() / 1000) + 30 * 86400;
const cookies = all.filter(c => mine.test(c.domain.replace(/^\./, ""))).map(c => ({
  name: c.name, value: c.value, domain: c.domain, path: c.path,
  expires: c.session || c.expires <= 0 ? month : c.expires,
  httpOnly: c.httpOnly, secure: c.secure,
  sameSite: ["Strict", "Lax", "None"].includes(c.sameSite) ? c.sameSite : "Lax",
}));
if (!cookies.some(c => c.name == "npsso")) {
  console.error("No npsso cookie: PSN is not signed in in Chrome for Testing. Nothing copied.");
  process.exit(3);
}
const { chromium } = await import("patchright");
const ctx = await chromium.launchPersistentContext("/fgc/data/browser", { headless: false });
await ctx.addCookies(cookies);
await ctx.close();
console.log("==> copied " + cookies.length + " PSN cookies into the claimer profile");
'

stop() {
  local pod mode
  pod="$(pod_name)"
  mode="$(kubectl -n "$NAMESPACE" get job "$JOB" -o jsonpath='{.metadata.annotations.free-games-claimer/login-mode}' 2>/dev/null || true)"
  if [ -n "$pod" ] && [ "$mode" = psn ]; then
    echo "==> copying PSN cookies into the claimer profile"
    local rc=0
    # shellcheck disable=SC2016  # runs in the pod's shell
    printf '%s' "$PSN_IMPORT" | kubectl -n "$NAMESPACE" exec -i "$pod" -- \
      sh -c 'cd /fgc && rm -f /fgc/data/browser/Singleton* && DISPLAY=:1 node --input-type=module -' || rc=$?
    if [ "$rc" -ne 0 ]; then
      echo "FAIL: cookies not copied (exit $rc). The browser is still open: sign in and run stop again."
      exit 1
    fi
    kubectl -n "$NAMESPACE" exec "$pod" -- pkill -TERM -f '[c]hrome-linux64/chrome' 2>/dev/null || true
    kubectl -n "$NAMESPACE" wait --for=condition=Complete "job/$JOB" --timeout=60s >/dev/null 2>&1 || true
    pod=""
  fi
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
