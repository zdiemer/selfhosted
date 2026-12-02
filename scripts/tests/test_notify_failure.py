"""Only the paging units reach the relay; every other failure stays in the journal."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/notify-failure.sh'


def run(unit):
    with tempfile.TemporaryDirectory() as tmp:
        env_file = Path(tmp) / 'alert.env'
        # Port 9 refuses at once: reaching for the relay fails fast and visibly.
        env_file.write_text('SMS_RELAY_URL=http://127.0.0.1:9\nSMS_RELAY_KEY=test\nALERT_TO=2025550101\n')
        return subprocess.run(['bash', str(SCRIPT), unit], capture_output=True, text=True,
                              env={'PATH': '/usr/bin:/bin', 'HOME': tmp, 'ALERT_ENV': str(env_file)},
                              timeout=60)


class NotifyFailure(unittest.TestCase):
    def test_bookkeeping_units_do_not_notify(self):
        for unit in ('selfhosted-secrets-check.service', 'selfhosted-submodules-sync.service',
                     'selfhosted-versions-report.service', 'unknown.service'):
            with self.subTest(unit=unit):
                result = run(unit)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('not a paging unit', result.stderr)
                self.assertNotIn('sms-relay', result.stderr)

    def test_paging_units_reach_the_relay(self):
        for unit in ('selfhosted-secrets-backup.service', 'selfhosted-trading-watchdog.service'):
            with self.subTest(unit=unit):
                result = run(unit)
                self.assertNotIn('not a paging unit', result.stderr)
                self.assertIn('could not reach sms-relay', result.stderr)


if __name__ == '__main__':
    unittest.main()
