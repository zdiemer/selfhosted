import importlib.util
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALLED = pathlib.Path("/usr/local/lib/node_modules/happy")

spec = importlib.util.spec_from_file_location("patch_happy_steer", ROOT / "happy-steer" / "patch-happy-steer.py")
steer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(steer)


def bundle(logger):
    """A stand-in claudeRemote bundle: every edit target once, with this logger name."""
    parts = [old.replace("logger.debug(", logger + ".debug(") for old, _ in steer.EDITS]
    return "\n".join(parts) + "\n"


class HappySteerPatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        (self.root / "dist").mkdir()
        (self.root / "package.json").write_text('{"version":"1.2.5"}')

    def write_bundles(self):
        (self.root / "dist" / "index-esm.mjs").write_text(bundle("logger"))
        (self.root / "dist" / "index-cjs.cjs").write_text(bundle("api.logger"))
        # A chunk without claudeRemote is left alone.
        (self.root / "dist" / "index-other.mjs").write_text("export {};\n")

    def test_patches_both_bundles_with_their_own_logger_and_is_idempotent(self):
        self.write_bundles()
        steer.patch(self.root)
        once = {f.name: f.read_text() for f in (self.root / "dist").iterdir()}
        steer.patch(self.root)
        self.assertEqual(once, {f.name: f.read_text() for f in (self.root / "dist").iterdir()})
        esm, cjs = once["index-esm.mjs"], once["index-cjs.cjs"]
        for source in (esm, cjs):
            self.assertIn(steer.MARKER, source)
            self.assertIn("next = await opts.nextMessage(pumpAbort.signal);", source)
            self.assertNotIn("opts.nextMessage().then(", source)
        self.assertIn('api.logger.debug("[claudeRemote] steer: holding slash command', cjs)
        self.assertNotIn("api.logger", esm)
        self.assertEqual(once["index-other.mjs"], "export {};\n")

    def test_refuses_other_versions(self):
        self.write_bundles()
        (self.root / "package.json").write_text('{"version":"1.2.6"}')
        with self.assertRaises(RuntimeError):
            steer.patch(self.root)

    def test_refuses_a_moved_edit_and_writes_nothing(self):
        self.write_bundles()
        esm = self.root / "dist" / "index-esm.mjs"
        esm.write_text(esm.read_text().replace("opts.nextMessage().then(", "opts.next().then("))
        before = esm.read_text()
        with self.assertRaises(RuntimeError):
            steer.patch(self.root)
        self.assertEqual(before, esm.read_text())
        self.assertNotIn(steer.MARKER, (self.root / "dist" / "index-cjs.cjs").read_text())

    def test_requires_both_bundles(self):
        (self.root / "dist" / "index-esm.mjs").write_text(bundle("logger"))
        with self.assertRaises(RuntimeError):
            steer.patch(self.root)

    @unittest.skipUnless((INSTALLED / "dist").is_dir() and shutil.which("node"), "needs the installed Happy package")
    def test_real_install_patches_and_parses(self):
        shutil.rmtree(self.root / "dist")
        shutil.copytree(INSTALLED / "dist", self.root / "dist")
        shutil.copy(INSTALLED / "package.json", self.root / "package.json")
        steer.patch(self.root)
        patched = [f for f in (self.root / "dist").glob("index-*") if steer.MARKER in f.read_text()]
        self.assertEqual(len(patched), 2)
        for file in patched:
            subprocess.run(["node", "--check", str(file)], check=True)


if __name__ == "__main__":
    unittest.main()
