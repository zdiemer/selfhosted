"""Offline tests for grafana: token handling, the write guard, rendering."""
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("grafana", os.path.join(HERE, "..", "grafana"))
_spec = importlib.util.spec_from_loader("grafana", _loader)
grafana = importlib.util.module_from_spec(_spec)
_loader.exec_module(grafana)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = grafana.main(argv)
    return code, out.getvalue(), err.getvalue()


class TokenCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_readonly_is_cached_0600(self):
        with mock.patch.object(grafana, "read_token", return_value="glsa_ro") as rt:
            self.assertEqual(grafana.get_token("readonly"), "glsa_ro")
            self.assertEqual(grafana.get_token("readonly"), "glsa_ro")
        rt.assert_called_once_with("readonly")
        path = grafana.cache_dir() / "readonly.token"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_editor_is_never_written(self):
        with mock.patch.object(grafana, "read_token", return_value="glsa_ed") as rt:
            grafana.get_token("editor")
            grafana.get_token("editor")
        self.assertEqual(rt.call_count, 2)
        self.assertFalse(grafana.cache_dir().exists())

    def test_expired_or_loose_cache_is_refetched(self):
        path = grafana.cache_dir() / "readonly.token"
        path.parent.mkdir(parents=True)
        path.write_text("old")
        os.chmod(path, 0o644)
        with mock.patch.object(grafana, "read_token", return_value="new"):
            self.assertEqual(grafana.get_token("readonly"), "new")
        os.utime(path, (time.time() - grafana.CACHE_TTL - 1,) * 2)
        with mock.patch.object(grafana, "read_token", return_value="newer"):
            self.assertEqual(grafana.get_token("readonly"), "newer")

    def test_stale_cached_token_retries_once_from_vault(self):
        responses = [(401, b'{"message":"invalid API key"}'), (200, b'{"ok":true}')]
        with mock.patch.object(grafana, "get_token", side_effect=["stale", "fresh"]) as gt, \
                mock.patch.object(grafana, "_request", side_effect=responses) as req:
            c = grafana.Client("readonly")
            self.assertEqual(c.get("/api/user"), {"ok": True})
        gt.assert_called_with("readonly", fresh=True)
        self.assertEqual(req.call_args_list[1].args[0], "fresh")

    def test_editor_401_does_not_retry(self):
        with mock.patch.object(grafana, "get_token", return_value="bad"), \
                mock.patch.object(grafana, "_request", return_value=(401, b"{}")) as req, \
                self.assertRaises(grafana.TokenRefused):
            grafana.Client("editor").get("/api/user")
        req.assert_called_once()


class WriteGuard(unittest.TestCase):
    def test_non_get_without_edit_is_refused_before_any_request(self):
        with mock.patch.object(grafana, "get_token", return_value="t"), \
                mock.patch.object(grafana, "_request") as req:
            code, _, err = run(["api", "POST", "/api/annotations", '{"text":"x"}'])
        self.assertEqual(code, grafana.EXIT_USAGE)
        self.assertIn("--edit", err)
        req.assert_not_called()

    def test_edit_uses_the_editor_token(self):
        with mock.patch.object(grafana, "get_token", return_value="t") as gt, \
                mock.patch.object(grafana, "_request", return_value=(200, b'{"id":1}')) as req:
            code, out, _ = run(["api", "POST", "/api/annotations", '{"text":"x"}', "--edit"])
        self.assertEqual(code, 0)
        gt.assert_called_with("editor")
        self.assertEqual(req.call_args.args[1:3], ("POST", "/api/annotations"))
        self.assertEqual(json.loads(out), {"id": 1})

    def test_bad_json_body(self):
        with mock.patch.object(grafana, "get_token", return_value="t"):
            code, _, err = run(["api", "POST", "/api/x", "{nope", "--edit"])
        self.assertEqual(code, grafana.EXIT_USAGE)
        self.assertIn("not JSON", err)


class Rendering(unittest.TestCase):
    def call(self, argv, body):
        with mock.patch.object(grafana, "get_token", return_value="t"), \
                mock.patch.object(grafana, "_request", return_value=(200, json.dumps(body).encode())) as req:
            code, out, err = run(argv)
        self.assertEqual(code, 0, err)
        return out, req.call_args.args[2]

    def test_prom_pins_the_datasource_uid(self):
        body = {"data": {"resultType": "vector", "result": [
            {"metric": {"__name__": "up", "job": "a"}, "value": [1, "1"]}]}}
        out, path = self.call(["prom", "up"], body)
        self.assertIn("/uid/grafanacloud-prom/api/v1/query?", path)
        self.assertIn('up{job="a"}', out)

    def test_prom_range(self):
        body = {"data": {"resultType": "matrix", "result": [
            {"metric": {"instance": "n1"}, "values": [[1, "2"], [2, "5"], [3, "3"]]}]}}
        out, path = self.call(["prom", "x", "--since", "1h"], body)
        self.assertIn("query_range", path)
        self.assertIn("step=", path)
        self.assertRegex(out, r'\{instance="n1"\}\s+3\s+2\s+5\s+3')

    def test_logs_newest_first_and_pinned(self):
        body = {"data": {"resultType": "streams", "result": [
            {"stream": {"namespace": "ns", "pod": "p"}, "values": [["1000000000", "old"], ["3000000000", "new"]]},
            {"stream": {"namespace": "ns", "pod": "q"}, "values": [["2000000000", "mid"]]}]}}
        out, path = self.call(["logs", '{namespace="ns"}'], body)
        self.assertIn("/uid/grafanacloud-logs/loki/api/v1/query_range", path)
        self.assertEqual([line.split()[-1] for line in out.splitlines()], ["new", "mid", "old"])

    def test_bad_duration(self):
        with mock.patch.object(grafana, "get_token", return_value="t"):
            code, _, err = run(["logs", "{}", "--since", "soon"])
        self.assertEqual(code, grafana.EXIT_USAGE)
        self.assertIn("bad duration", err)

    def test_whoami_role_from_permissions(self):
        perms = {"dashboards:read": [], "dashboards:create": [], "grafana-x-app.thing:write": []}
        replies = [(200, b'{"login":"sa-1-agent-editor"}'), (200, b'{"name":"Main Org."}'),
                   (200, json.dumps(perms).encode())]
        with mock.patch.object(grafana, "get_token", return_value="t"), \
                mock.patch.object(grafana, "_request", side_effect=replies):
            code, out, _ = run(["whoami", "--edit"])
        self.assertEqual(code, 0)
        self.assertIn("(Editor)", out)
        self.assertIn("dashboards:create", out)
        self.assertNotIn("grafana-x-app", out)


if __name__ == "__main__":
    unittest.main()
