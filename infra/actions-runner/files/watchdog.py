"""Lost-job watchdog for the ARC runner scale sets.

WHY. actions/actions-runner-controller#4776 (open as of 2026-12-30, ARC
0.15.1): a job queued in the same second as the completion that takes a scale
set's assigned jobs to 0 is never offered to the listener. The listener keeps
long-polling, lastMessageID never moves, `assigned job` stays 0, and the job
waits for a runner until somebody cancels it. It is GitHub's broker, not the
cluster: during the 2026-12-30 repro (whatnowgg v1.0.179, `image` behind
`needs: test`) the scale-set service itself reported totalAvailableJobs=0 and no
acquirable jobs while the REST API showed the job queued with label `arc`. So
nothing on the listener side can see it, and a plain listener restart is not
enough (one report in #4776 restarted it, and the job stayed stuck).

WHAT RELEASES IT. Changing the scale set's capacity (the listener's
X-ScaleSetMaxCapacity). Reported 4/4 in #4776; one reporter's own listener
saw the missing jobs arrive 0.9 s after it raised the value. With ARC that means
changing the AutoscalingRunnerSet's maxRunners, which also recreates the
listener with the new value.

WHAT THIS DOES. Every INTERVAL seconds, for each scale set in config.json:
  1. If its namespace has any EphemeralRunner, skip. A runner existing means the
     listener did hear about work, and the pool is not idle. That also keeps
     clear of actions-runner-controller#4756: a new listener session can
     report 0 assigned jobs and get busy runners deleted. With zero runners there is
     nothing to delete.
  2. Ask GitHub for that repo's queued jobs whose labels are exactly the scale
     set's name, queued for at least GRACE seconds. A healthy pickup creates
     an EphemeralRunner within seconds of the job queuing.
  3. If there is one and the last nudge was more than COOLDOWN ago, flip
     maxRunners between the chart's value and value + 1, and record the nudge in
     an annotation on the AutoscalingRunnerSet. The live value can stay at
     value + 1 until the next nudge flips it back: one runner of headroom.
     ./upgrade.sh does NOT reset it. Helm patches only what changed between
     the old and new chart output, so an unchanged maxRunners is never
     re-applied over a live edit (seen 2026-12-30). To reset by hand, with zero
     runners in the namespace (#4756): kubectl patch ... maxRunners=<chart value>.

Remove it when #4776 ships in an ARC release (upgrade.sh pins ARC_VERSION).

Standard library only. In-cluster: ServiceAccount token. Locally: KUBE_API
(e.g. a `kubectl proxy` URL, no auth) plus GITHUB_TOKEN.
"""

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime

CONFIG = os.environ.get("CONFIG", "/etc/watchdog/config.json")
INTERVAL = int(os.environ.get("INTERVAL_SECONDS", "60"))
GRACE = int(os.environ.get("GRACE_SECONDS", "90"))
COOLDOWN = int(os.environ.get("COOLDOWN_SECONDS", "180"))
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
ONCE = os.environ.get("ONCE", "0") == "1"
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
KUBE_API = os.environ.get("KUBE_API", "https://kubernetes.default.svc")
ARC = "/apis/actions.github.com/v1alpha1"
ANNOTATION = "actions-runner.zachd/watchdog-last-nudge"


def log(msg, **kv):
    extra = "".join(f" {k}={v}" for k, v in kv.items())
    print(f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ} {msg}{extra}", flush=True)


def _kube_ctx():
    if os.path.exists(f"{SA}/token") and "KUBE_API" not in os.environ:
        with open(f"{SA}/token") as f:
            return ssl.create_default_context(cafile=f"{SA}/ca.crt"), f.read().strip()
    return None, None


KUBE_SSL, KUBE_TOKEN = _kube_ctx()


def kube(path, method="GET", body=None, content_type="application/json"):
    req = urllib.request.Request(KUBE_API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if KUBE_TOKEN:
        req.add_header("Authorization", f"Bearer {KUBE_TOKEN}")
    if body is not None:
        req.add_header("Content-Type", content_type)
    with urllib.request.urlopen(req, context=KUBE_SSL, timeout=20) as r:
        return json.loads(r.read())


def github(path):
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "arc-lost-job-watchdog",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def parse(ts):
    return datetime.fromisoformat(ts)


def lost_jobs(owner, repo, label, now):
    """Queued jobs routed to `label` that have waited at least GRACE seconds.

    A job behind `needs` lives in a run that is already in_progress, so both
    run states have to be listed, not just status=queued.
    """
    found = []
    for status in ("queued", "in_progress"):
        runs = github(f"/repos/{owner}/{repo}/actions/runs?status={status}&per_page=50")["workflow_runs"]
        for run in runs:
            jobs = github(f"/repos/{owner}/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")["jobs"]
            for job in jobs:
                if job["status"] != "queued" or job["labels"] != [label]:
                    continue
                age = (now - parse(job["created_at"])).total_seconds()
                if age >= GRACE:
                    found.append((job, int(age)))
    return found


def check(owner, s, now, last_nudge):
    ns, name, desired = s["namespace"], s["scaleSet"], s["maxRunners"]
    runners = kube(f"{ARC}/namespaces/{ns}/ephemeralrunners")["items"]
    if runners:
        return
    lost = lost_jobs(owner, s["repo"], name, now)
    if not lost:
        return
    job, age = max(lost, key=lambda x: x[1])
    since = time.monotonic() - last_nudge.get(ns, -1e9)
    if since < COOLDOWN:
        log("lost job, cooling down", repo=s["repo"], job=job["id"], name=repr(job["name"]),
            queued_s=age, next_nudge_in_s=int(COOLDOWN - since))
        return
    ars = kube(f"{ARC}/namespaces/{ns}/autoscalingrunnersets/{name}")
    current = ars["spec"].get("maxRunners")
    target = desired + 1 if current == desired else desired
    note = f"{now:%Y-%m-%dT%H:%M:%SZ} job={job['id']} queued={age}s maxRunners {current}->{target}"
    log("LOST JOB: nudging capacity" + (" (dry run)" if DRY_RUN else ""), repo=s["repo"],
        job=job["id"], name=repr(job["name"]), run=job["run_id"], queued_s=age,
        runners=0, maxRunners=f"{current}->{target}")
    last_nudge[ns] = time.monotonic()
    if DRY_RUN:
        return
    kube(f"{ARC}/namespaces/{ns}/autoscalingrunnersets/{name}", "PATCH",
         {"metadata": {"annotations": {ANNOTATION: note}}, "spec": {"maxRunners": target}},
         "application/merge-patch+json")


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    owner, sets = cfg["owner"], cfg["scaleSets"]
    log("watchdog started", scale_sets=",".join(s["repo"] for s in sets), interval_s=INTERVAL,
        grace_s=GRACE, cooldown_s=COOLDOWN, dry_run=int(DRY_RUN))
    last_nudge = {}
    denied = set()
    while True:
        now = datetime.now(UTC)
        for s in sets:
            try:
                check(owner, s, now, last_nudge)
                denied.discard(s["repo"])
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 404) and "api.github.com" in e.url:
                    # A fine-grained PAT without Actions: read answers 403, and
                    # one that does not cover the repo answers 404. Say it once
                    # per outage, not every tick.
                    if s["repo"] not in denied:
                        log("GITHUB DENIED: the PAT needs Actions: read on this repo",
                            repo=s["repo"], status=e.code)
                        denied.add(s["repo"])
                else:
                    log("error", repo=s["repo"], status=e.code, url=e.url)
            except Exception as e:  # noqa: BLE001 -- keep watching the other scale sets
                log("error", repo=s["repo"], error=f"{type(e).__name__}: {e}")
        if ONCE:
            return
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
