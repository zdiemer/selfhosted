import importlib.util
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "wait-guard" / "sleep-guard.py"
DROPIN = ROOT / "wait-guard" / "50-sleep-guard.json"

spec = importlib.util.spec_from_file_location("sleep_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def run(payload):
    out = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=payload,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)["hookSpecificOutput"] if out else None


def bash(command, **extra):
    return json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": command, **extra}}
    )


class SleepGuardTests(unittest.TestCase):
    def test_refuses_long_foreground_sleeps(self):
        for command in [
            "sleep 45",
            "sleep 1m",
            "sleep 30s",
            "sleep 1m 30s",
            "gh pr checks 3; sleep 120 && kubectl get po",
            "x && sleep 300",
            "cd /tmp\nsleep 60\ntail out.log",
            "(sleep 90; echo hi)",
        ]:
            with self.subTest(command=command):
                self.assertIsNotNone(guard.verdict(command))

    def test_refuses_poll_loops_with_ten_second_sleeps(self):
        for command in [
            "until curl -s x; do sleep 15; done",
            "while ! kubectl get po | grep Running; do sleep 10; done",
            "for i in $(seq 30); do gh pr checks 1 && break; sleep 20; done",
            "while true\ndo\n  kubectl get po\n  sleep 10\ndone",
        ]:
            with self.subTest(command=command):
                self.assertIsNotNone(guard.verdict(command))

    def test_allows_backoff_and_text_that_only_mentions_sleep(self):
        for command in [
            "ls",
            "sleep 5; curl x",
            "sleep 29",
            "sleep 20 2>/dev/null",
            "for i in 1 2 3; do curl x || sleep 2; done",
            'sleep "$n"',
            "sleep $((60*5))",
            "echo sleep 300",
            'git commit -m "sleep 60"',
            "grep -n 'sleep 120' log",
            "python3 -c 'import time; time.sleep(60)'",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(guard.verdict(command))

    def test_hook_denies_with_the_alternatives(self):
        out = run(bash("sleep 45 && gh pr checks 1"))
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "deny")
        reason = out["permissionDecisionReason"]
        for needle in [
            "--watch",
            "run_in_background",
            "kubectl wait",
            "select:Monitor",
            "completion notice",
        ]:
            self.assertIn(needle, reason)

    def test_hook_lets_background_runs_other_tools_and_junk_through(self):
        self.assertIsNone(
            run(bash("until x; do sleep 60; done", run_in_background=True))
        )
        self.assertIsNone(
            run(
                json.dumps(
                    {"tool_name": "Monitor", "tool_input": {"command": "sleep 60"}}
                )
            )
        )
        self.assertIsNone(run("not json"))
        self.assertIsNone(run(bash("ls")))

    def test_dropin_points_at_the_installed_path_from_the_dockerfile(self):
        hook = json.loads(DROPIN.read_text())["hooks"]["PreToolUse"][0]
        self.assertEqual(hook["matcher"], "Bash")
        command = hook["hooks"][0]["command"]
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn(f"wait-guard/sleep-guard.py {command}", dockerfile)
        self.assertIn(
            "wait-guard/50-sleep-guard.json /etc/claude-code/managed-settings.d/",
            dockerfile,
        )
        # COPY --chmod sets that mode on the parents it creates; v55 shipped a
        # 0644 /etc/claude-code that no session could read.
        self.assertLess(
            dockerfile.index("install -d -m 0755 /etc/claude-code/managed-settings.d"),
            dockerfile.index("wait-guard/50-sleep-guard.json"),
        )


if __name__ == "__main__":
    unittest.main()
