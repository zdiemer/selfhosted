"""Offline tests for win: keystrokes, pointer maths, paths, the input lease."""
import base64
import importlib.machinery
import importlib.util
import io
import os
import tarfile
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("win", os.path.join(HERE, "..", "win"))
_spec = importlib.util.spec_from_loader("win", _loader)
win = importlib.util.module_from_spec(_spec)
_loader.exec_module(win)


def keys(events):
    """[(qcode, down), ...] from an event list."""
    return [(e["data"]["key"]["data"], e["data"]["down"]) for e in events]


class Typing(unittest.TestCase):
    def test_shifted_symbols_hold_shift(self):
        # The bug this tool exists for: `virsh send-key` without shift typed
        # `$` as 4 and `(` as 9, so PowerShell got "4PSVersionTable".
        (dollar,) = win.text_events("$")
        self.assertEqual(keys(dollar), [("shift", True), ("4", True), ("4", False), ("shift", False)])
        (paren,) = win.text_events("(")
        self.assertEqual(keys(paren)[1], ("9", True))
        self.assertEqual(keys(paren)[0], ("shift", True))

    def test_plain_characters_have_no_shift(self):
        for ch, q in (("a", "a"), ("7", "7"), (" ", "spc"), ("\\", "backslash"), ("-", "minus"), (".", "dot")):
            (ev,) = win.text_events(ch)
            self.assertEqual(keys(ev), [(q, True), (q, False)], ch)

    def test_upper_case(self):
        (ev,) = win.text_events("Q")
        self.assertEqual(keys(ev), [("shift", True), ("q", True), ("q", False), ("shift", False)])

    def test_every_printable_ascii_has_a_key(self):
        for c in range(32, 127):
            self.assertIsNotNone(win.char_keys(chr(c)), repr(chr(c)))

    def test_newline_is_enter(self):
        self.assertEqual(keys(win.text_events("\n")[0])[0], ("ret", True))
        self.assertEqual(len(win.text_events("a\r\nb")), 3)

    def test_non_ascii_points_at_paste(self):
        with self.assertRaisesRegex(ValueError, "--paste"):
            win.text_events("café")


class Combos(unittest.TestCase):
    def test_press_in_order_release_in_reverse(self):
        self.assertEqual(keys(win.combo_events("ctrl+alt+delete")), [
            ("ctrl", True), ("alt", True), ("delete", True),
            ("delete", False), ("alt", False), ("ctrl", False)])

    def test_aliases(self):
        self.assertEqual(keys(win.combo_events("win+r"))[0], ("meta_l", True))
        self.assertEqual(keys(win.combo_events("Enter")), [("ret", True), ("ret", False)])
        self.assertEqual(keys(win.combo_events("f5"))[0], ("f5", True))

    def test_plus_key_itself(self):
        # "ctrl+=" and a literal "+" as the last part must not be split away.
        self.assertEqual(keys(win.combo_events("ctrl+="))[1], ("equal", True))

    def test_unknown(self):
        with self.assertRaises(ValueError):
            win.combo_events("hyper+x")


class Pointer(unittest.TestCase):
    def test_corners_map_to_axis_ends(self):
        evs = win.pointer_events(0, 0, (1280, 800))
        self.assertEqual([e["data"]["value"] for e in evs], [0, 0])
        evs = win.pointer_events(1279, 799, (1280, 800))
        self.assertEqual([e["data"]["value"] for e in evs], [32767, 32767])

    def test_middle(self):
        x, y = (e["data"]["value"] for e in win.pointer_events(640, 400, (1280, 800)))
        self.assertAlmostEqual(x, 32767 * 640 / 1279, delta=1)
        self.assertAlmostEqual(y, 32767 * 400 / 799, delta=1)

    def test_off_screen(self):
        with self.assertRaises(ValueError):
            win.pointer_events(1280, 10, (1280, 800))


class Paths(unittest.TestCase):
    def test_relative_goes_under_agent_dir(self):
        self.assertEqual(win.remote_path("out/log.txt"), "C:\\agent\\out\\log.txt")
        self.assertEqual(win.remote_path("."), "C:\\agent")

    def test_absolute_kept(self):
        self.assertEqual(win.remote_path("D:/provision.ps1"), "D:\\provision.ps1")
        self.assertEqual(win.remote_path("C:\\Users\\zach"), "C:\\Users\\zach")
        self.assertEqual(win.remote_path("\\\\server\\share\\x"), "\\\\server\\share\\x")

    def test_ps_quote(self):
        self.assertEqual(win.ps_quote("it's"), "'it''s'")


class PowerShell(unittest.TestCase):
    def test_wrapper_names_the_function(self):
        w = win.ps_wrapper("Write-Error boom")
        self.assertIn("function win {\nWrite-Error boom\n}\nwin", w)
        self.assertIn("$ProgressPreference = 'SilentlyContinue'", w)
        self.assertTrue(w.rstrip().endswith("exit 0"))

    def test_encoded_command_is_utf16le(self):
        self.assertEqual(base64.b64decode(win.encode_ps("hi")).decode("utf-16-le"), "hi")

    def test_clixml_stripped(self):
        raw = ('#< CLIXML\r\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
               '<S S="Error">boom &amp; bust_x000D__x000A_</S></Objs>')
        self.assertEqual(win.strip_clixml(raw), "boom & bust\r\n")
        self.assertEqual(win.strip_clixml("plain"), "plain")

    def test_user_task_runs_as_user_and_cleans_up(self):
        s = win.user_task_script("Get-Clipboard", "WIN11\\zach", wait=True, timeout=30)
        self.assertIn("$u = 'WIN11\\zach'", s)
        self.assertIn("-LogonType Interactive", s)
        self.assertIn("Unregister-ScheduledTask -TaskName $n", s)
        self.assertIn("'Get-Clipboard'", s)


class Lease(unittest.TestCase):
    def lease(self, who, age, duration=600):
        t = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(time.time() - age))
        return {"spec": {"holderIdentity": who, "renewTime": t, "leaseDurationSeconds": duration}}

    def test_free(self):
        self.assertEqual(win.lease_verdict(None, "me", time.time())[0], "take")

    def test_mine_renews(self):
        self.assertEqual(win.lease_verdict(self.lease("me", 30), "me", time.time())[0], "renew")

    def test_someone_else_refuses(self):
        v, who, age = win.lease_verdict(self.lease("other", 30), "me", time.time())
        self.assertEqual((v, who), ("refuse", "other"))
        self.assertAlmostEqual(age, 30, delta=3)

    def test_force_takes(self):
        self.assertEqual(win.lease_verdict(self.lease("other", 30), "me", time.time(), force=True)[0], "take")

    def test_expired_takes(self):
        self.assertEqual(win.lease_verdict(self.lease("other", 700), "me", time.time())[0], "take")


class Transport(unittest.TestCase):
    def test_virsh_line_has_no_single_quote(self):
        line = win.Guest._line("qemu-agent-command", {"arguments": {"path": "C:\\it's"}})
        body = line.split(" '", 1)[1][:-1]
        self.assertNotIn("'", body)
        self.assertIn("\\u0027", body)
        self.assertIn("--timeout", line)

    def test_png_size(self):
        hdr = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (1280).to_bytes(4, "big") + (800).to_bytes(4, "big")
        self.assertEqual(win.png_size(hdr), (1280, 800))
        self.assertIsNone(win.png_size(b"P6 1280 800"))

    def test_safe_extract_refuses_escape(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            data = b"x"
            info = tarfile.TarInfo("../escape.txt")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                win.safe_extract(buf.getvalue(), d)


if __name__ == "__main__":
    unittest.main()
