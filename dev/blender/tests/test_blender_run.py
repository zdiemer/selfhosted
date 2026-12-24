"""Offline tests for blender-run: the Job it builds and the results it accepts."""
import argparse
import importlib.machinery
import importlib.util
import io
import os
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("blender_run", os.path.join(HERE, "..", "blender-run"))
_spec = importlib.util.spec_from_loader("blender_run", _loader)
br = importlib.util.module_from_spec(_spec)
_loader.exec_module(br)

CFG = {
    "image": "registry.example/blender:5.2.6-1", "imagePullPolicy": "IfNotPresent",
    "workClaim": "blender-work", "filesDeployment": "blender-files", "retentionDays": 7,
    "jobs": {"cpu": 8, "memory": "8Gi", "timeout": "2h", "ttlAfterFinished": 86400,
             "tmpSize": "20Gi", "preferNodes": ["a", "b"], "avoidNodes": ["laptop"],
             "gpu": {"resource": "nvidia.com/gpu", "runtimeClassName": "nvidia",
                     "cyclesDevice": "OPTIX"}},
}


def opts(**kw):
    base = dict(cpu=None, mem=None, gpu=False, node=None, timeout=None, image=None,
                no_xvfb=False)
    base.update(kw)
    return argparse.Namespace(**base)


def container(job):
    return job["spec"]["template"]["spec"]["containers"][0]


class BuildJob(unittest.TestCase):
    def test_defaults(self):
        job = br.build_job(CFG, "20261224-120000-abcd", ["s.blend", "-f", "1"], opts())
        c = container(job)
        self.assertEqual(c["args"][:5], ["-b", "-t", "8", "--python-exit-code", "3"])
        self.assertEqual(c["args"][5:], ["s.blend", "-f", "1"])
        self.assertEqual(c["resources"]["requests"]["cpu"], "8")
        self.assertNotIn("cpu", c["resources"]["limits"])
        self.assertEqual(job["spec"]["activeDeadlineSeconds"], 7200)
        self.assertEqual(job["spec"]["backoffLimit"], 0)
        mount = c["volumeMounts"][0]
        self.assertEqual((mount["mountPath"], mount["subPath"]), ("/job", "20261224-120000-abcd"))

    def test_restricted_psa_fields(self):
        spec = br.build_job(CFG, "20261224-120000-abcd", ["x"], opts())["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertTrue(spec["securityContext"]["runAsNonRoot"])
        sc = container({"spec": {"template": {"spec": spec}}})["securityContext"]
        self.assertEqual(sc["capabilities"]["drop"], ["ALL"])
        self.assertFalse(sc["allowPrivilegeEscalation"])

    def test_gpu_inserts_cycles_device_after_existing_separator(self):
        job = br.build_job(CFG, "20261224-120000-abcd",
                           ["s.blend", "-f", "1", "--", "--my-arg"], opts(gpu=True))
        c = container(job)
        self.assertEqual(c["args"][-4:], ["--", "--cycles-device", "OPTIX", "--my-arg"])
        self.assertEqual(c["resources"]["limits"]["nvidia.com/gpu"], "1")
        self.assertEqual(job["spec"]["template"]["spec"]["runtimeClassName"], "nvidia")

    def test_gpu_adds_separator(self):
        c = container(br.build_job(CFG, "20261224-120000-abcd", ["s.blend"], opts(gpu=True)))
        self.assertEqual(c["args"][-3:], ["--", "--cycles-device", "OPTIX"])

    def test_node_pin_replaces_avoid_list(self):
        aff = br.build_job(CFG, "20261224-120000-abcd", ["x"], opts(node="b"))[
            "spec"]["template"]["spec"]["affinity"]["nodeAffinity"]
        expr = aff["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0][
            "matchExpressions"][0]
        self.assertEqual((expr["operator"], expr["values"]), ("In", ["b"]))


class Parsing(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(br.parse_duration("90s"), 90)
        self.assertEqual(br.parse_duration("30m"), 1800)
        self.assertEqual(br.parse_duration("600"), 600)
        with self.assertRaises(br.Fail):
            br.parse_duration("soon")

    def test_quantity(self):
        self.assertEqual(br.quantity("31600m"), 31.6)
        self.assertEqual(br.quantity("8Gi"), 8 * 2**30)
        self.assertGreater(br.quantity("100Gi"), br.quantity("80Gi"))

    def test_id(self):
        self.assertTrue(br.ID_RE.match(br.new_id()))
        for bad in ("../etc", "20261224-120000-abcd; rm -rf /", ""):
            with self.assertRaises(br.Fail):
                br.check_id(bad)


class SafeExtract(unittest.TestCase):
    def archive(self, members):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name, kind in members:
                ti = tarfile.TarInfo(name)
                if kind == "file":
                    ti.size = 2
                    tar.addfile(ti, io.BytesIO(b"ok"))
                elif kind == "symlink":
                    ti.type, ti.linkname = tarfile.SYMTYPE, "/etc/passwd"
                    tar.addfile(ti)
        buf.seek(0)
        return buf

    def test_keeps_regular_files_and_drops_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            n = br.safe_extract(self.archive([
                ("proj/out/f_01.png", "file"),
                ("../escape", "file"),
                ("/abs", "file"),
                ("link", "symlink"),
            ]), d)
            self.assertEqual(n, 1)
            self.assertTrue(os.path.isfile(os.path.join(d, "proj/out/f_01.png")))
            self.assertFalse(os.path.lexists(os.path.join(d, "link")))
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(d), "escape")))


if __name__ == "__main__":
    unittest.main()
