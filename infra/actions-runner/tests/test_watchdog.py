"""Offline tests for files/watchdog.py: python3 -I tests/test_watchdog.py

The Kubernetes and GitHub calls are replaced with fakes built from the
2026-12-30 whatnowgg incident (run 52683671235, `image` behind `needs: test`).
"""
import importlib.util
import os
import time
import unittest
from datetime import UTC, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("GITHUB_TOKEN", "test")
spec = importlib.util.spec_from_file_location("watchdog", os.path.join(HERE, "..", "files", "watchdog.py"))
wd = importlib.util.module_from_spec(spec); spec.loader.exec_module(wd)

NOW = datetime(2026, 12, 30, 5, 29, 20, tzinfo=UTC)
SET = {"repo": "whatnowgg", "namespace": "arc-whatnowgg", "scaleSet": "arc", "maxRunners": 5}

def job(name="image", age=1416, labels=("arc",), status="queued"):
    return {"id": 163044509439, "run_id": 52683671235, "name": name, "status": status,
            "labels": list(labels), "created_at": (NOW - timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%SZ")}

class Fake:
    def __init__(self, runners=0, jobs=(), max_runners=5):
        self.runners, self.jobs, self.max, self.patches = runners, list(jobs), max_runners, []
    def kube(self, path, method="GET", body=None, content_type=None):
        if path.endswith("/ephemeralrunners"):
            return {"items": [{}] * self.runners}
        if method == "PATCH":
            self.patches.append(body); self.max = body["spec"]["maxRunners"]; return {}
        return {"spec": {"maxRunners": self.max}}
    def github(self, path):
        if "status=in_progress" in path:   # the run holding a `needs` job is in_progress
            return {"workflow_runs": [{"id": 52683671235, "run_attempt": 1}]}
        if "status=queued" in path:
            return {"workflow_runs": []}
        return {"jobs": self.jobs}

def run(fake, last=None):
    wd.kube, wd.github, wd.DRY_RUN = fake.kube, fake.github, False
    last = {} if last is None else last
    wd.check("zdiemer", SET, NOW, last)
    return fake.patches, last

class Watchdog(unittest.TestCase):
    def test_incident_is_nudged_up_by_one(self):
        p, _ = run(Fake(jobs=[job()]))
        self.assertEqual(len(p), 1)
        self.assertEqual(p[0]["spec"]["maxRunners"], 6)
        self.assertIn("job=163044509439", p[0]["metadata"]["annotations"][wd.ANNOTATION])

    def test_second_nudge_flips_back_to_chart_value(self):
        p, _ = run(Fake(jobs=[job()], max_runners=6))
        self.assertEqual(p[0]["spec"]["maxRunners"], 5)

    def test_any_runner_present_means_hands_off(self):
        # Listener heard of work, and #4756: never re-session with runners up.
        self.assertEqual(run(Fake(runners=1, jobs=[job()]))[0], [])

    def test_young_job_is_not_lost(self):
        # The controller can defer a scale-up ~51 s after finished-runner cleanup.
        self.assertEqual(run(Fake(jobs=[job(age=60)]))[0], [])

    def test_other_labels_ignored(self):
        self.assertEqual(run(Fake(jobs=[job(labels=("win11",))]))[0], [])
        self.assertEqual(run(Fake(jobs=[job(labels=("self-hosted", "arc"))]))[0], [])

    def test_running_or_done_jobs_ignored(self):
        self.assertEqual(run(Fake(jobs=[job(status="in_progress"), job(status="completed")]))[0], [])

    def test_cooldown_between_nudges(self):
        fake = Fake(jobs=[job()])
        _, last = run(fake)
        run(fake, last)
        self.assertEqual(len(fake.patches), 1)
        last["arc-whatnowgg"] = time.monotonic() - wd.COOLDOWN - 1
        run(fake, last)
        self.assertEqual([x["spec"]["maxRunners"] for x in fake.patches], [6, 5])

    def test_dry_run_patches_nothing(self):
        fake = Fake(jobs=[job()])
        wd.kube, wd.github, wd.DRY_RUN = fake.kube, fake.github, True
        wd.check("zdiemer", SET, NOW, {})
        wd.DRY_RUN = False
        self.assertEqual(fake.patches, [])

if __name__ == "__main__":
    unittest.main(verbosity=2)
