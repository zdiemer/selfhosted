"""Offline tests for dev-db: the objects it creates and the inputs it accepts."""
import importlib.machinery
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("dev_db", os.path.join(HERE, "..", "dev-db"))
_spec = importlib.util.spec_from_loader("dev_db", _loader)
db = importlib.util.module_from_spec(_spec)
_loader.exec_module(db)

CFG = {
    "engines": {
        "postgres": {"image": {"repository": "postgres", "tag": "17.12-alpine"},
                     "versionTag": "{version}-alpine", "uid": 70, "port": 5432},
        "mariadb": {"image": {"repository": "mariadb", "tag": "11.4.13"},
                    "versionTag": "{version}", "uid": 999, "port": 3306},
        "redis": {"image": {"repository": "redis", "tag": "7.4.12-alpine"},
                  "versionTag": "{version}-alpine", "uid": 999, "port": 6379},
    },
    "defaults": {"ttl": "24h", "maxTtl": "7d", "cpu": "250m", "memory": "512Mi",
                 "memoryLimit": "2Gi", "size": "10Gi", "user": "dev", "database": "dev"},
    "avoidNodes": ["laptop"],
    "priorityClassName": "batch-worker",
}


def build(engine="postgres", version=None, ttl=3600):
    doc = db.manifests(CFG, name="t1", engine=engine, version=version, ttl=ttl, cpu="250m",
                       memory="512Mi", memory_limit="2Gi", size="10Gi", password="pw", now=1000)
    return {i["kind"]: i for i in doc["items"]}


class Durations(unittest.TestCase):
    def test_units(self):
        self.assertEqual(db.parse_duration("30m"), 1800)
        self.assertEqual(db.parse_duration("24h"), 86400)
        self.assertEqual(db.parse_duration("7d"), 604800)

    def test_rejects_garbage(self):
        for bad in ("", "1", "1w", "-1h", "1.5h", "h"):
            with self.assertRaises(ValueError):
                db.parse_duration(bad)


class Names(unittest.TestCase):
    def test_valid(self):
        for ok in ("a", "talaria-pg", "x1", "a" * 40):
            self.assertTrue(db.NAME_RE.match(ok), ok)

    def test_invalid(self):
        # Every name becomes devdb-<name> in a Service, so it must be a DNS label.
        for bad in ("A", "1abc", "-a", "a-", "a_b", "a.b", "a" * 41):
            self.assertFalse(db.NAME_RE.match(bad), bad)


class Manifests(unittest.TestCase):
    def test_restricted_pod_security(self):
        # The devdb namespace enforces restricted PSA; a pod missing any of these
        # is refused at admission and `dev-db up` only sees a FailedCreate.
        pod = build()["Deployment"]["spec"]["template"]["spec"]
        sc = pod["securityContext"]
        self.assertTrue(sc["runAsNonRoot"])
        self.assertEqual(sc["runAsUser"], 70)
        self.assertEqual(sc["seccompProfile"]["type"], "RuntimeDefault")
        c = pod["containers"][0]["securityContext"]
        self.assertFalse(c["allowPrivilegeEscalation"])
        self.assertEqual(c["capabilities"]["drop"], ["ALL"])
        self.assertFalse(pod["automountServiceAccountToken"])

    def test_expiry_annotation_is_epoch(self):
        # The janitor compares it with `date +%s` in busybox sh.
        an = build(ttl=3600)["Deployment"]["metadata"]["annotations"]
        self.assertEqual(an[db.EXPIRES], "4600")

    def test_every_object_carries_the_name_label(self):
        # `dev-db rm` and the janitor delete by this label, so anything without
        # it would be left behind.
        for kind, obj in build().items():
            self.assertEqual(obj["metadata"]["labels"][db.LABEL], "t1", kind)

    def test_password_only_in_secret(self):
        objs = build()
        self.assertEqual(objs["Secret"]["stringData"]["password"], "pw")
        env = objs["Deployment"]["spec"]["template"]["spec"]["containers"][0]["env"]
        pw = [e for e in env if e["name"] == "POSTGRES_PASSWORD"][0]
        self.assertEqual(pw["valueFrom"]["secretKeyRef"], {"name": "devdb-t1", "key": "password"})
        self.assertNotIn("pw", str(objs["Deployment"]))

    def test_version_picks_tag(self):
        c = build(version="16")["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(c["image"], "postgres:16-alpine")
        c = build()["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(c["image"], "postgres:17.12-alpine")

    def test_urls(self):
        host = "devdb-t1.devdb.svc.cluster.local"
        self.assertEqual(build()["Secret"]["stringData"]["url"],
                         f"postgresql://dev:pw@{host}:5432/dev")
        self.assertEqual(build("mariadb")["Secret"]["stringData"]["url"],
                         f"mysql://dev:pw@{host}:3306/dev")
        self.assertEqual(build("redis")["Secret"]["stringData"]["url"],
                         f"redis://:pw@{host}:6379/0")

    def test_redis_keeps_nothing(self):
        c = build("redis")["Deployment"]["spec"]["template"]["spec"]["containers"][0]
        self.assertIn("--requirepass", c["args"])
        self.assertIn("$(REDIS_PASSWORD)", c["args"])
        self.assertEqual(c["args"][c["args"].index("--appendonly") + 1], "no")

    def test_avoids_laptops(self):
        aff = build()["Deployment"]["spec"]["template"]["spec"]["affinity"]
        expr = aff["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][
            "nodeSelectorTerms"][0]["matchExpressions"][0]
        self.assertEqual((expr["operator"], expr["values"]), ("NotIn", ["laptop"]))

    def test_data_is_bounded_emptydir(self):
        vol = build()["Deployment"]["spec"]["template"]["spec"]["volumes"][0]
        self.assertEqual(vol["emptyDir"]["sizeLimit"], "10Gi")


if __name__ == "__main__":
    unittest.main()
