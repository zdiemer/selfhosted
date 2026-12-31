#!/usr/bin/env python3
"""Copy one k3s server's etcd snapshots off the node (#356).

Runs in a CronJob pinned to that server, 30 minutes after k3s's own 12-hourly
snapshot. SRC is the server's snapshot directory (a read-only hostPath); DST is
<NFS volume>/<node>. A snapshot is copied once, verified by sha256 against the
source, and published by rename, so a half-written copy never has a real
snapshot's name. Old copies are pruned per kind; the server's own retention is
k3s's business and is never touched.

The snapshot alone does not restore this cluster: secrets encryption is on, so
it needs the server token and encryption-config.json, which live in 1Password
(infra/etcd-backup/vault-keys.py), deliberately not next to the snapshots.

Exits non-zero when the server has no scheduled snapshot newer than
MAX_SOURCE_AGE: k3s has stopped snapshotting, and a "successful" copy of old
files would hide that. The stale-backup alert watches this CronJob's last
success, so either failure shows up there.
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

SRC = Path(os.environ.get('SRC', '/snapshots'))
DST_ROOT = Path(os.environ.get('DST', '/backup'))
NODE = os.environ['NODE_NAME']
KEEP_SCHEDULED = int(os.environ.get('KEEP_SCHEDULED', '14'))
KEEP_OTHER = int(os.environ.get('KEEP_OTHER', '4'))
MAX_SOURCE_AGE = int(os.environ.get('MAX_SOURCE_AGE', str(13 * 3600)))
# k3s writes a snapshot in place; one modified this recently may still be open.
SETTLE = int(os.environ.get('SETTLE', '120'))
CHUNK = 1 << 20
# Flush and drop cached pages every FLUSH bytes. Dirty NFS pages are charged to
# the pod's memory cgroup and can't be reclaimed until written back, so a
# 115 MB copy flushed only at the end OOM-kills a 128 Mi pod.
FLUSH = 8 << 20


def scheduled(name):
    return name.startswith('etcd-snapshot-')


def drop_cache(f):
    try:
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    except (AttributeError, OSError):
        pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        done = 0
        while block := f.read(CHUNK):
            h.update(block)
            done += len(block)
            if done % FLUSH < CHUNK:
                drop_cache(f)
        drop_cache(f)
    return h.hexdigest()


def copy(src, dst_dir):
    """Copy src into dst_dir as <name>, plus <name>.sha256. Returns the digest."""
    final = dst_dir / src.name
    tmp = dst_dir / f'.{src.name}.partial'
    h = hashlib.sha256()
    with open(src, 'rb') as fin, open(tmp, 'wb') as fout:
        done = 0
        while block := fin.read(CHUNK):
            h.update(block)
            fout.write(block)
            done += len(block)
            if done % FLUSH < CHUNK:
                fout.flush()
                os.fsync(fout.fileno())
                drop_cache(fout)
                drop_cache(fin)
        fout.flush()
        os.fsync(fout.fileno())
        drop_cache(fout)
        drop_cache(fin)
    digest = h.hexdigest()
    # Re-read what landed on the NAS, not what we meant to write.
    if sha256(tmp) != digest:
        tmp.unlink()
        raise RuntimeError(f'{src.name}: copy does not match the source')
    os.utime(tmp, (src.stat().st_atime, src.stat().st_mtime))
    (dst_dir / f'{src.name}.sha256').write_text(f'{digest}  {src.name}\n')
    tmp.rename(final)
    return digest


def prune(dst_dir):
    removed = []
    snaps = [p for p in dst_dir.iterdir()
             if p.is_file() and not p.name.startswith('.') and not p.name.endswith('.sha256')
             and p.name != 'STATUS.json']
    for kind, keep in ((True, KEEP_SCHEDULED), (False, KEEP_OTHER)):
        group = sorted((p for p in snaps if scheduled(p.name) == kind),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for p in group[keep:]:
            p.unlink()
            Path(f'{p}.sha256').unlink(missing_ok=True)
            removed.append(p.name)
    for p in dst_dir.glob('.*.partial'):
        # A previous run died mid-copy.
        p.unlink()
    return removed


def main(now=None):
    now = now or time.time()
    dst = DST_ROOT / NODE
    dst.mkdir(parents=True, exist_ok=True)
    sources = sorted((p for p in SRC.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime)
    copied, skipped = [], []
    for src in sources:
        st = src.stat()
        if now - st.st_mtime < SETTLE:
            skipped.append(src.name)
            continue
        have = dst / src.name
        if have.exists() and have.stat().st_size == st.st_size and Path(f'{have}.sha256').exists():
            continue
        copy(src, dst)
        copied.append(src.name)
    removed = prune(dst)
    newest = max((p for p in sources if scheduled(p.name)), key=lambda p: p.stat().st_mtime, default=None)
    status = {
        'node': NODE,
        'at': int(now),
        'newest_source': newest.name if newest else None,
        'newest_source_age_s': int(now - newest.stat().st_mtime) if newest else None,
        'copied': copied,
        'pruned': removed,
        'skipped_settling': skipped,
        'held': sorted(p.name for p in dst.iterdir() if p.is_file() and not p.name.endswith('.sha256')
                       and not p.name.startswith('.') and p.name != 'STATUS.json'),
    }
    tmp = dst / '.STATUS.json.partial'
    tmp.write_text(json.dumps(status, indent=1) + '\n')
    tmp.rename(dst / 'STATUS.json')
    print(json.dumps(status))
    if newest is None or now - newest.stat().st_mtime > MAX_SOURCE_AGE:
        print(f'FAIL: {NODE} has no scheduled etcd snapshot newer than {MAX_SOURCE_AGE // 3600}h; '
              'is k3s snapshotting?', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
