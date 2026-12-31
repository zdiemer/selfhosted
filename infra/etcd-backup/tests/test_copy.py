"""Unit tests for files/copy.py. Run: python3 infra/etcd-backup/tests/test_copy.py"""
import importlib.util
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def load(env):
    os.environ.update(env)
    spec = importlib.util.spec_from_file_location('copy_mod', HERE / 'files/copy.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def snap(d, name, age, size=3000):
    p = d / name
    p.write_bytes(os.urandom(size))
    t = time.time() - age
    os.utime(p, (t, t))
    return p


def run(src, dst, **kw):
    env = {'SRC': str(src), 'DST': str(dst), 'NODE_NAME': 'n1', 'KEEP_SCHEDULED': '3',
           'KEEP_OTHER': '1', 'MAX_SOURCE_AGE': str(13 * 3600), 'SETTLE': '120'}
    env.update({k: str(v) for k, v in kw.items()})
    return load(env).main()


def test_copies_verifies_and_is_idempotent():
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t, 's'), Path(t, 'd')
        src.mkdir()
        a = snap(src, 'etcd-snapshot-n1-1', 3600)
        assert run(src, dst) == 0
        out = dst / 'n1' / a.name
        assert out.read_bytes() == a.read_bytes()
        assert (dst / 'n1' / f'{a.name}.sha256').read_text().split()[0]
        assert abs(out.stat().st_mtime - a.stat().st_mtime) < 1
        before = out.stat().st_ino
        assert run(src, dst) == 0
        assert out.stat().st_ino == before, 'second run must not recopy'


def test_skips_settling_and_prunes_per_kind():
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t, 's'), Path(t, 'd')
        src.mkdir()
        for i in range(5):
            snap(src, f'etcd-snapshot-n1-{i}', 3600 * (10 - i))
        snap(src, 'pre-upgrade-a', 90000)
        snap(src, 'upgrade-b', 80000)
        snap(src, 'etcd-snapshot-n1-new', 10)  # still being written
        assert run(src, dst) == 0
        held = sorted(p.name for p in (dst / 'n1').iterdir() if not p.name.endswith('.sha256'))
        assert held == ['STATUS.json', 'etcd-snapshot-n1-2', 'etcd-snapshot-n1-3',
                        'etcd-snapshot-n1-4', 'upgrade-b'], held
        assert not (dst / 'n1' / 'etcd-snapshot-n1-0.sha256').exists(), 'pruned copy keeps no digest'
        assert (dst / 'n1' / 'etcd-snapshot-n1-2.sha256').exists()


def test_partial_left_behind_is_removed():
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t, 's'), Path(t, 'd')
        src.mkdir()
        snap(src, 'etcd-snapshot-n1-1', 3600)
        (dst / 'n1').mkdir(parents=True)
        (dst / 'n1' / '.etcd-snapshot-n1-0.partial').write_bytes(b'x')
        assert run(src, dst) == 0
        assert not list((dst / 'n1').glob('.*.partial'))


def test_fails_when_k3s_stopped_snapshotting():
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t, 's'), Path(t, 'd')
        src.mkdir()
        snap(src, 'etcd-snapshot-n1-1', 20 * 3600)
        snap(src, 'pre-upgrade-x', 60)
        assert run(src, dst) == 1
        assert (dst / 'n1' / 'etcd-snapshot-n1-1').exists(), 'still copies what there is'


def test_fails_with_no_snapshots():
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t, 's'), Path(t, 'd')
        src.mkdir()
        assert run(src, dst) == 1


if __name__ == '__main__':
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    for fn in tests:
        fn()
        print('ok', fn.__name__)
    sys.exit(0)
