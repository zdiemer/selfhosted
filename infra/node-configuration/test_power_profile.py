import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import power_profile

PROFILE = {'pl1_w': 45, 'pl2_w': 55, 'governor': 'powersave', 'epp': 'balance_performance'}


class PowerProfile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.rapl, self.cpus = root / 'rapl', root / 'cpu'
        self.rapl.mkdir()
        (self.rapl / 'constraint_0_power_limit_uw').write_text('100000000\n')
        (self.rapl / 'constraint_1_power_limit_uw').write_text('125000000\n')
        for n in range(4):
            d = self.cpus / ('cpu%d' % n) / 'cpufreq'
            d.mkdir(parents=True)
            (d / 'scaling_governor').write_text('performance\n')
            (d / 'energy_performance_preference').write_text('performance\n')
        (self.cpus / 'cpufreq').mkdir()  # policy dir that the cpu[0-9]* glob must skip
        (self.cpus / 'cpufreq' / 'boost').write_text('1\n')
        bindir = root / 'bin'
        bindir.mkdir()
        for key, value in (('SCRIPT', bindir / 'selfhosted-power-profile'),
                           ('MARKER', root / 'state' / 'thermald-disabled'),
                           ('UNIT', root / 'selfhosted-power-profile.service'),
                           ('RAPL', self.rapl), ('CPUS', self.cpus)):
            p = patch.object(power_profile, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.calls = []
        p = patch.object(power_profile, 'systemctl', self.fake_systemctl)
        p.start()
        self.addCleanup(p.stop)

    thermald_active = False
    thermald_installed = True

    def fake_systemctl(self, *args, check=True):
        self.calls.append(args)
        if args == ('restart', power_profile.NAME):  # what systemd would do: run ExecStart
            subprocess.run(['sh', str(power_profile.SCRIPT)], check=True)
        if args[0] == 'is-active':
            return 0 if self.thermald_active else 3
        if args[0] == 'cat':
            return 0 if self.thermald_installed else 1
        if args == ('disable', '--now', power_profile.THERMALD):
            self.thermald_active = False
        if args == ('enable', '--now', power_profile.THERMALD):
            self.thermald_active = True
        return 0

    def test_install_applies_and_persists(self):
        result = power_profile.install(PROFILE)
        self.assertIn('(persisted)', result)
        self.assertEqual(power_profile.current(), {**PROFILE, 'boost': True})
        self.assertEqual(self.calls, [('daemon-reload',), ('enable', power_profile.NAME),
                                      ('restart', power_profile.NAME),
                                      ('is-active', '--quiet', 'thermald.service')])
        unit = power_profile.UNIT.read_text()
        self.assertIn('ExecStart=%s' % power_profile.SCRIPT, unit)
        self.assertIn('After=cpufrequtils.service', unit)
        self.assertIn('Before=thermald.service', unit)
        self.assertIn('WantedBy=multi-user.target', unit)
        self.assertEqual(power_profile.SCRIPT.stat().st_mode & 0o777, 0o755)

    def test_install_restarts_running_thermald(self):
        self.thermald_active = True
        power_profile.install(PROFILE)
        self.assertEqual(self.calls[-1], ('restart', 'thermald.service'))

    def test_thermald_off_disables_it_and_dropping_the_key_restores_it(self):
        self.thermald_active = True
        result = power_profile.install({**PROFILE, 'thermald': 'off'})
        self.assertIn('(persisted)', result)
        self.assertFalse(self.thermald_active)
        self.assertTrue(power_profile.MARKER.exists())
        self.assertNotIn(('restart', power_profile.THERMALD), self.calls)
        power_profile.install(PROFILE)
        self.assertTrue(self.thermald_active)
        self.assertFalse(power_profile.MARKER.exists())

    def test_remove_restores_thermald(self):
        self.thermald_active = True
        power_profile.install({**PROFILE, 'thermald': 'off'})
        with patch.object(power_profile.subprocess, 'run'):
            power_profile.remove()
        self.assertTrue(self.thermald_active)
        self.assertFalse(power_profile.MARKER.exists())

    def test_thermald_off_when_not_installed(self):
        self.thermald_installed = False
        self.assertIn('(persisted)', power_profile.install({**PROFILE, 'thermald': 'off'}))
        self.assertFalse(power_profile.MARKER.exists())

    def test_thermald_rejects_other_values(self):
        self.assertIn('FAILED', power_profile.install({**PROFILE, 'thermald': 'on'}))

    def test_boost_off(self):
        result = power_profile.install({'governor': 'powersave', 'boost': False})
        self.assertIn('(persisted)', result)
        self.assertEqual((self.cpus / 'cpufreq' / 'boost').read_text().strip(), '0')

    def test_install_is_idempotent(self):
        power_profile.install(PROFILE)
        before = power_profile.SCRIPT.read_text(), power_profile.UNIT.read_text()
        self.assertIn('(persisted)', power_profile.install(PROFILE))
        self.assertEqual(before, (power_profile.SCRIPT.read_text(), power_profile.UNIT.read_text()))

    def test_install_reports_values_that_did_not_stick(self):
        with patch.object(power_profile, 'systemctl', lambda *a, check=True: 3):  # unit never runs
            result = power_profile.install(PROFILE)
        self.assertTrue(result.startswith('power profile: FAILED'), result)

    def test_partial_profile_only_touches_its_keys(self):
        text = power_profile.script_text({'pl1_w': 40})
        self.assertIn('constraint_0_power_limit_uw', text)
        self.assertNotIn('constraint_1', text)
        self.assertNotIn('scaling_governor', text)

    def test_remove(self):
        self.assertEqual(power_profile.remove(), 'power profile: none')
        power_profile.install(PROFILE)
        with patch.object(power_profile.subprocess, 'run'):
            self.assertIn('removed', power_profile.remove())
        self.assertFalse(power_profile.UNIT.exists())
        self.assertFalse(power_profile.SCRIPT.exists())


if __name__ == '__main__':
    unittest.main()
