"""Offline tests for preview: the objects it creates and the names it derives."""
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("preview", os.path.join(HERE, "..", "preview"))
_spec = importlib.util.spec_from_loader("preview", _loader)
pv = importlib.util.module_from_spec(_spec)
_loader.exec_module(pv)

CFG = {
    "hostTemplate": "pv-{name}.zachd.duckdns.org",
    "registry": "registry.example", "repositoryPrefix": "zdiemer/preview",
    "middleware": "preview-preview-forwardauth@kubernetescrd", "devdbNamespace": "devdb",
    "defaults": {"ttl": "24h", "maxTtl": "7d", "cpu": "100m", "memory": "256Mi",
                 "memoryLimit": "1Gi", "port": 80},
    "avoidNodes": ["laptop"], "priorityClassName": "batch-worker",
}
SRC = {"repo": "diemer.codes", "branch": "topo-sf", "sha": "abc123def456", "dirty": True}


def build(env=None, health=None):
    doc = pv.manifests(CFG, name="topo", image="registry.example/zdiemer/preview/topo:abc", port=8080,
                       env=env or {}, ttl=3600, cpu="100m", memory="256Mi", memory_limit="1Gi",
                       health=health, src=SRC, now=1000)
    return {i["kind"]: i for i in doc["items"]}


class Ingress(unittest.TestCase):
    def test_passes_ingress_policy(self):
        # infra/ingress-policy rejects an Ingress without these at admission.
        ing = build()["Ingress"]
        an = ing["metadata"]["annotations"]
        self.assertEqual(ing["spec"]["ingressClassName"], "traefik")
        self.assertEqual(an["traefik.ingress.kubernetes.io/router.entrypoints"], "websecure")
        self.assertEqual(an["traefik.ingress.kubernetes.io/router.tls"], "true")

    def test_always_behind_authelia(self):
        an = build()["Ingress"]["metadata"]["annotations"]
        self.assertEqual(an["traefik.ingress.kubernetes.io/router.middlewares"],
                         "preview-preview-forwardauth@kubernetescrd")
        self.assertNotIn("ingress.zachd/public-unauthenticated", an)

    def test_host_is_one_label_under_the_wildcard(self):
        ing = build()["Ingress"]
        self.assertEqual(ing["spec"]["rules"][0]["host"], "pv-topo.zachd.duckdns.org")
        self.assertEqual(ing["spec"]["tls"][0]["hosts"], ["pv-topo.zachd.duckdns.org"])


class Workload(unittest.TestCase):
    def test_env_only_in_secret(self):
        objs = build(env={"FOO": "bar", "DATABASE_URL": "postgresql://u:pw@h/db"})
        self.assertEqual(objs["Secret"]["stringData"]["DATABASE_URL"], "postgresql://u:pw@h/db")
        self.assertNotIn("pw@h", str(objs["Deployment"]))
        c = objs["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(c["envFrom"], [{"secretRef": {"name": "pv-topo-env"}}])

    def test_env_change_rolls_the_pod(self):
        # Env lives in a Secret, which does not restart pods by itself.
        a = build(env={"A": "1"})["Deployment"]["spec"]["template"]["metadata"]["annotations"]
        b = build(env={"A": "2"})["Deployment"]["spec"]["template"]["metadata"]["annotations"]
        self.assertNotEqual(a, b)
        self.assertEqual(a, build(env={"A": "1"})["Deployment"]["spec"]["template"]["metadata"]["annotations"])

    def test_probe(self):
        c = build()["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertIn("tcpSocket", c["readinessProbe"])
        c = build(health="/healthz")["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(c["readinessProbe"]["httpGet"]["path"], "/healthz")

    def test_no_token_no_escalation(self):
        spec = build()["Deployment"]["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertFalse(spec["containers"][0]["securityContext"]["allowPrivilegeEscalation"])
        self.assertEqual(spec["priorityClassName"], "batch-worker")

    def test_every_object_labelled_and_expiring(self):
        for kind, obj in build().items():
            self.assertEqual(obj["metadata"]["labels"][pv.LABEL], "topo", kind)
            self.assertEqual(obj["metadata"]["annotations"][pv.EXPIRES], "4600", kind)

    def test_service_port_80(self):
        # The in-cluster URL has no port, so the Service must listen on 80.
        port = build()["Service"]["spec"]["ports"][0]
        self.assertEqual((port["port"], port["targetPort"]), (80, "http"))

    def test_source_annotation(self):
        an = build()["Deployment"]["metadata"]["annotations"]
        self.assertEqual(an["preview.zachd/source"], "diemer.codes topo-sf abc123def456+dirty")


class Names(unittest.TestCase):
    def test_valid(self):
        for ok in ("a", "diemer-codes-topo-sf", "a" * 40):
            self.assertTrue(pv.NAME_RE.match(ok), ok)

    def test_invalid(self):
        for bad in ("A", "1a", "a-", "a.b", "a" * 41):
            self.assertFalse(pv.NAME_RE.match(bad), bad)

    def test_slug_and_tag(self):
        self.assertEqual(pv.slug("diemer.codes", 20), "diemer-codes")
        self.assertEqual(pv.slug("feature/Topo_SF!", 39), "feature-topo-sf")
        self.assertEqual(pv.image_tag(SRC, now=5), "abc123def456-d5")
        self.assertEqual(pv.image_tag(dict(SRC, dirty=False)), "abc123def456")
        self.assertEqual(pv.image_tag(dict(SRC, sha=""), now=5), "t5")

    def test_default_name_fits(self):
        with tempfile.TemporaryDirectory() as d:
            os.system(f"git -C {d} init -q -b feature/a-very-long-branch-name-for-testing-limits 2>/dev/null")
            name = pv.default_name(d)
            self.assertTrue(pv.NAME_RE.match(name), name)

    def test_detect_port(self):
        with tempfile.NamedTemporaryFile("w", suffix="Dockerfile", delete=False) as f:
            f.write("FROM x\nEXPOSE 8080/tcp\nEXPOSE 9000\n")
        try:
            self.assertEqual(pv.detect_port(f.name), 8080)
        finally:
            os.unlink(f.name)
        self.assertIsNone(pv.detect_port("/nonexistent"))


if __name__ == "__main__":
    unittest.main()
