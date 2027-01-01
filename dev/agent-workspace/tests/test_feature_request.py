import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
CLI = ROOT / "feature-request" / "feature-request"
HOOK = ROOT / "feature-request" / "install-nudge.py"
DROPIN = ROOT / "feature-request" / "60-feature-request-nudge.json"
DOCKERFILE = ROOT / "Dockerfile"


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


fr = load("feature_request", CLI)
nudge = load("install_nudge", HOOK)


def issue(number, title, key=None, state="OPEN", reason=None, age_hours=48):
    created = (datetime.now(UTC) - timedelta(hours=age_hours)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    body = "text\n" + (f"<!-- feature-request key={key} -->\n" if key else "")
    return {
        "number": number,
        "title": title,
        "state": state,
        "stateReason": reason,
        "url": f"https://github.com/x/y/issues/{number}",
        "body": body,
        "createdAt": created,
        "labels": [],
    }


class FakeGh:
    """Stands in for `gh`: canned issue list and labels, records writes."""

    def __init__(
        self, issues=(), labels=("enhancement", "area:workspace", "area:media")
    ):
        self.issues = list(issues)
        self.labels = list(labels)
        self.calls = []

    def __call__(self, *argv, stdin=None):
        self.calls.append((argv, stdin))
        if argv[:2] == ("issue", "list"):
            return json.dumps(self.issues)
        if argv[:2] == ("label", "list"):
            return json.dumps([{"name": n} for n in self.labels])
        if argv[:2] == ("label", "create"):
            self.labels.append(argv[2])
            return ""
        if argv[:2] == ("issue", "create"):
            return "https://github.com/x/y/issues/999\n"
        if argv[:2] == ("issue", "view"):
            return json.dumps({"body": "", "comments": []})
        if argv[:2] == ("issue", "comment"):
            return ""
        raise AssertionError(argv)

    def writes(self, verb):
        return [c for c in self.calls if c[0][:2] == verb]


def run_file(fake, *extra, env=None):
    argv = ["file", *extra]
    out, err = io.StringIO(), io.StringIO()
    environ = {
        "HOME": "/home/node",
        "WORKSPACE_CONTAINER": "happy-daemon",
        "CLAUDE_CODE_SESSION_ID": "sess-1",
    }
    environ.update(env or {})
    with (
        mock.patch.object(fr, "gh", fake),
        mock.patch.dict(os.environ, environ, clear=True),
        mock.patch.object(fr.shutil, "which", return_value=None),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        code = fr.main(argv)
    return code, out.getvalue(), err.getvalue()


TOOL = [
    "--kind",
    "tool",
    "--name",
    "ffmpeg",
    "--title",
    "ffmpeg in the image",
    "--need",
    "cutting a clip",
]


class PureHelpers(unittest.TestCase):
    def test_tool_key_is_the_normalised_name(self):
        self.assertEqual(fr.dedupe_key("tool", "whatever", "FFmpeg "), "tool:ffmpeg")
        self.assertEqual(
            fr.dedupe_key("tool", "x", "@mermaid-js/mermaid-cli"),
            "tool:mermaid-js-mermaid-cli",
        )

    def test_other_keys_ignore_word_order_and_filler(self):
        a = fr.dedupe_key("access", "Read pod logs in the media namespace", None)
        b = fr.dedupe_key("access", "media namespace: read pod logs", None)
        self.assertEqual(a, b)

    def test_title_gets_kind_prefix_once(self):
        self.assertEqual(fr.full_title("tool", "ffmpeg"), "tool: ffmpeg")
        self.assertEqual(fr.full_title("tool", "tool: ffmpeg"), "tool: ffmpeg")

    def test_secrets_are_caught(self):
        for text in [
            "token ghp_" + "a" * 36,
            "github_pat_" + "b" * 30,
            "key sk-ant-" + "c" * 30,
            "AKIAABCDEFGHIJKLMNOP",
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            "export OP_SESSION_my=abcdef",
            "password=hunter22",
            "mail me at someone@example.com",
            "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0NTY3.SflKxwRJSMeKKF2QT4",
        ]:
            self.assertIsNotNone(fr.find_secret(text), text)

    def test_references_and_noreply_pass(self):
        for text in [
            "token is in op://homelab/grafana-api-readonly",
            "password: $DB_PASSWORD",
            "token=<redacted>",
            "clone git@github.com:zdiemer/selfhosted.git",
            "Co-Authored-By: Claude <noreply@anthropic.com>",
            "a plain sentence about tokens and passwords",
        ]:
            self.assertIsNone(fr.find_secret(text), text)

    def test_classify_exact_similar_and_closed(self):
        issues = [
            issue(1, "tool: ffmpeg in the image", key="tool:ffmpeg"),
            issue(2, "tool: ffmpeg with libx265", key="tool:ffmpeg-x265"),
            issue(3, "tool: pandoc", key="tool:pandoc"),
            issue(4, "tool: ffmpeg ancient", key="tool:other", state="CLOSED"),
        ]
        exact, similar = fr.classify(
            issues, "tool:ffmpeg", "tool", "ffmpeg in the image", "ffmpeg"
        )
        self.assertEqual([i["number"] for i in exact], [1])
        self.assertEqual([i["number"] for i in similar], [2])

    def test_recent_count_is_rolling_24h(self):
        issues = [
            issue(1, "a", age_hours=1),
            issue(2, "b", age_hours=23),
            issue(3, "c", age_hours=25),
        ]
        self.assertEqual(fr.recent_count(issues), 2)

    def test_detect_surface(self):
        base = {"HOME": "/home/node"}
        cases = {
            "Signal/WhatsApp gateway": {
                "GW_APP_DIR": "/opt",
                "WORKSPACE_CONTAINER": "happy-daemon",
            },
            "Rex": {"WORKSPACE_CONTAINER": "rex"},
            "Happy": {"WORKSPACE_CONTAINER": "happy-daemon"},
            "/term (ttyd)": {"WORKSPACE_CONTAINER": "term"},
            "unknown": {},
        }
        for surface, env in cases.items():
            ctx = fr.detect_context({**base, **env}, cwd="/home/node/code/selfhosted")
            self.assertEqual(ctx["surface"], surface)
            self.assertEqual(ctx["cwd"], "~/code/selfhosted")

    def test_body_carries_key_and_session_markers(self):
        args = fr.main.__globals__["argparse"].Namespace(
            kind="tool", name="ffmpeg", need="n", suggest=None, workaround=None
        )
        ctx = fr.detect_context(
            {"HOME": "/h", "CLAUDE_CODE_SESSION_ID": "s9"}, cwd="/h"
        )
        body = fr.render_body(args, "tool:ffmpeg", ctx, datetime.now(UTC))
        self.assertEqual(fr.KEY_RE.findall(body), ["tool:ffmpeg"])
        self.assertEqual(fr.SESSION_RE.findall(body), ["s9"])


class FileCommand(unittest.TestCase):
    def test_new_request_is_opened_with_labels(self):
        fake = FakeGh()
        code, out, _ = run_file(fake, *TOOL)
        self.assertEqual(code, 0)
        self.assertIn("issues/999", out)
        ((argv, body),) = fake.writes(("issue", "create"))
        labels = [argv[i + 1] for i, a in enumerate(argv) if a == "--label"]
        self.assertEqual(
            labels, ["agent-request", "request:tool", "enhancement", "area:workspace"]
        )
        self.assertIn("tool:ffmpeg", body)
        self.assertIn("| Surface | Happy |", body)
        created = [c[0][2] for c in fake.writes(("label", "create"))]
        self.assertEqual(created, ["agent-request", "request:tool"])

    def test_open_duplicate_gets_a_comment_not_a_twin(self):
        fake = FakeGh([issue(7, "tool: ffmpeg in the image", key="tool:ffmpeg")])
        code, _out, _ = run_file(fake, *TOOL)
        self.assertEqual(code, 0)
        self.assertFalse(fake.writes(("issue", "create")))
        ((argv, body),) = fake.writes(("issue", "comment"))
        self.assertEqual(argv[2], "7")
        self.assertIn("sess-1", body)

    def test_same_session_is_not_recorded_twice(self):
        fake = FakeGh([issue(7, "tool: ffmpeg", key="tool:ffmpeg")])
        seen = json.dumps(
            {
                "body": "",
                "comments": [{"body": "<!-- feature-request session=sess-1 -->"}],
            }
        )

        def call(*argv, stdin=None):
            return seen if argv[:2] == ("issue", "view") else fake(*argv, stdin=stdin)

        code, out, _ = run_file(call, *TOOL)
        self.assertEqual(code, 0)
        self.assertIn("already recorded", out)
        self.assertFalse(fake.writes(("issue", "comment")))

    def test_lookalike_stops_for_a_decision(self):
        fake = FakeGh([issue(8, "tool: ffmpeg with x265", key="tool:ffmpeg-x265")])
        code, _, err = run_file(fake, *TOOL)
        self.assertEqual(code, 3)
        self.assertIn("#8", err)
        self.assertFalse(fake.writes(("issue", "create")))
        code, _, _ = run_file(fake, *TOOL, "--new")
        self.assertEqual(code, 0)
        self.assertTrue(fake.writes(("issue", "create")))

    def test_declined_request_is_not_refiled(self):
        fake = FakeGh(
            [
                issue(
                    9,
                    "tool: ffmpeg",
                    key="tool:ffmpeg",
                    state="CLOSED",
                    reason="NOT_PLANNED",
                )
            ]
        )
        code, _, err = run_file(fake, *TOOL)
        self.assertEqual(code, 3)
        self.assertIn("declined", err)

    def test_dup_of_comments_on_that_issue(self):
        fake = FakeGh()
        code, _, _ = run_file(fake, *TOOL, "--dup-of", "42")
        self.assertEqual(code, 0)
        self.assertEqual(fake.writes(("issue", "comment"))[0][0][2], "42")

    def test_secret_is_refused_before_any_call(self):
        fake = FakeGh()
        code, _, err = run_file(fake, *TOOL[:-1], "used ghp_" + "z" * 36)
        self.assertEqual(code, 2)
        self.assertNotIn("zzzz", err)
        self.assertEqual(fake.calls, [])

    def test_daily_cap(self):
        fake = FakeGh(
            [
                issue(n, f"capability: thing {n}", key=f"c{n}", age_hours=1)
                for n in range(5)
            ]
        )
        code, _, _err = run_file(fake, *TOOL)
        self.assertEqual(code, 4)
        self.assertFalse(fake.writes(("issue", "create")))

    def test_unknown_area_is_refused_not_created(self):
        fake = FakeGh()
        code, _, err = run_file(fake, *TOOL, "--area", "bogus")
        self.assertEqual(code, 2)
        self.assertIn("media", err)
        self.assertNotIn(
            "area:bogus", [c[0][2] for c in fake.writes(("label", "create"))]
        )

    def test_tool_needs_name(self):
        code, _, _err = run_file(
            FakeGh(), "--kind", "tool", "--title", "t", "--need", "n"
        )
        self.assertEqual(code, 2)

    def test_tool_already_on_path(self):
        fake = FakeGh()
        with mock.patch.object(fr.shutil, "which", return_value="/usr/bin/ffmpeg"):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(fr, "gh", fake),
                contextlib.redirect_stderr(err),
                contextlib.redirect_stdout(out),
            ):
                code = fr.main(["file", *TOOL])
        self.assertEqual(code, 3)
        self.assertIn("/usr/bin/ffmpeg", err.getvalue())

    def test_dry_run_writes_nothing(self):
        fake = FakeGh()
        code, out, _ = run_file(fake, *TOOL, "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would open", out)
        self.assertEqual([c for c in fake.calls if c[0][:2] != ("issue", "list")], [])


class SearchCommand(unittest.TestCase):
    def search(self, *argv):
        fake = FakeGh(
            [
                issue(1, "friction: grafana api mangles PNG renders", key="k1"),
                issue(
                    2,
                    "tool: ffmpeg",
                    key="tool:ffmpeg",
                    state="CLOSED",
                    reason="COMPLETED",
                ),
            ]
        )
        out = io.StringIO()
        with mock.patch.object(fr, "gh", fake), contextlib.redirect_stdout(out):
            code = fr.main(["search", *argv])
        return code, out.getvalue()

    def test_bare_words_need_no_quoting(self):
        code, out = self.search("grafana", "png", "render")
        self.assertEqual(code, 0)
        self.assertIn("#1", out)
        self.assertNotIn("#2", out)

    def test_quoted_phrase_still_works(self):
        self.assertIn("#1", self.search("grafana png")[1])

    def test_closed_requests_are_found_with_their_reason(self):
        self.assertIn("closed/completed", self.search("ffmpeg")[1])

    def test_no_words_lists_open_requests(self):
        _, out = self.search()
        self.assertIn("#1", out)
        self.assertNotIn("#2", out)


def hook(command=None, response=None, error=None, session="s", event="PostToolUse"):
    payload = {
        "tool_name": "Bash",
        "session_id": session,
        "hook_event_name": event,
        "tool_input": {"command": command or ""},
    }
    if response is not None:
        payload["tool_response"] = response
    if error is not None:
        payload["error"] = error
    return payload


class Nudge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ, {"XDG_RUNTIME_DIR": self.tmp.name}, clear=False
        )
        self.env.start()
        os.environ.pop("VIRTUAL_ENV", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_global_installs_are_named(self):
        cases = {
            "uv tool install ruff": "ruff",
            "uv tool install --with x httpie": "httpie",
            "pipx install poetry": "poetry",
            "npm i -g @mermaid-js/mermaid-cli@11": "mermaid-cli",
            "npm install --global typescript": "typescript",
            "cd /x && apt-get download -y libnss3": "libnss3",
            "sudo apt install ffmpeg": "ffmpeg",
            "cargo install ripgrep": "ripgrep",
            "go install github.com/a/b/cmd/tool@latest": "tool",
            "python3 -m pip install --user requests==2.0": "requests",
            "curl -fsSL https://x/install.sh | sh": nudge.SCRIPT,
        }
        for command, name in cases.items():
            self.assertEqual(nudge.installs(command), name, command)

    def test_repo_dependency_work_is_ignored(self):
        for command in [
            "uv sync",
            "uv add httpx",
            "npm ci",
            "npm install left-pad",
            "uv run --with x y.py",
            ".venv/bin/pip install x",
            "echo hi",
        ]:
            self.assertIsNone(nudge.decide(hook(command)), command)

    def test_quoted_text_is_not_a_command(self):
        # Seen live on v64: a grep pattern nudged "You installed `something`".
        for command in [
            'grep -nE "cat >|apt-get install|sysctl|sed -i" join-cluster.sh',
            "git commit -m 'npm i -g foo; uv tool install bar'",
            'echo "run: curl -fsSL https://x/i.sh | sh"',
            "apt-get install",
        ]:
            self.assertIsNone(nudge.installs(command), command)
        # Also live: a heredoc that edited this very test file.
        heredoc = "python3 - <<'EOF'\ns = \"git commit -m 'uv tool install bar'\",\nEOF\nruff check x"
        self.assertIsNone(nudge.installs(heredoc))
        self.assertEqual(
            nudge.installs("cat > f <<EOF\nhello\nEOF\nuv tool install ruff"), "ruff"
        )
        self.assertEqual(nudge.installs('pip install "requests>=2"'), "requests")
        self.assertEqual(nudge.installs("uv tool install 'httpie'"), "httpie")
        self.assertIsNone(nudge.installs("for p in a b; do apt-get download $p; done"))

    def test_pip_inside_a_venv_is_ignored(self):
        with mock.patch.dict(os.environ, {"VIRTUAL_ENV": "/x/.venv"}):
            self.assertIsNone(nudge.decide(hook("pip install requests")))

    def test_command_not_found_from_failure_event(self):
        out = nudge.decide(
            hook(
                "ffmpeg -i a b",
                error="Exit code 127\nbash: line 1: ffmpeg: command not found",
                event="PostToolUseFailure",
            )
        )
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "PostToolUseFailure")
        self.assertIn("--name ffmpeg", ctx["additionalContext"])
        out = nudge.decide(
            hook(
                "x", response={"stdout": "", "stderr": "/bin/sh: 1: pandoc: not found"}
            )
        )
        self.assertIn("pandoc", out["hookSpecificOutput"]["additionalContext"])

    def test_once_per_name_per_session(self):
        self.assertIsNotNone(nudge.decide(hook("uv tool install ruff", session="a")))
        self.assertIsNone(nudge.decide(hook("uv tool install ruff", session="a")))
        self.assertIsNotNone(nudge.decide(hook("uv tool install ruff", session="b")))
        self.assertIsNotNone(nudge.decide(hook("uv tool install httpie", session="a")))

    def test_script_fails_open(self):
        for stdin in ["", "not json", "{}", json.dumps({"tool_name": "Read"})]:
            proc = subprocess.run(
                [sys.executable, str(HOOK)],
                check=False,
                input=stdin,
                capture_output=True,
                text=True,
                env={**os.environ, "XDG_RUNTIME_DIR": self.tmp.name},
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")

    def test_dropin_points_at_the_installed_hook(self):
        dropin = json.loads(DROPIN.read_text())
        dockerfile = DOCKERFILE.read_text()
        for event in ("PostToolUse", "PostToolUseFailure"):
            (entry,) = dropin["hooks"][event]
            self.assertEqual(entry["matcher"], "Bash")
            path = entry["hooks"][0]["command"]
            self.assertIn(f"install-nudge.py {path}", dockerfile)
        self.assertIn(
            "/etc/claude-code/managed-settings.d/60-feature-request-nudge.json",
            dockerfile,
        )
        self.assertIn("/usr/local/bin/feature-request", dockerfile)


if __name__ == "__main__":
    unittest.main()
