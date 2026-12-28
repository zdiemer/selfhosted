#!/usr/bin/env python3
"""Delete regenerable bulk from the workspace before it fills the disk.

On 2026-11-29 an agent's test checkouts and build output (DMGSS: 12 GB of
`dist/`, 15 GB of worktrees under node_modules/) filled the 80 GiB home PVC. The
first casualty was not the agent but every Happy session in the pod: a heartbeat
write hit ENOSPC and Happy archived them. Agents create this bulk faster than a
person notices, so it is cleaned up automatically, not alerted on.

Only three kinds of thing are ever deleted, and each is something an agent can
recreate:

  scratch   a top-level entry of $WORKSPACE_SCRATCH, the volume whose whole
            contract is "disposable" (see docs/code-tree-CLAUDE.md).
  worktree  a LINKED git worktree nested inside a repository (DMGSS's
            node_modules/.commercial-work/*, selfhosted's .dev/worktree/*): the
            kind agents make in bulk. Its commits live in the main repository's
            object store, so removing the checkout loses no commit — only the
            files, which `git worktree add` recreates.
  sibling   a linked worktree directly in a code root (~/code/diemer.codes-main).
            Same safety, but these are usually made by hand and opened by
            path, so they get a much longer idle threshold.
  build     a git-ignored build directory (dist/, build/, test-results/ …) at
            the root of a repository or worktree.

The guards, applied to every candidate:

  * idle: nothing inside it (files or directories) was modified for the kind's
    idle threshold. mtime, not process inspection: the sidecar shares no PID
    namespace, and the DMGSS test pods that read these checkouts are other pods.
  * git-clean: any git checkout being deleted has no modified or untracked
    files. Ignored files (node_modules, dist) are the point and do not count.
  * no orphaned commits: a detached HEAD that no branch contains is kept, and a
    standalone clone (its own .git directory, not a linked worktree) is kept if
    it has commits on no remote. Those are the only ways deleting a checkout
    could lose a commit.
  * containment: nothing outside the configured roots, no symlink is followed,
    and the roots and repository roots themselves are never candidates.

Normally each kind waits out its full idle threshold. Under pressure (a
filesystem above HIGH_WATER) the threshold drops to PRESSURE_IDLE_HOURS for
everything, oldest first, until the projected usage is under LOW_WATER.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import time

HOUR = 3600


def env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def walk_stats(path, stop_after=None):
    """(newest mtime, total bytes, complete, checkouts) for path and everything under it.

    Symlinks are measured, never followed. With stop_after, the walk ends as
    soon as anything newer turns up: an active tree is not a candidate, and
    walking all of a busy 3 GB checkout every sweep only to discard it is waste.
    `complete` is False when it stopped early, so the size is a lower bound.
    `checkouts` is every directory found to hold a `.git` (file or directory),
    including path itself: git checkouts nested anywhere inside a candidate —
    DMGSS keeps its worktrees under node_modules/ — must pass the same safety
    checks as a candidate that is one.
    """
    st = os.lstat(path)
    newest, total, checkouts = st.st_mtime, st.st_blocks * 512, []
    if stop_after is not None and newest > stop_after:
        return newest, total, False, checkouts
    if not os.path.isdir(path) or os.path.islink(path):
        return newest, total, True, checkouts
    stack = [path]
    while stack:
        directory = stack.pop()
        try:
            it = os.scandir(directory)
        except OSError:
            continue
        with it:
            for entry in it:
                if entry.name == ".git":
                    checkouts.append(directory)
                try:
                    s = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                total += s.st_blocks * 512
                if s.st_mtime > newest:
                    newest = s.st_mtime
                    if stop_after is not None and newest > stop_after:
                        return newest, total, False, checkouts
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
    return newest, total, True, checkouts


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=120)


def checkout_kind(path):
    """standalone | worktree | submodule | None, from what .git is.

    A linked worktree and a submodule BOTH have a .git file. What it points at
    tells them apart: a linked worktree's git dir always holds a `commondir`
    file (back to the main repo's shared objects), a submodule's never does.
    Matching "/worktrees/" in the path is not enough — a submodule inside a
    linked worktree lives at .git/worktrees/<name>/modules/<path>. The
    difference matters: a worktree's commits are in its main repo, but that
    submodule's git dir is deleted with the worktree.
    """
    dot_git = pathlib.Path(path) / ".git"
    if dot_git.is_dir():
        return "standalone"
    try:
        target = dot_git.read_text().strip()
    except OSError:
        return None
    if not target.startswith("gitdir:"):
        return None
    gitdir = pathlib.Path(target[len("gitdir:"):].strip())
    if not gitdir.is_absolute():
        gitdir = pathlib.Path(path) / gitdir
    return "worktree" if (gitdir / "commondir").is_file() else "submodule"


def is_linked_worktree(path):
    return checkout_kind(path) == "worktree"


def git_unsafe(path):
    """Why deleting this git checkout could lose work, or None if it cannot."""
    status = git(path, "status", "--porcelain", "--untracked-files=normal")
    if status.returncode != 0:
        return "git status failed"
    if status.stdout.strip():
        return "uncommitted or untracked changes"
    if git(path, "symbolic-ref", "-q", "HEAD").returncode != 0:
        # Detached: its commits survive only if some ref contains them.
        if not git(path, "for-each-ref", "--contains", "HEAD", "--count=1",
                   "refs/heads", "refs/remotes", "refs/tags").stdout.strip():
            return "detached HEAD on commits no branch contains"
    if not is_linked_worktree(path):
        # A standalone clone or a submodule owns its objects (a linked
        # worktree's submodules keep theirs under that worktree's record, which
        # goes with it), so unpushed commits die with it.
        if git(path, "log", "--branches", "--not", "--remotes", "-1", "--format=%h").stdout.strip():
            return "standalone clone with unpushed commits"
    return None


def discover_repos(code_roots):
    """Main repositories directly under each code root (one level, like ~/Code)."""
    repos = []
    for root in code_roots:
        try:
            children = sorted(pathlib.Path(root).iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and not child.is_symlink() and (child / ".git").is_dir():
                repos.append(child)
    return repos


def linked_worktrees(repo):
    out = git(repo, "worktree", "list", "--porcelain")
    if out.returncode != 0:
        return []
    trees, current = [], {}
    for line in out.stdout.splitlines() + [""]:
        if not line:
            if current:
                trees.append(current)
            current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value or True
    main = pathlib.Path(trees[0]["worktree"]) if trees else None
    return [pathlib.Path(t["worktree"]) for t in trees[1:]
            if "locked" not in t and "prunable" not in t and pathlib.Path(t["worktree"]) != main]


def within(path, roots):
    path = os.path.realpath(path)
    return any(path != os.path.realpath(r) and path.startswith(os.path.realpath(r) + os.sep) for r in roots)


def gather(home, scratch, code_roots, build_names, now, cfg, log):
    """Every candidate with its kind, idle time and size. Unsafe ones are logged and left out."""
    min_idle = min(cfg["pressure_idle"], *cfg["idle"].values())
    stop_after = now - min_idle
    seen, out = set(), []

    def consider(kind, path):
        real = os.path.realpath(path)
        if real in seen or not os.path.lexists(path):
            return
        seen.add(real)
        newest, size, complete, checkouts = walk_stats(str(path), stop_after)
        if not complete:
            return
        for checkout in checkouts:
            reason = git_unsafe(checkout)
            if reason:
                log(f"workspace-janitor: keep {path} ({reason} in {checkout})")
                return
        # Deepest first, so a worktree nested in another is removed before it.
        nested = sorted((c for c in checkouts if c != str(path) and is_linked_worktree(c)),
                        key=len, reverse=True)
        out.append({"kind": kind, "path": str(path), "idle": now - newest, "bytes": size,
                    "nested_worktrees": nested,
                    "has_submodules": any(checkout_kind(c) == "submodule" for c in checkouts)})

    if scratch and os.path.isdir(scratch):
        for child in sorted(pathlib.Path(scratch).iterdir()):
            if child.name == "lost+found":
                continue
            consider("scratch", child)

    roots = [p for p in code_roots if os.path.isdir(p)]
    for repo in discover_repos(roots):
        trees = [t for t in linked_worktrees(repo) if within(t, [home]) and not (scratch and within(t, [scratch]))]
        for tree in trees:
            sibling = any(os.path.realpath(tree.parent) == os.path.realpath(r) for r in roots)
            consider("sibling" if sibling else "worktree", tree)
        for checkout in [repo, *trees]:
            for name in build_names:
                candidate = checkout / name
                if (candidate.is_dir() and not candidate.is_symlink()
                        and git(checkout, "check-ignore", "-q", name).returncode == 0):
                    consider("build", candidate)
    return out


def select(candidates, usage, cfg):
    """Pure policy: which candidates to delete, given usage per filesystem.

    candidates carry "fs" (which filesystem they free space on). usage maps fs to
    (used_bytes, total_bytes).
    """
    chosen = [c for c in candidates if c["idle"] >= cfg["idle"][c["kind"]]]
    picked = {id(c) for c in chosen}
    for fs, (used, total) in usage.items():
        projected = used - sum(c["bytes"] for c in chosen if c["fs"] == fs)
        if not total or projected / total <= cfg["high_water"]:
            continue
        pool = sorted((c for c in candidates if c["fs"] == fs and id(c) not in picked
                       and c["idle"] >= cfg["pressure_idle"]), key=lambda c: -c["idle"])
        for c in pool:
            if projected / total <= cfg["low_water"]:
                break
            chosen.append(c)
            picked.add(id(c))
            projected -= c["bytes"]
    return chosen


def delete(candidate, dry_run, log):
    path, kind = candidate["path"], candidate["kind"]
    gib = candidate["bytes"] / 2**30
    verb = "would remove" if dry_run else "removed"
    if not os.path.lexists(path):
        return 0  # went with a containing candidate earlier in this sweep
    if dry_run:
        log(f"workspace-janitor: {verb} {kind} {path} ({gib:.1f} GiB, idle {candidate['idle'] / HOUR:.0f}h)")
        return 0
    try:
        # Linked worktrees inside this candidate go through git first, so their
        # main repos do not keep records of checkouts that no longer exist.
        for tree in candidate.get("nested_worktrees", []):
            if git(tree, "worktree", "remove", tree).returncode != 0:
                log(f"workspace-janitor: git refused to remove nested {tree}; kept {path}")
                return 0
        if is_linked_worktree(path):
            # Through git so the main repo's worktree record goes too. Re-check
            # first: it may have changed since gather(). git also refuses a dirty
            # tree, but needs --force for one with submodules — only safe because
            # every submodule in it just passed the same checks in gather().
            reason = git_unsafe(path)
            if reason:
                log(f"workspace-janitor: keep {path} ({reason}, since this sweep began)")
                return 0
            force = ["--force"] if candidate.get("has_submodules") else []
            result = git(path, "worktree", "remove", *force, path)
            if result.returncode != 0:
                log(f"workspace-janitor: git refused to remove {path}; kept")
                return 0
        elif os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.unlink(path)
    except OSError as error:
        log(f"workspace-janitor: removing {path} failed ({type(error).__name__})")
        return 0
    log(f"workspace-janitor: {verb} {kind} {path} ({gib:.1f} GiB, idle {candidate['idle'] / HOUR:.0f}h)")
    return candidate["bytes"]


def sweep(home, scratch, code_roots, build_names, cfg, dry_run, log, now=None):
    now = time.time() if now is None else now
    candidates = gather(home, scratch, code_roots, build_names, now, cfg, log)
    fs_of = {}
    for c in candidates:
        c["fs"] = os.stat(c["path"], follow_symlinks=False).st_dev
    usage = {}
    for root in [home, scratch]:
        if root and os.path.isdir(root):
            du = shutil.disk_usage(root)
            usage[os.stat(root).st_dev] = (du.used, du.total)
            fs_of[os.stat(root).st_dev] = root
    for dev, (used, total) in usage.items():
        if total and used / total > cfg["high_water"]:
            log(f"workspace-janitor: {fs_of[dev]} at {100 * used / total:.0f}% — pressure mode")
    freed = sum(delete(c, dry_run, log) for c in select(candidates, usage, cfg))
    if freed:
        log(f"workspace-janitor: freed {freed / 2**30:.1f} GiB")
    return freed


def config():
    return {
        "idle": {
            "scratch": env_float("JANITOR_SCRATCH_IDLE_HOURS", 24) * HOUR,
            "worktree": env_float("JANITOR_WORKTREE_IDLE_HOURS", 48) * HOUR,
            "sibling": env_float("JANITOR_SIBLING_WORKTREE_IDLE_HOURS", 336) * HOUR,
            "build": env_float("JANITOR_BUILD_IDLE_HOURS", 24) * HOUR,
        },
        "pressure_idle": env_float("JANITOR_PRESSURE_IDLE_HOURS", 6) * HOUR,
        "high_water": env_float("JANITOR_HIGH_WATER_PERCENT", 85) / 100,
        "low_water": env_float("JANITOR_LOW_WATER_PERCENT", 70) / 100,
    }


def main():
    home = os.environ["HOME"]
    scratch = os.environ.get("WORKSPACE_SCRATCH", "")
    code_roots = [p for p in os.environ.get("JANITOR_CODE_ROOTS", f"{home}/code").split(":") if p]
    build_names = [n for n in os.environ.get(
        "JANITOR_BUILD_DIRS", "dist,build,test-results,playwright-report,coverage").split(",") if n]
    interval = env_float("JANITOR_INTERVAL_MINUTES", 30) * 60
    dry_run = os.environ.get("JANITOR_DRY_RUN", "false").lower() == "true" or "--dry-run" in sys.argv
    cfg = config()
    log = lambda m: print(m, flush=True)  # noqa: E731
    log(f"workspace-janitor: start (dry_run={dry_run}, scratch={scratch or 'none'}, roots={code_roots})")
    once = "--once" in sys.argv
    while True:
        try:
            sweep(home, scratch, code_roots, build_names, cfg, dry_run, log)
        except Exception as error:  # a bad sweep must not end the loop
            log(f"workspace-janitor: sweep failed ({type(error).__name__}: {error})")
        if once:
            return
        time.sleep(interval)


if __name__ == "__main__":
    main()
