import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib"
sys.path.insert(0, str(LIB))
import helm_post_renderer


def fake_helm(directory: Path, version: str, plugins: str) -> str:
    """A `helm` that answers only the two calls the helper makes."""
    path = directory / "helm"
    path.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        case "$1" in
          version) printf '%s' '{version}' ;;
          env) printf '%s\\n' "${{HELM_PLUGINS:-{plugins}}}" ;;
          *) exit 64 ;;
        esac
    """))
    path.chmod(0o755)
    return str(path)


class HelmPostRenderer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.script = self.tmp / "chart" / "post-render.py"
        self.script.parent.mkdir()
        self.script.write_text("#!/bin/sh\ncat\n")
        self.script.chmod(0o755)
        self.env = {"XDG_CACHE_HOME": str(self.tmp / "cache"), "PATH": os.environ["PATH"]}

    def test_helm3_passes_the_executable_path(self):
        helm = fake_helm(self.tmp, "v3.20.0", "/home/u/.local/share/helm/plugins")
        argv, env = helm_post_renderer.args(self.script, helm=helm, env=self.env)
        self.assertEqual(argv, ["--post-renderer", str(self.script)])
        self.assertNotIn("HELM_PLUGINS", env)

    def test_helm4_passes_a_plugin_that_runs_the_script(self):
        helm = fake_helm(self.tmp, "v4.3.3", "/home/u/.local/share/helm/plugins")
        argv, env = helm_post_renderer.args(self.script, helm=helm, env=self.env)
        self.assertEqual(argv[0], "--post-renderer")
        name = argv[1]
        self.assertTrue(name.startswith("selfhosted-chart-"))
        root, rest = env["HELM_PLUGINS"].split(os.pathsep, 1)
        self.assertEqual(rest, "/home/u/.local/share/helm/plugins")
        manifest = (Path(root) / name / "plugin.yaml").read_text()
        self.assertIn("type: postrenderer/v1", manifest)
        self.assertIn(f"name: {name}\n", manifest)
        self.assertIn(f"command: {self.script}", manifest)

    def test_helm4_is_idempotent_and_distinct_per_path(self):
        helm = fake_helm(self.tmp, "v4.3.3", "")
        a, env1 = helm_post_renderer.args(self.script, helm=helm, env=self.env)
        b, env2 = helm_post_renderer.args(self.script, helm=helm, env=env1)
        self.assertEqual(a, b)
        self.assertEqual(env1["HELM_PLUGINS"], env2["HELM_PLUGINS"])
        other = self.tmp / "other" / "chart" / "post-render.py"
        other.parent.mkdir(parents=True)
        other.write_text("#!/bin/sh\ncat\n")
        other.chmod(0o755)
        c, _ = helm_post_renderer.args(other, helm=helm, env=self.env)
        self.assertNotEqual(a[1], c[1])

    def test_refuses_a_non_executable_script(self):
        self.script.chmod(self.script.stat().st_mode & ~(stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
        helm = fake_helm(self.tmp, "v4.3.3", "")
        with self.assertRaises(RuntimeError):
            helm_post_renderer.args(self.script, helm=helm, env=self.env)

    def test_cli_output_evals_in_bash(self):
        fake_helm(self.tmp, "v4.3.3", "")
        env = dict(self.env, PATH=f"{self.tmp}{os.pathsep}{os.environ['PATH']}")
        out = subprocess.run(
            ["bash", "-c", ('PR="$(python3 "$1" "$2")" || exit 1; eval "$PR"; '
                            'printf "%s\\n" "$HELM_PLUGINS" "${HELM_POST_RENDER_ARGS[@]}"'),
             "_", str(LIB / "helm_post_renderer.py"), str(self.script)],
            check=True, capture_output=True, text=True, env=env).stdout.splitlines()
        self.assertEqual(out[1], "--post-renderer")
        self.assertTrue(out[2].startswith("selfhosted-chart-"))
        self.assertTrue(out[0].endswith("helm-postrenderers"))


if __name__ == "__main__":
    unittest.main()
