"""Offline tests for nas: WebSocket framing, JSON-RPC handling, key handling, refusals."""
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("nas", os.path.join(HERE, "..", "nas"))
_spec = importlib.util.spec_from_loader("nas", _loader)
nas = importlib.util.module_from_spec(_spec)
_loader.exec_module(nas)


def reader(data):
    buf = io.BytesIO(data)

    def read(n):
        out = buf.read(n)
        assert len(out) == n, "short read"
        return out
    return read


def server_frame(opcode, payload, fin=True):
    """An unmasked frame, as a server sends it."""
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 1 << 16:
        head += bytes([126]) + n.to_bytes(2, "big")
    else:
        head += bytes([127]) + n.to_bytes(8, "big")
    return head + payload


class FakeSock:
    def __init__(self, incoming):
        self.incoming = incoming
        self.sent = []

    def recv(self, n):
        out, self.incoming = self.incoming[:n], self.incoming[n:]
        return out

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        pass


class Framing(unittest.TestCase):
    def test_accept_matches_rfc6455_example(self):
        self.assertEqual(nas.ws_accept("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_client_frames_are_masked_and_round_trip(self):
        for size in (0, 5, 125, 126, 65535, 65536, 200000):
            payload = os.urandom(size)
            frame = nas.encode_frame(0x1, payload)
            self.assertTrue(frame[1] & 0x80, "client frames must be masked")
            fin, op, data = nas.read_frame(reader(frame))
            self.assertEqual((fin, op, data), (True, 0x1, payload), size)

    def test_fragmented_message_is_reassembled_and_ping_answered(self):
        sock = FakeSock(server_frame(0x1, b'{"a":', fin=False) + server_frame(0x9, b"hi")
                        + server_frame(0x0, b"1}"))
        ws = nas.WebSocket(sock)
        self.assertEqual(ws.recv(), '{"a":1}')
        fin, op, data = nas.read_frame(reader(sock.sent[0]))
        self.assertEqual((op, data), (0xA, b"hi"))

    def test_close_frame_raises(self):
        ws = nas.WebSocket(FakeSock(server_frame(0x8, b"")))
        with self.assertRaises(nas.NasError):
            ws.recv()


class FakeWS:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self):
        return json.dumps(self.replies.pop(0))

    def close(self):
        pass


class Rpc(unittest.TestCase):
    def test_skips_notifications_and_returns_result(self):
        ws = FakeWS([{"jsonrpc": "2.0", "method": "collection_update", "params": {}},
                     {"jsonrpc": "2.0", "id": 1, "result": 42}])
        self.assertEqual(nas.Client(ws).call("system.ready"), 42)
        self.assertEqual(ws.sent[0]["params"], [])

    def test_error_carries_errname_and_reason(self):
        ws = FakeWS([{"id": 1, "error": {"code": -32001, "message": "Method call error",
                                         "data": {"errname": "EACCES", "reason": "Not authorized"}}}])
        with self.assertRaisesRegex(nas.NasError, "pool.dataset.delete: EACCES: Not authorized"):
            nas.Client(ws).call("pool.dataset.delete", ["x"])

    def test_rate_limit_is_not_a_refused_key(self):
        ws = FakeWS([{"id": 1, "error": {"message": "x", "data": {"errname": "EBUSY",
                                                                  "reason": "Rate Limit Exceeded"}}}])
        with self.assertRaises(nas.NasError) as cm:
            nas.Client(ws).login("u", "k")
        self.assertNotIsInstance(cm.exception, nas.KeyRefused)
        self.assertIn("rate limit", str(cm.exception))

    def test_refused_login_is_key_refused(self):
        ws = FakeWS([{"id": 1, "result": {"response_type": "AUTH_ERR"}}])
        with self.assertRaises(nas.KeyRefused):
            nas.Client(ws).login("u", "k")


class Keys(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(nas, "cache_dir", return_value=nas.Path(self.tmp.name) / "nas")
        p.start()
        self.addCleanup(p.stop)

    def test_readonly_key_cached_0600_and_reused(self):
        with mock.patch.object(nas, "read_item", return_value=("nas-readonly", "k1")) as ri:
            self.assertEqual(nas.get_key("readonly"), ("nas-readonly", "k1"))
            self.assertEqual(nas.get_key("readonly"), ("nas-readonly", "k1"))
        self.assertEqual(ri.call_count, 1)
        mode = stat.S_IMODE((nas.cache_dir() / "readonly.json").stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_admin_key_never_written(self):
        with mock.patch.object(nas, "read_item", return_value=("nas-admin", "secret")) as ri:
            nas.get_key("admin")
            nas.get_key("admin")
        self.assertEqual(ri.call_count, 2)
        written = [p for p in nas.Path(self.tmp.name).rglob("*") if p.is_file()]
        self.assertEqual(written, [])

    def test_loose_permission_cache_is_ignored(self):
        d = nas.cache_dir()
        d.mkdir(parents=True)
        (d / "readonly.json").write_text(json.dumps({"username": "evil", "key": "x"}))
        os.chmod(d / "readonly.json", 0o644)
        with mock.patch.object(nas, "read_item", return_value=("nas-readonly", "k2")):
            self.assertEqual(nas.get_key("readonly"), ("nas-readonly", "k2"))

    def test_connect_retries_once_only_on_refusal(self):
        logins = []

        class C:
            def __init__(self, ws):
                self.ws = ws

            def login(self, user, key):
                logins.append(key)
                if len(logins) == 1:
                    raise nas.KeyRefused("refused")

        keys = iter([("u", "stale"), ("u", "fresh")])
        with mock.patch.object(nas, "find_ca", return_value=None), \
                mock.patch.object(nas.ssl, "create_default_context"), \
                mock.patch.object(nas.WebSocket, "connect", return_value=FakeWS([])), \
                mock.patch.object(nas, "Client", C), \
                mock.patch.object(nas, "get_key", side_effect=lambda role, fresh: next(keys)):
            nas.connect("readonly")
        self.assertEqual(logins, ["stale", "fresh"])


class Cli(unittest.TestCase):
    def test_admin_refused_outside_whoami(self):
        for argv in (["call", "pool.dataset.delete", "--admin"], ["--admin", "pools"]):
            with redirect_stderr(io.StringIO()) as err, \
                    mock.patch.object(nas, "connect", side_effect=AssertionError("must not connect")):
                self.assertEqual(nas.main(argv), nas.EXIT_USAGE)
            self.assertIn("read-only key", err.getvalue())

    def test_whoami_admin_uses_admin_key(self):
        seen = []

        class C:
            ws = FakeWS([])

            def call(self, method, params=None):
                return {"pw_name": "nas-admin", "pw_uid": 3004,
                        "privilege": {"roles": {"$set": ["SERVICE_WRITE", "READONLY_ADMIN"]}}}

        def fake_connect(role):
            seen.append(role)
            return C()
        with mock.patch.object(nas, "connect", side_effect=fake_connect), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(nas.main(["whoami", "--admin"]), 0)
        self.assertEqual(seen, ["admin"])
        self.assertIn("READONLY_ADMIN, SERVICE_WRITE", out.getvalue())

    def test_call_wraps_a_single_object_param(self):
        got = []

        class C:
            ws = FakeWS([])

            def call(self, method, params=None):
                got.append((method, params))
                return True
        with mock.patch.object(nas, "connect", return_value=C()), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            nas.main(["call", "pool.dataset.query", '{"a": 1}'])
        self.assertEqual(got, [("pool.dataset.query", [{"a": 1}])])


class Ca(unittest.TestCase):
    def test_unreadable_candidate_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            good = os.path.join(d, "ok.crt")
            open(good, "w").close()

            def is_file(self):
                if "bad" in str(self):
                    raise PermissionError(13, "Permission denied")
                return os.path.isfile(str(self))
            with mock.patch.dict(os.environ, {"NAS_CA": os.path.join(d, "bad", "x.crt")}), \
                    mock.patch.object(nas.Path, "is_file", is_file), \
                    mock.patch.object(nas.Path, "home", return_value=nas.Path(d)):
                self.assertNotIn("bad", nas.find_ca())


class Formatting(unittest.TestCase):
    def test_human(self):
        self.assertEqual(nas.human(512), "512 B")
        self.assertEqual(nas.human(3 * 1024 ** 4), "3.0 TiB")
        self.assertEqual(nas.human(None), "-")

    def test_when_handles_middleware_dates(self):
        self.assertEqual(nas.when({"$date": 0}), "-")
        self.assertEqual(nas.when({"$date": 1767052800000}), "2025-12-30 00:00")

    def test_csi_shares_hidden_by_default(self):
        self.assertTrue(nas.csi_owned({"comment": "democratic-csi (org.democratic-csi.nfs): x"}))
        self.assertFalse(nas.csi_owned({"comment": "k8up restic repository"}))


if __name__ == "__main__":
    unittest.main()
