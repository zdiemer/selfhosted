import runpy
import unittest
from pathlib import Path

verify = runpy.run_path(str(Path(__file__).parents[1] / 'check-startup.py'))['verify']


class StartupTests(unittest.TestCase):
    def test_loaded(self):
        verify(['Adding Content: Calamity Mod v2.2.4', 'Server started'])

    def test_fail_closed(self):
        mod = 'Adding Content: Calamity Mod v2.2.4'
        for lines in ([mod], ['Server started'], ['Adding Content: Calamity Mod Music v2.1', 'Server started'],
                      [mod, 'An ERROR occurred while loading MagicStorage', 'Server started']):
            with self.subTest(lines=lines), self.assertRaises(SystemExit):
                verify(lines)
