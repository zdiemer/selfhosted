import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import node_ip

V4, V6 = '192.168.4.25', 'fd35:ace4:a929:1:b20c:d1ff:fe66:8b0e'
HOST = {V4: {'local': V4}, V6: {'local': V6, 'mngtmpaddr': True},
        'fd35:ace4:a929:1:315b:d06f:3cc5:e1f2': {'local': 'x', 'temporary': True},
        '192.168.4.99': {'local': '192.168.4.99', 'secondary': True}}

# zachd-ubuntu-3's hand-installed pin, byte for byte apart from the addresses.
LEGACY = f'''# Install at /etc/rancher/k3s/config.yaml.d/20-node-ip.yaml on zachd-ubuntu-3.
# Explicitly use eno1's non-temporary ULA.
node-ip:
  - {V4}
  - {V6}
'''


class Parse(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(node_ip.pinned(LEGACY), [V4, V6])
        self.assertEqual(node_ip.pinned(f'node-ip: "{V4},{V6}"\n'), [V4, V6])
        self.assertEqual(node_ip.pinned('kubelet-arg:\n  - max-pods=60\n'), [])
        self.assertEqual(node_ip.pinned(f'node-ip:\n  - {V4}\nkubelet-arg:\n  - a=b\n'), [V4])
        self.assertEqual(node_ip.pinned(node_ip.render([V4])), [V4])


class Transaction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'config.yaml.d').mkdir()
        for key, path in (('DROPIN', root / 'config.yaml.d/20-node-ip.yaml'),
                          ('CONFIG', root / 'config.yaml'), ('BACKUP', root / 'backup.json')):
            p = patch.object(node_ip, key, path)
            p.start()
            self.addCleanup(p.stop)
        node_ip.CONFIG.write_text('kubelet-arg:\n  - max-pods=60\n')
        for name, value in (('unit', 'k3s-agent'), ('host_addresses', HOST)):
            p = patch.object(node_ip, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(node_ip.subprocess, 'run')
        p.start()
        self.addCleanup(p.stop)
        self.restarts = []
        p = patch.object(node_ip, 'restart', side_effect=self.restarts.append)
        p.start()
        self.addCleanup(p.stop)

    def test_pin_restarts_once_then_is_idempotent(self):
        node_ip.main('check', [V4])
        self.assertFalse(node_ip.DROPIN.exists())
        node_ip.main('apply', [V4])
        self.assertEqual(self.restarts, ['k3s-agent'])
        self.assertEqual(node_ip.pinned(node_ip.DROPIN.read_text()), [V4])
        self.assertEqual(node_ip.DROPIN.stat().st_mode & 0o777, 0o600)
        node_ip.main('apply', [V4])
        self.assertEqual(len(self.restarts), 1)
        node_ip.main('rollback', [V4])
        self.assertFalse(node_ip.DROPIN.exists())

    def test_same_addresses_take_the_managed_header_without_a_restart(self):
        node_ip.DROPIN.write_text(LEGACY)
        node_ip.main('apply', [V4, V6])
        self.assertEqual(self.restarts, [])
        self.assertEqual(node_ip.DROPIN.read_text(), node_ip.render([V4, V6]))

    def test_unhealthy_restart_puts_the_old_pin_back(self):
        node_ip.DROPIN.write_text(LEGACY)
        calls = []

        def restart(name):
            calls.append(node_ip.DROPIN.read_text())
            if len(calls) == 1:
                raise RuntimeError('not healthy')
        with patch.object(node_ip, 'restart', side_effect=restart):
            with self.assertRaisesRegex(RuntimeError, 'not healthy'):
                node_ip.main('apply', [V4])
        self.assertEqual(node_ip.DROPIN.read_text(), LEGACY)
        self.assertEqual(calls, [node_ip.render([V4]), LEGACY])

    def test_second_restart_needs_the_pin_in_place(self):
        with self.assertRaisesRegex(RuntimeError, 'run apply first'):
            node_ip.main('restart', [V4])
        node_ip.main('apply', [V4])
        node_ip.main('restart', [V4])
        self.assertEqual(self.restarts, ['k3s-agent', 'k3s-agent'])

    def test_refusals(self):
        for addresses, reason in (([V6], 'IPv4'), (['192.168.4.30'], 'not on any'),
                                  (['192.168.4.99'], 'secondary'),
                                  ([V4, 'fd35:ace4:a929:1:315b:d06f:3cc5:e1f2'], 'temporary')):
            with self.assertRaisesRegex(RuntimeError, reason):
                node_ip.main('apply', addresses)
        node_ip.CONFIG.write_text(f'node-ip: {V4}\n')
        with self.assertRaisesRegex(RuntimeError, 'also set in'):
            node_ip.main('apply', [V4])
        self.assertEqual(self.restarts, [])
        self.assertFalse(node_ip.DROPIN.exists())


if __name__ == '__main__':
    unittest.main()
