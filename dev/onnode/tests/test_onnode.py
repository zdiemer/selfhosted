"""Offline tests for onnode: argument parsing, pod state, the check-link watcher."""
import importlib.machinery
import importlib.util
import io
import os
import shlex
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("onnode", os.path.join(HERE, "..", "onnode"))
_spec = importlib.util.spec_from_loader("onnode", _loader)
onnode = importlib.util.module_from_spec(_spec)
_loader.exec_module(onnode)


class Parsing(unittest.TestCase):
    def test_string_command(self):
        a = onnode.parse(["zachd-ubuntu-2", "uptime; df -h"])
        self.assertEqual((a.target, a.command), ("zachd-ubuntu-2", ["uptime; df -h"]))

    def test_options_before_or_after_target(self):
        for argv in (["--via", "ssh", "n1", "x"], ["n1", "--via", "ssh", "x"], ["n1", "--via=ssh", "x"]):
            a = onnode.parse(argv)
            self.assertEqual((a.target, a.via, a.command), ("n1", "ssh", ["x"]), argv)

    def test_command_flags_are_not_ours(self):
        # The first word of the command ends option parsing, so `ls -la` keeps
        # its flags and `-f` inside a command is not read as --file.
        a = onnode.parse(["n1", "ls", "-la", "-f", "/"])
        self.assertEqual(a.command, ["ls", "-la", "-f", "/"])
        self.assertIsNone(a.file)

    def test_double_dash(self):
        a = onnode.parse(["n1", "--", "--weird-binary", "x"])
        self.assertEqual(a.command, ["--weird-binary", "x"])

    def test_file_and_stdin(self):
        self.assertEqual(onnode.parse(["n1", "-f", "-"]).file, "-")
        self.assertEqual(onnode.parse(["-f", "s.sh", "n1"]).file, "s.sh")

    def test_file_feeds_a_named_command(self):
        a = onnode.parse(["n1", "-f", os.devnull, "--", "python3", "-"])
        mode, cmd, stdin = onnode.build_command(a)
        self.assertEqual((mode, cmd), ("cmdin", "python3 -"))
        stdin.close()
        self.assertEqual(onnode.ssh_argv("n1", "cmdin", cmd), ["tailscale", "ssh", "root@n1", "python3 -"])

    def test_numbers_and_errors(self):
        self.assertEqual(onnode.parse(["n1", "--check-wait", "30", "x"]).check_wait, 30)
        for bad in (["--bogus", "n1"], ["n1", "--via", "telnet", "x"], ["n1", "--unit"],
                    ["n1", "--start-timeout", "soon", "x"]):
            with self.assertRaises(SystemExit, msg=bad):
                onnode.parse(bad)

    def test_argv_form_is_quoted_once(self):
        a = onnode.parse(["n1", "--", "echo", "a b", "$HOME"])
        mode, cmd, _ = onnode.build_command(a)
        self.assertEqual(mode, "cmd")
        self.assertEqual(shlex.split(cmd), ["echo", "a b", "$HOME"])

    def test_unit_wraps_in_systemd_run(self):
        a = onnode.parse(["n1", "--unit", "fix-1", "apt-get update"])
        _, cmd, _ = onnode.build_command(a)
        argv = shlex.split(cmd.split(" && ")[0])
        self.assertEqual(argv[:2], ["systemd-run", "--unit=fix-1"])
        self.assertEqual(argv[-3:], ["/bin/bash", "-c", "apt-get update"])

    def test_unit_name_is_checked(self):
        with self.assertRaises(SystemExit):
            onnode.unit_command("x; rm -rf /", "true")

    def test_no_command_without_tty_refuses(self):
        a = onnode.parse(["n1"])
        with mock.patch.object(onnode.sys, "stdin", io.StringIO("")), \
             mock.patch.object(onnode.sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                onnode.build_command(a)


def pod(phase="Running", reason="", ready=True, waiting=None, terminated=False, deleting=False):
    cs = {"state": {}}
    if waiting:
        cs["state"]["waiting"] = {"reason": waiting, "message": "nope"}
    if terminated:
        cs["state"]["terminated"] = {"exitCode": 0}
    p = {"metadata": {}, "status": {
        "phase": phase, "reason": reason,
        "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
        "containerStatuses": [cs]}}
    if deleting:
        p["metadata"]["deletionTimestamp"] = "now"
    return p


class PodState(unittest.TestCase):
    def test_states(self):
        self.assertEqual(onnode.classify(pod()), "ready")
        self.assertEqual(onnode.classify(pod(phase="Pending", ready=False)), "wait")
        self.assertEqual(onnode.classify(pod(phase="Succeeded", ready=False)), "gone")
        self.assertEqual(onnode.classify(pod(terminated=True, ready=False)), "gone")
        self.assertEqual(onnode.classify(pod(deleting=True)), "gone")

    def test_full_node_falls_back(self):
        # ubuntu-1 at its pod limit, 2026-12-26: the reason that made debug pods useless.
        with self.assertRaisesRegex(onnode.Fallback, "OutOfpods"):
            onnode.classify(pod(phase="Failed", reason="OutOfpods", ready=False))

    def test_pull_failure_falls_back(self):
        with self.assertRaisesRegex(onnode.Fallback, "ImagePullBackOff"):
            onnode.classify(pod(phase="Pending", ready=False, waiting="ImagePullBackOff"))

    def test_plain_failure_is_recreated_not_fallback(self):
        self.assertEqual(onnode.classify(pod(phase="Failed", reason="DeadlineExceeded", ready=False)), "gone")

    def test_manifest(self):
        m = onnode.pod_manifest("zachd-ubuntu-3")
        spec = m["spec"]
        self.assertEqual(m["metadata"]["namespace"], "kube-system")
        self.assertEqual(spec["nodeName"], "zachd-ubuntu-3")
        self.assertTrue(spec["hostPID"] and spec["hostNetwork"])
        self.assertEqual(spec["tolerations"], [{"operator": "Exists"}])
        c = spec["containers"][0]
        self.assertTrue(c["securityContext"]["privileged"])
        self.assertNotIn("resources", c)  # BestEffort: nothing for the kubelet to refuse
        self.assertLessEqual(len(onnode.pod_name("x" * 80)), 63)


class LinkWatching(unittest.TestCase):
    PROMPT = (b"# Tailscale SSH requires an additional check.\n"
              b"# To authenticate, visit: https://login.tailscale.com/a/1a2b3c4d5e\n")

    def watch(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        out = io.BytesIO()
        err = io.StringIO()
        w = onnode.LinkWatch(None, out, "zachd-ubuntu-2", 900)
        env = mock.patch.dict(os.environ, {"WORKSPACE_SCRATCH": tmp})
        env.start()
        self.addCleanup(env.stop)
        se = mock.patch.object(onnode.sys, "stderr", err)
        se.start()
        self.addCleanup(se.stop)
        return w, out, err, tmp

    def test_link_found_and_announced(self):
        w, out, err, tmp = self.watch()
        w.feed(self.PROMPT)
        self.assertEqual(w.link, "https://login.tailscale.com/a/1a2b3c4d5e")
        self.assertEqual(out.getvalue(), self.PROMPT)  # passed through untouched
        self.assertIn("NEEDS THE OWNER", err.getvalue())
        with open(os.path.join(tmp, "onnode", "zachd-ubuntu-2.link")) as f:
            self.assertEqual(f.read().strip(), w.link)

    def test_link_split_across_reads(self):
        # Never announce a half-read link: wait for the byte after it.
        w, _, err, _ = self.watch()
        w.feed(self.PROMPT[:80])
        self.assertIsNone(w.link)
        w.feed(self.PROMPT[80:])
        self.assertEqual(w.link, "https://login.tailscale.com/a/1a2b3c4d5e")
        self.assertEqual(err.getvalue().count("NEEDS THE OWNER"), 1)

    def test_announced_once(self):
        w, _, err, _ = self.watch()
        w.feed(self.PROMPT)
        w.feed(self.PROMPT)
        self.assertEqual(err.getvalue().count("NEEDS THE OWNER"), 1)

    def test_ordinary_output_is_quiet(self):
        w, _, err, _ = self.watch()
        w.feed(b"Warning: see https://tailscale.com/kb/1193 for details\n")
        self.assertIsNone(w.link)
        self.assertEqual(err.getvalue(), "")


class ExecArgv(unittest.TestCase):
    def test_stdin_only_when_there_is_some(self):
        # Without -i, kubectl exec hands the host command an empty stdin; that
        # once made `-f step.py -- python3 -` succeed silently, doing nothing.
        flags = {m: onnode.exec_argv("p", m, "x")[4] for m in ("cmd", "stdin", "cmdin", "shell")}
        self.assertEqual(flags["stdin"], "-i")
        self.assertEqual(flags["cmdin"], "-i")
        self.assertEqual(flags["shell"], "-it")
        self.assertEqual(flags["cmd"], "p")

    def test_command_is_a_separate_argument(self):
        argv = onnode.exec_argv("p", "cmd", "echo '$x'; rm -i y", "xterm")
        self.assertEqual(argv[-4:], ["onnode", "echo '$x'; rm -i y", "cmd", "xterm"])


class SshArgv(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(onnode.ssh_argv("n1", "cmd", "uptime"), ["tailscale", "ssh", "root@n1", "uptime"])
        self.assertEqual(onnode.ssh_argv("n1", "stdin", None), ["tailscale", "ssh", "root@n1", "bash", "-s"])
        self.assertEqual(onnode.ssh_argv("n1", "shell", None), ["tailscale", "ssh", "root@n1"])


if __name__ == "__main__":
    unittest.main()
