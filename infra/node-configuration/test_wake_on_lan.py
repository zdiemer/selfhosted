import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import wake_on_lan as w

ETHTOOL = """Settings for enp2s0:
\tSupported ports: [ TP MII ]
\tSupports Wake-on: pumbg
\tWake-on: d
\tLink detected: yes
"""

LIVE = """[connection]
id=netplan-enp2s0
type=ethernet
interface-name=enp2s0

[ethernet]
wake-on-lan=0

[ipv4]
method=auto
"""


class Parsing(unittest.TestCase):
    def test_wake_flags(self):
        self.assertEqual(w.wake_flags(ETHTOOL), ('pumbg', 'd'))
        self.assertEqual(w.wake_flags('Settings for wlp1s0:\n'), ('', ''))

    def test_dropin_targets_one_id(self):
        try:
            import yaml
        except ImportError:
            self.skipTest('no yaml')
        doc = yaml.safe_load(w.dropin_text('enp2s0'))
        self.assertEqual(doc, {'network': {'version': 2, 'ethernets': {'enp2s0': {
            'networkmanager': {'passthrough': {'ethernet.wake-on-lan': '64'}}}}}})


class Diff(unittest.TestCase):
    def test_only_the_key(self):
        after = LIVE.replace('wake-on-lan=0', '#Netplan: passthrough override\nwake-on-lan=64')
        self.assertTrue(w.only_wol_changed(LIVE, after))

    def test_other_change_refused(self):
        after = LIVE.replace('wake-on-lan=0', 'wake-on-lan=64').replace('method=auto', 'method=manual')
        self.assertFalse(w.only_wol_changed(LIVE, after))

    def test_wrong_value_refused(self):
        self.assertFalse(w.only_wol_changed(LIVE, LIVE.replace('wake-on-lan=0', 'wake-on-lan=1')))
        self.assertFalse(w.only_wol_changed(LIVE, LIVE + 'wake-on-lan=0\n'))


class Ownership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(w, 'NETPLAN', Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_netplan_rendered(self):
        self.assertEqual(w.netplan_id('netplan-enp9s0f0', 'u'), 'enp9s0f0')

    def test_networkmanager_owned(self):
        self.assertIsNone(w.netplan_id('Wired connection 1', 'u'))
        (w.NETPLAN / '90-NM-u.yaml').write_text('')
        self.assertIsNone(w.netplan_id('netplan-NM-u', 'u'))


class Validate(unittest.TestCase):
    """validate() against a fake live /run and a fake netplan render."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        p = patch.object(w, 'RUN', self.run_dir)
        p.start()
        self.addCleanup(p.stop)
        self.rel = 'NetworkManager/system-connections/netplan-enp2s0.nmconnection'
        (self.run_dir / self.rel).parent.mkdir(parents=True)
        (self.run_dir / self.rel).write_text(LIVE)

    def fake(self, candidate):
        return lambda extra=None: {self.rel: candidate if extra else LIVE}

    def test_accepts_one_key(self):
        good = LIVE.replace('wake-on-lan=0', '#Netplan: passthrough override\nwake-on-lan=64')
        with patch.object(w, 'render', self.fake(good)):
            w.validate('enp2s0')

    def test_refuses_when_render_differs_from_live(self):
        (self.run_dir / self.rel).write_text(LIVE + 'extra=1\n')
        with patch.object(w, 'render', self.fake(LIVE)), self.assertRaises(RuntimeError):
            w.validate('enp2s0')

    def test_refuses_new_files(self):
        def render(extra=None):
            out = {self.rel: LIVE.replace('=0', '=64') if extra else LIVE}
            if extra:
                out['systemd/network/10-netplan-enp2s0.link'] = '[Link]\n'
            return out
        with patch.object(w, 'render', render), self.assertRaises(RuntimeError):
            w.validate('enp2s0')


class Restore(unittest.TestCase):
    def test_restore_removes_new_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(w, 'run') as run:
            conf, dropin = Path(tmp, 'a.conf'), Path(tmp, 'b.yaml')
            conf.write_text('x'), dropin.write_text('y')
            with patch.object(w, 'NM_CONF', conf), patch.object(w, 'DROPIN', dropin):
                w.restore(json.loads(json.dumps(dict(dev='enp2s0', wol='d', nm_conf=None, dropin=None))))
            self.assertFalse(conf.exists() or dropin.exists())
            run.assert_any_call('ethtool', '-s', 'enp2s0', 'wol', 'd')


if __name__ == '__main__':
    unittest.main()
