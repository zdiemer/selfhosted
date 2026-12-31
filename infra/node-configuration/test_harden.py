import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import harden


class Transaction(unittest.TestCase):
    def setUp(self):
        p = patch('harden.subprocess.run')
        p.start()
        self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for key in ('SYSCTL', 'DUMPS', 'CONFIG', 'PROC', 'BACKUP'):
            p = patch.object(harden, key, root / key)
            p.start()
            self.addCleanup(p.stop)
        self.stale = root / '60-buildkit-userns.conf'
        p = patch.object(harden, 'SUPERSEDED', (self.stale,))
        p.start()
        self.addCleanup(p.stop)
        self.policy = 'net.ipv4.conf.*.send_redirects=0\n'
        self.paths = [harden.PROC / 'net/ipv4/conf' / name / 'send_redirects'
                      for name in ('all', 'default', 'eth0.42')]
        for path in self.paths:
            path.parent.mkdir(parents=True)
            path.write_text('1\n')
        harden.CONFIG.write_text('unchanged')
        harden.CONFIG.chmod(0o644)
        harden.SYSCTL.write_text('original')
        p = patch.object(harden, 'service', return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def restored(self):
        self.assertTrue(all(p.read_text() == '1\n' for p in self.paths))
        self.assertEqual(harden.CONFIG.stat().st_mode & 0o777, 0o644)
        self.assertEqual(harden.CONFIG.read_text(), 'unchanged')
        self.assertEqual(harden.SYSCTL.read_text(), 'original')
        self.assertFalse(harden.DUMPS.exists())

    def command(self, program, *args):
        if program.endswith('systemd-sysctl'):
            for path in self.paths:
                path.write_text('0\n')

    def test_apply_idempotence_and_rollback(self):
        with patch.object(harden, 'run', side_effect=self.command) as run:
            harden.main('check', self.policy)
            self.restored()
            harden.main('apply', self.policy)
            self.assertEqual(harden.BACKUP.stat().st_mode & 0o777, 0o600)
            run.reset_mock()
            harden.main('apply', self.policy)
            run.assert_not_called()
            harden.main('rollback', self.policy)
            self.restored()

    def test_failed_health_check(self):
        def fail(program, *args):
            self.command(program, *args)
            if program == 'systemctl':
                raise RuntimeError('service')
        with patch.object(harden, 'run', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'service'):
                harden.main('apply', self.policy)
        self.restored()

    def test_policy_scope(self):
        policy = Path(__file__).with_name('99-z-k3s-security.conf').read_text()
        for key in ('forwarding', 'accept_ra', 'rp_filter', 'apparmor_parser', 'max_map_count'):
            self.assertNotIn(key, policy)
        self.assertIn('kernel.core_pattern=|/bin/false', policy)
        # Restored to Ubuntu's default: only explicit AppArmor profiles (buildkit,
        # steam-headless) may grant an unprivileged process a user namespace.
        self.assertIn('kernel.apparmor_restrict_unprivileged_userns=1', policy)

    def test_superseded_userns_override_is_removed_and_restored(self):
        self.stale.write_text('kernel.apparmor_restrict_unprivileged_userns=0\n')
        with patch.object(harden, 'run', side_effect=self.command):
            harden.main('apply', self.policy)
            self.assertFalse(self.stale.exists())
            harden.main('rollback', self.policy)
        self.assertEqual(self.stale.read_text(), 'kernel.apparmor_restrict_unprivileged_userns=0\n')
