#!/usr/bin/env python3
"""Bound all regenerable artwork, leaving database files outside the cache alone.

A full scan stats every file under data/art (about 166,000 of them in December
2026), and on the 1 GiB droplet that is not free: one scan read ~650 MB of
inode tables and directory blocks, which is more than the machine's whole page
cache. Run every five minutes, it flushed SQLite's cache out from under the
app twelve times an hour. So a run only scans when it has to:

- after each scan the art total and the filesystem's used bytes are recorded;
- a later run estimates art as that total plus all filesystem growth since,
  which can only overestimate (database growth counts as art), and scans only
  when the estimate passes the ceiling, the disk reserve is short, the record
  is a day old, or --full is given;
- eviction goes HEADROOM below the ceiling, so the runs after it have room to
  skip instead of trimming a few kilobytes and rescanning every time.

The reserve check is exact every run (statvfs); only the ceiling is estimated.
"""
import fcntl
import heapq
import json
import os
from pathlib import Path
import stat
import sys
import time

GIB = 1024 ** 3
MIB = 1024 ** 2
HEADROOM = 256 * MIB
RESYNC_SECONDS = 24 * 3600
STATE = '/var/lib/whatnow-art-evict.json'


def available_bytes(path):
    fs = os.statvfs(path)
    return fs.f_bavail * fs.f_frsize


def fs_used_bytes(path):
    fs = os.statvfs(path)
    return (fs.f_blocks - fs.f_bfree) * fs.f_frsize


def _load_state(state):
    try:
        with open(state) as f:
            s = json.load(f)
        return float(s['scanned_at']), int(s['art_bytes']), int(s['fs_used'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_state(state, root, art_bytes, clock):
    tmp = f'{state}.tmp'
    with open(tmp, 'w') as f:
        json.dump({'scanned_at': clock(), 'art_bytes': art_bytes,
                   'fs_used': fs_used_bytes(root)}, f)
    os.replace(tmp, state)


def needs_scan(root, state, ceiling, reserve, resync=RESYNC_SECONDS, clock=time.time):
    """False when the last scan's record proves nothing can be over budget."""
    if available_bytes(root) < reserve:
        return True
    got = _load_state(state)
    if got is None:
        return True
    scanned_at, art_bytes, fs_used = got
    if clock() - scanned_at > resync:
        return True
    estimate = art_bytes + max(0, fs_used_bytes(root) - fs_used)
    return estimate > ceiling


def _scan(root, batch):
    used = 0

    def entries():
        nonlocal used
        for directory, _, names in os.walk(root, followlinks=False):
            for name in names:
                path = os.path.join(directory, name)
                try:
                    info = os.stat(path, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    used += info.st_blocks * 512
                    yield info.st_mtime_ns, path, info.st_blocks * 512

    # Bounded memory, no temporary sort files on an already-full disk.
    oldest = heapq.nsmallest(batch, entries())
    return used, oldest


def evict(root, ceiling=8 * GIB, reserve=3 * GIB, batch=10000, headroom=0,
          state=None, force=False, clock=time.time):
    """Evict oldest artwork until the tree is under its ceiling (and then
    `headroom` further) and the disk has `reserve` available. With `state`,
    skip the scan when the last one's record shows there is nothing to do."""
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        return 0
    if state and not force and not needs_scan(root, state, ceiling, reserve, clock=clock):
        return 0
    removed = 0
    while True:
        used, oldest = _scan(root, batch)
        needed = max(used - (ceiling - headroom) if used > ceiling else 0,
                     reserve - available_bytes(root), 0)
        if needed <= 0:
            if state:
                _save_state(state, root, used, clock)
            return removed
        if not oldest:
            raise RuntimeError('Artwork exhausted; disk reserve still unavailable')
        freed = 0
        for _, path, size in oldest:
            try:
                os.unlink(path)
            except FileNotFoundError:
                continue
            freed += size
            removed += 1
            if freed >= needed:
                break
        print(f'Artwork cache: removed {freed} bytes; {removed} files total', flush=True)
        if freed >= needed:
            if state:
                _save_state(state, root, used - freed, clock)
            return removed
        # The batch ran out before enough was freed: rescan for the next
        # oldest. Empty negative-cache markers are also safe to evict.


if __name__ == '__main__':
    with open('/run/lock/whatnow-art-evict.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(0)
        evict('/opt/whatnowgg/data/art', headroom=HEADROOM, state=STATE,
              force='--full' in sys.argv[1:])
