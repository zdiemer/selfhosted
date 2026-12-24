import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('art_evict', Path(__file__).parents[1] / 'files/art-evict.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class CacheGuardTests(unittest.TestCase):
    def test_all_tiers_oldest_first_without_touching_database_or_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            database = data / 'users.sqlite'
            database.write_bytes(b'important')
            art = data / 'art'
            for tier, age in [('header', 1), ('cover', 2), ('shot', 3)]:
                directory = art / tier
                directory.mkdir(parents=True)
                path = directory / 'image.jpg'
                path.write_bytes(b'x' * 4096)
                os.utime(path, (age, age))
            (art / 'link').symlink_to(database)
            (art / 'outside').symlink_to(data, target_is_directory=True)
            size = (art / 'shot/image.jpg').stat().st_blocks * 512
            count = guard.evict(art, ceiling=size, reserve=0, batch=1)
            self.assertEqual(count, 2)
            self.assertTrue((art / 'shot/image.jpg').exists())
            self.assertEqual(database.read_bytes(), b'important')
            self.assertTrue((art / 'link').is_symlink())

    def test_low_disk_reserve_evicts_even_below_cache_ceiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'image.jpg'
            path.write_bytes(b'x' * 4096)
            with patch.object(guard, 'available_bytes', side_effect=[0, 4096]):
                self.assertEqual(guard.evict(tmp, ceiling=100000, reserve=4096), 1)
            self.assertFalse(path.exists())

    def test_healthy_cache_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'image.jpg'
            path.write_bytes(b'x')
            self.assertEqual(guard.evict(tmp, ceiling=100000, reserve=0), 0)
            self.assertTrue(path.exists())


    def test_quiet_run_does_not_scan(self):
        # The point of the record: a run with nothing to do touches no inodes.
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / 'art'
            art.mkdir()
            (art / 'image.jpg').write_bytes(b'x' * 4096)
            state = str(Path(tmp) / 'state.json')
            self.assertEqual(guard.evict(art, ceiling=100000, reserve=0, state=state), 0)
            with patch.object(guard.os, 'walk', side_effect=AssertionError('scanned')):
                self.assertEqual(guard.evict(art, ceiling=100000, reserve=0, state=state), 0)

    def test_filesystem_growth_past_the_ceiling_triggers_a_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / 'art'
            art.mkdir()
            state = str(Path(tmp) / 'state.json')
            guard.evict(art, ceiling=100000, reserve=0, state=state)
            for i in range(3):
                path = art / f'{i}.jpg'
                path.write_bytes(b'x' * 40960)
                os.utime(path, (i + 1, i + 1))
            real = guard.fs_used_bytes(art)
            # The record predates the writes; report their growth as used space.
            with patch.object(guard, 'fs_used_bytes', return_value=real + 3 * 40960):
                count = guard.evict(art, ceiling=100000, reserve=0, state=state)
            self.assertEqual(count, 1)
            self.assertFalse((art / '0.jpg').exists())

    def test_stale_record_or_short_reserve_scans(self):
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / 'art'
            art.mkdir()
            state = str(Path(tmp) / 'state.json')
            guard.evict(art, ceiling=100000, reserve=0, state=state, clock=lambda: 0)
            self.assertFalse(guard.needs_scan(art, state, 100000, 0, clock=lambda: 60))
            self.assertTrue(guard.needs_scan(art, state, 100000, 0,
                                             clock=lambda: guard.RESYNC_SECONDS + 1))
            with patch.object(guard, 'available_bytes', return_value=0):
                self.assertTrue(guard.needs_scan(art, state, 100000, 4096, clock=lambda: 60))
            Path(state).write_text('not json')
            self.assertTrue(guard.needs_scan(art, state, 100000, 0, clock=lambda: 60))

    def test_force_scans_despite_a_fresh_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / 'art'
            art.mkdir()
            state = str(Path(tmp) / 'state.json')
            guard.evict(art, ceiling=100000, reserve=0, state=state)
            with patch.object(guard.os, 'walk', wraps=os.walk) as walk:
                guard.evict(art, ceiling=100000, reserve=0, state=state, force=True)
            self.assertTrue(walk.called)

    def test_eviction_goes_headroom_below_the_ceiling_and_records_the_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / 'art'
            art.mkdir()
            for i in range(5):
                path = art / f'{i}.jpg'
                path.write_bytes(b'x' * 4096)
                os.utime(path, (i + 1, i + 1))
            size = (art / '0.jpg').stat().st_blocks * 512
            state = str(Path(tmp) / 'state.json')
            # Over a 4-file ceiling by one; headroom of two more files.
            count = guard.evict(art, ceiling=4 * size, reserve=0, headroom=2 * size,
                                state=state)
            self.assertEqual(count, 3)
            self.assertEqual(sorted(p.name for p in art.iterdir()), ['3.jpg', '4.jpg'])
            self.assertEqual(guard._load_state(state)[1], 2 * size)

    def test_no_rescan_once_a_batch_frees_enough(self):
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / 'art'
            art.mkdir()
            for i in range(3):
                (art / f'{i}.jpg').write_bytes(b'x' * 4096)
            size = (art / '0.jpg').stat().st_blocks * 512
            with patch.object(guard.os, 'walk', wraps=os.walk) as walk:
                guard.evict(art, ceiling=2 * size, reserve=0)
            self.assertEqual(walk.call_count, 1)

if __name__ == '__main__':
    unittest.main()
