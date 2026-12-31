import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import exit_node

ENTRY = {'routes': ['192.168.4.0/22']}


class FakeHost:
    """sysctl values, routes and tailscaled prefs, as exit_node sees them."""

    def __init__(self, accept_ra='1'):
        self.sysctl = {'net.ipv4.ip_forward': '1', 'net.ipv6.conf.all.forwarding': '0',
                       'net.ipv6.conf.enp88s0.accept_ra': accept_ra}
        self.routes = []
        self.order = []

    def run(self, *args, capture=True):
        if args[:2] == ('sysctl', '-n'):
            return self.sysctl[args[2]]
        if args[:3] == ('sysctl', '-q', '-w'):
            key, value = args[3].split('=')
            self.sysctl[key] = value
            self.order.append(key)
            return ''
        if args[:3] == ('ip', '-4', 'route'):
            return '1.1.1.1 via 192.168.4.1 dev enp88s0 src 192.168.4.27 uid 0'
        if args[:3] == ('ip', '-6', 'route'):
            return 'default via fe80::1 dev enp88s0 proto ra'
        if args[:3] == ('tailscale', 'debug', 'prefs'):
            return json.dumps({'AdvertiseRoutes': self.routes or None})
        if args[:2] == ('tailscale', 'set'):
            if '--advertise-exit-node' in args:
                self.routes = ['0.0.0.0/0', '::/0'] + args[-1].split('=', 1)[1].split(',')
            else:
                self.routes = []
            return ''
        raise AssertionError(args)


class ExitNode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.etc = self.root / 'sysctl.d'
        self.etc.mkdir()
        self.conf = self.etc / '80-selfhosted-exit-node.conf'
        for key, value in (('CONF', self.conf), ('SYSCTL_DIRS', [self.etc]),
                           ('SYSCTL_CONF', self.root / 'sysctl.conf')):
            p = patch.object(exit_node, key, value)
            p.start()
            self.addCleanup(p.stop)

    def host(self, **kw):
        host = FakeHost(**kw)
        p = patch.object(exit_node, 'run', host.run)
        p.start()
        self.addCleanup(p.stop)
        return host

    def test_install_sets_accept_ra_before_forwarding(self):
        host = self.host()
        exit_node.install(ENTRY)
        self.assertEqual(host.order, ['net.ipv6.conf.enp88s0.accept_ra', 'net.ipv6.conf.all.forwarding'])
        self.assertEqual(host.sysctl['net.ipv6.conf.enp88s0.accept_ra'], '2')
        text = self.conf.read_text()
        self.assertLess(text.index('accept_ra = 2'), text.index('all.forwarding = 1'))
        self.assertEqual(set(host.routes), {'0.0.0.0/0', '::/0', '192.168.4.0/22'})

    def test_install_leaves_userspace_ra_alone(self):
        host = self.host(accept_ra='0')
        exit_node.install(ENTRY)
        self.assertNotIn('accept_ra', self.conf.read_text())
        self.assertEqual(host.order, ['net.ipv6.conf.all.forwarding'])

    def test_install_refuses_a_later_override(self):
        self.host()
        (self.etc / '99-zz.conf').write_text('net.ipv6.conf.all.forwarding = 0\n')
        with self.assertRaises(SystemExit) as raised:
            exit_node.install(ENTRY)
        self.assertIn('FAILED', str(raised.exception))
        self.assertFalse(self.conf.exists())

    def test_earlier_files_do_not_count(self):
        (self.etc / '10-early.conf').write_text('net.ipv6.conf.all.forwarding = 0\n')
        self.assertEqual(exit_node.later_overrides({'net.ipv6.conf.all.forwarding'}), [])

    def test_sysctl_conf_counts_as_later(self):
        (self.root / 'sysctl.conf').write_text('#net.ipv6.conf.all.forwarding=1\nnet.ipv6.conf.all.forwarding=0\n')
        self.assertEqual(len(exit_node.later_overrides({'net.ipv6.conf.all.forwarding'})), 1)

    def test_remove_is_a_noop_on_an_ordinary_node(self):
        host = self.host()
        exit_node.remove()
        self.assertEqual(host.order, [])

    def test_remove_undoes_install(self):
        host = self.host()
        exit_node.install(ENTRY)
        host.order.clear()
        exit_node.remove()
        self.assertEqual(host.routes, [])
        self.assertFalse(self.conf.exists())
        self.assertEqual(host.order, ['net.ipv6.conf.all.forwarding', 'net.ipv6.conf.enp88s0.accept_ra'])
        self.assertEqual(host.sysctl['net.ipv6.conf.enp88s0.accept_ra'], '1')


if __name__ == '__main__':
    unittest.main()
