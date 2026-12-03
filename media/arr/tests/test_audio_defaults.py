import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('audio_defaults', Path(__file__).parents[1] / 'audio-defaults/audio_defaults.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def track(uid, lang, default=False, channels=6, name=''):
    return {'type': 'audio', 'properties': {'uid': uid, 'language': lang, 'default_track': default,
                                            'audio_channels': channels, 'track_name': name}}


class PlanTest(unittest.TestCase):
    def test_dub_default_moves_to_original(self):
        # When Evil Lurks: Ukrainian dub flagged default ahead of the Spanish original.
        tracks = [track(1, 'ukr', True, 2, 'DUB (TS)'), track(2, 'spa', False, 6, 'Original')]
        self.assertEqual(module.plan(tracks, {'spa'}), {2: 1, 1: 0})

    def test_already_correct_is_left_alone(self):
        tracks = [track(1, 'kor', True, 8), track(2, 'eng', False, 6)]
        self.assertIsNone(module.plan(tracks, {'kor'}))

    def test_commentary_is_never_chosen(self):
        tracks = [track(1, 'eng', True), track(2, 'kor', False, 2, 'Commentary by Director'),
                  track(3, 'kor', False, 6)]
        self.assertEqual(module.plan(tracks, {'kor'}), {3: 1, 1: 0})

    def test_most_channels_wins_then_first(self):
        # I Saw the Devil: Korean DTS-HD 5.1 and DD 5.1 -> the first of the two.
        tracks = [track(1, 'eng', True), track(6, 'kor', False, 6), track(7, 'kor', False, 6),
                  track(8, 'kor', False, 2)]
        self.assertEqual(module.plan(tracks, {'kor'}), {6: 1, 1: 0})

    def test_no_original_track_changes_nothing(self):
        tracks = [track(1, 'rus', True)]
        self.assertIsNone(module.plan(tracks, {'spa'}))

    def test_extra_defaults_are_cleared_when_fixing(self):
        tracks = [track(1, 'ita', True), track(2, 'kor', True), track(3, 'kor', False, 8)]
        self.assertEqual(module.plan(tracks, {'kor'}), {3: 1, 1: 0, 2: 0})

    def test_original_default_is_kept_even_with_more_channels_elsewhere(self):
        # Hellraiser: the original stereo mix is default ahead of a 5.1 upmix.
        tracks = [track(1, 'eng', True, 2, 'Original Dolby Stereo Mix'), track(2, 'eng', False, 6, 'Surround Upmix')]
        self.assertIsNone(module.plan(tracks, {'eng'}))

    def test_commentary_default_is_replaced(self):
        tracks = [track(1, 'eng', True, 2, 'Commentary'), track(2, 'eng', False, 6)]
        self.assertEqual(module.plan(tracks, {'eng'}), {2: 1, 1: 0})

    def test_single_language_files_are_not_probed(self):
        self.assertFalse(module.worth_probing({'audioLanguages': 'eng'}))
        self.assertFalse(module.worth_probing({}))
        self.assertTrue(module.worth_probing({'audioLanguages': 'ita/eng'}))


class CopyTest(unittest.TestCase):
    def roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, 'a.mkv'), os.path.join(d, 'a.mkv.tmp')
            data = os.urandom(1000)
            Path(src).write_bytes(data)
            module.copy(src, dst)
            self.assertEqual(Path(dst).read_bytes(), data)

    def test_copy_file_range(self):
        self.roundtrip()

    def test_streamed_fallback_across_flush_boundaries(self):
        import errno
        def unsupported(*_):
            raise OSError(errno.EXDEV, 'cross-device')
        old = module.CHUNK, module.FLUSH_EVERY, module.os.copy_file_range
        module.CHUNK, module.FLUSH_EVERY, module.os.copy_file_range = 7, 20, unsupported
        try:
            self.roundtrip()
        finally:
            module.CHUNK, module.FLUSH_EVERY, module.os.copy_file_range = old


if __name__ == '__main__':
    unittest.main()
