import importlib.util
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("workspace_janitor", ROOT / "janitor" / "workspace-janitor.py")
janitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(janitor)

HOUR = 3600
CFG = {
    "idle": {"scratch": 24 * HOUR, "worktree": 48 * HOUR, "sibling": 336 * HOUR, "build": 24 * HOUR},
    "pressure_idle": 6 * HOUR, "high_water": 0.85, "low_water": 0.70,
}
BUILD = ["dist", "build", "test-results"]


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def age(path, hours):
    """Backdate path and everything under it."""
    stamp = time.time() - hours * HOUR
    for dirpath, dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames + dirnames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp), follow_symlinks=False)
        os.utime(dirpath, (stamp, stamp))


class Workspace:
    """home/code/app (with a bare origin) and a separate scratch root."""

    def __init__(self, tmp):
        self.home = pathlib.Path(tmp) / "home"
        self.scratch = pathlib.Path(tmp) / "scratch"
        self.code = self.home / "code"
        self.repo = self.code / "app"
        origin = pathlib.Path(tmp) / "origin.git"
        for d in (self.code, self.scratch):
            d.mkdir(parents=True)
        sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(origin))
        sh(self.code, "git", "init", "-q", "-b", "main", "app")
        (self.repo / ".gitignore").write_text("/dist/\nnode_modules/\n")
        (self.repo / "app.txt").write_text("v1\n")
        sh(self.repo, "git", "add", ".")
        sh(self.repo, "git", "commit", "-qm", "init")
        sh(self.repo, "git", "remote", "add", "origin", str(origin))
        sh(self.repo, "git", "push", "-q", "origin", "main")
        self.log = []

    def worktree(self, name, branch, where=None):
        path = (where or self.repo / "node_modules" / ".work") / name
        path.parent.mkdir(parents=True, exist_ok=True)
        sh(self.repo, "git", "worktree", "add", "-q", "-b", branch, str(path))
        return path

    def sweep(self, dry_run=False, cfg=CFG):
        return janitor.sweep(str(self.home), str(self.scratch), [str(self.code)], BUILD,
                             cfg, dry_run, self.log.append)


class JanitorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.w = Workspace(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_idle_clean_worktree_is_removed_and_its_commits_survive(self):
        tree = self.w.worktree("feature", "feat/x")
        (tree / "app.txt").write_text("v2\n")
        sh(tree, "git", "commit", "-qam", "unpushed work")
        age(tree, 72)
        self.w.sweep()
        self.assertFalse(tree.exists())
        # The branch, and the unpushed commit on it, live on in the main repo.
        out = subprocess.run(["git", "-C", str(self.w.repo), "log", "-1", "--format=%s", "feat/x"],
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "unpushed work")
        listed = subprocess.run(["git", "-C", str(self.w.repo), "worktree", "list"],
                                capture_output=True, text=True).stdout
        self.assertNotIn("feature", listed)

    def test_recent_worktree_is_kept(self):
        tree = self.w.worktree("feature", "feat/x")
        age(tree, 72)
        # Read-only use still bumps nothing, but a rewrite of identical content
        # does: git stays clean, so recency is the only thing keeping it.
        os.utime(tree / "app.txt")
        self.assertEqual(subprocess.run(["git", "-C", str(tree), "status", "--porcelain"],
                                        capture_output=True, text=True).stdout, "")
        self.w.sweep()
        self.assertTrue(tree.exists())

    def test_worktree_with_untracked_or_modified_files_is_kept(self):
        for name, change in (("untracked", "new.txt"), ("modified", "app.txt")):
            tree = self.w.worktree(name, f"feat/{name}")
            (tree / change).write_text("uncommitted\n")
            age(tree, 72)
        self.w.sweep()
        self.assertTrue((self.w.repo / "node_modules/.work/untracked").exists())
        self.assertTrue((self.w.repo / "node_modules/.work/modified").exists())
        self.assertTrue(any("uncommitted or untracked" in line for line in self.w.log))

    def test_detached_worktree_on_orphan_commits_is_kept(self):
        tree = self.w.worktree("detached", "tmp")
        sh(tree, "git", "checkout", "-q", "--detach")
        (tree / "app.txt").write_text("orphan\n")
        sh(tree, "git", "commit", "-qam", "orphan")
        sh(self.w.repo, "git", "branch", "-q", "-D", "tmp")
        age(tree, 72)
        self.w.sweep()
        self.assertTrue(tree.exists())

    def test_idle_ignored_build_dir_is_removed_but_tracked_one_is_not(self):
        dist = self.w.repo / "dist"
        dist.mkdir()
        (dist / "bundle.js").write_text("x" * 10000)
        build = self.w.repo / "build"  # not in .gitignore: it is source here
        build.mkdir()
        (build / "keep.py").write_text("source\n")
        age(self.w.repo, 30)
        self.w.sweep()
        self.assertFalse(dist.exists())
        self.assertTrue(build.exists())
        self.assertTrue((self.w.repo / "app.txt").exists())

    def test_scratch_entries_follow_idle_and_git_safety(self):
        old = self.w.scratch / "old-run"
        old.mkdir()
        (old / "out.bin").write_text("x")
        recent = self.w.scratch / "live-run"
        recent.mkdir()
        (recent / "out.bin").write_text("x")
        clone = self.w.scratch / "holder" / "clone"
        sh(self.w.scratch, "git", "clone", "-q", str(self.w.repo), str(clone))
        (clone / "app.txt").write_text("local only\n")
        sh(clone, "git", "commit", "-qam", "never pushed")
        age(old, 30)
        age(self.w.scratch / "holder", 30)
        self.w.sweep()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(clone.exists(), "a nested clone with unpushed commits must survive")

    def test_scratch_worktree_goes_through_git(self):
        tree = self.w.worktree("probe", "feat/probe", where=self.w.scratch)
        age(tree, 30)
        self.w.sweep()
        self.assertFalse(tree.exists())
        listed = subprocess.run(["git", "-C", str(self.w.repo), "worktree", "list"],
                                capture_output=True, text=True).stdout
        self.assertNotIn("probe", listed)

    def _worktree_with_submodule(self):
        lib = pathlib.Path(self._tmp.name) / "lib"
        sh(self._tmp.name, "git", "init", "-q", "-b", "main", str(lib))
        (lib / "lib.txt").write_text("lib\n")
        sh(lib, "git", "add", ".")
        sh(lib, "git", "commit", "-qm", "lib")
        sh(self.w.repo, "git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "vendor/lib")
        sh(self.w.repo, "git", "commit", "-qm", "add submodule")
        tree = self.w.worktree("with-sub", "feat/sub", where=self.w.repo / ".dev" / "worktree")
        sh(tree, "git", "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
        return tree

    def test_clean_worktree_with_submodule_is_removed(self):
        tree = self._worktree_with_submodule()
        self.assertEqual(janitor.checkout_kind(tree / "vendor" / "lib"), "submodule")
        age(tree, 72)
        self.w.sweep()
        self.assertFalse(tree.exists())

    def test_worktree_whose_submodule_has_unpushed_commits_is_kept(self):
        tree = self._worktree_with_submodule()
        sub = tree / "vendor" / "lib"
        sh(sub, "git", "checkout", "-q", "-b", "local")
        (sub / "lib.txt").write_text("only here\n")
        sh(sub, "git", "commit", "-qam", "unpushed in submodule")
        sh(tree, "git", "add", "vendor/lib")
        sh(tree, "git", "commit", "-qm", "bump submodule")
        age(tree, 72)
        self.w.sweep()
        self.assertTrue(tree.exists())
        self.assertTrue(any("unpushed commits" in line for line in self.w.log))

    def test_dry_run_deletes_nothing(self):
        tree = self.w.worktree("feature", "feat/x")
        age(tree, 72)
        self.w.sweep(dry_run=True)
        self.assertTrue(tree.exists())
        self.assertTrue(any("would remove worktree" in line for line in self.w.log))

    def test_sibling_worktree_waits_two_weeks_unless_under_pressure(self):
        tree = self.w.worktree("app-main", "feat/main", where=self.w.code)
        age(tree, 72)
        self.w.sweep()
        self.assertTrue(tree.exists(), "a hand-made sibling worktree is not reaped after 3 days")
        age(tree, 400)
        self.w.sweep()
        self.assertFalse(tree.exists())

    def test_main_repo_and_code_root_are_never_candidates(self):
        age(self.w.home, 500)
        self.w.sweep()
        self.assertTrue((self.w.repo / "app.txt").exists())
        self.assertTrue((self.w.repo / ".git").is_dir())


class SelectTests(unittest.TestCase):
    def c(self, kind, idle_h, gib, fs=1):
        return {"kind": kind, "path": f"/{kind}/{idle_h}", "idle": idle_h * HOUR,
                "bytes": gib * 2**30, "fs": fs}

    def test_normal_mode_uses_each_kinds_threshold(self):
        cands = [self.c("worktree", 30, 1), self.c("worktree", 50, 1), self.c("build", 30, 1)]
        chosen = janitor.select(cands, {1: (10 * 2**30, 100 * 2**30)}, CFG)
        self.assertEqual(sorted(c["path"] for c in chosen), ["/build/30", "/worktree/50"])

    def test_pressure_frees_oldest_first_down_to_low_water(self):
        cands = [self.c("worktree", 7, 5), self.c("worktree", 20, 5), self.c("worktree", 10, 5),
                 self.c("worktree", 2, 50)]
        # 90% of 100 GiB; low water 70% needs 20 GiB back: the 20h, 10h, 7h ones
        # (15 GiB) are not enough, and the 2h one is too recent even so.
        chosen = janitor.select(cands, {1: (90 * 2**30, 100 * 2**30)}, CFG)
        self.assertEqual([c["path"] for c in chosen], ["/worktree/20", "/worktree/10", "/worktree/7"])

    def test_pressure_stops_once_under_low_water(self):
        cands = [self.c("scratch", 12, 30), self.c("scratch", 8, 30)]
        chosen = janitor.select(cands, {1: (90 * 2**30, 100 * 2**30)}, CFG)
        self.assertEqual([c["path"] for c in chosen], ["/scratch/12"])

    def test_pressure_on_one_filesystem_does_not_touch_the_other(self):
        cands = [self.c("scratch", 12, 30, fs=2), self.c("worktree", 12, 30, fs=1)]
        chosen = janitor.select(cands, {1: (90 * 2**30, 100 * 2**30), 2: (10 * 2**30, 100 * 2**30)}, CFG)
        self.assertEqual([c["path"] for c in chosen], ["/worktree/12"])


if __name__ == "__main__":
    unittest.main()
