import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch
spec = importlib.util.spec_from_file_location('exporter', Path(__file__).resolve().parents[1] / 'scripts/exporter.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

class BackupTest(unittest.TestCase):
    def test_missing_schedule_and_success_fail_closed(self):
        with patch.dict(os.environ, BACKUP_NAMESPACES='["missing"]'):
            self.assertEqual(m.backup_metrics([], [], 1000), ['home_backup_age_seconds{namespace="missing"} 1000'])
    def test_only_successful_completion_resets_age(self):
        schedules = [{'metadata':{'namespace':'test'}, 'spec':{'backup':{ 'schedule':'weekly'}}}]
        def backup(reason, stamp):
            return {'metadata':{'namespace':'test'},'status':{'conditions':[{'type':'Completed','status':'True','reason':reason,'lastTransitionTime':stamp}]}}
        with patch.dict(os.environ, BACKUP_NAMESPACES='[]'):
            result = m.backup_metrics(schedules,[backup('Succeeded','1970-01-01T00:10:00Z'),backup('Failed','1970-01-01T00:15:00Z')],1000)
        self.assertEqual(result,['home_backup_age_seconds{namespace="test"} 400.0'])

class CredentialExpiryTest(unittest.TestCase):
    def test_dates_become_timestamps(self):
        self.assertEqual(m.credential_metrics([{'name': 'tok', 'expires': '1970-01-02T00:00:00Z'}]),
                         ['home_credential_expiry_timestamp_seconds{credential="tok"} 86400.0'])
    def test_a_naive_date_is_utc(self):
        self.assertEqual(m.credential_metrics([{'name': 'tok', 'expires': '1970-01-02'}]),
                         ['home_credential_expiry_timestamp_seconds{credential="tok"} 86400.0'])
    def test_a_bad_or_missing_date_fails_closed(self):
        self.assertEqual(m.credential_metrics([{'name': 'a', 'expires': 'next year'}, {'name': 'b'}]),
                         ['home_credential_expiry_timestamp_seconds{credential="a"} 0',
                          'home_credential_expiry_timestamp_seconds{credential="b"} 0'])
    def test_names_cannot_break_the_exposition(self):
        self.assertEqual(m.credential_metrics([{'name': 'x"} 1\nevil', 'expires': '1970-01-01T00:00:01Z'}]),
                         ['home_credential_expiry_timestamp_seconds{credential="x1evil"} 1.0'])

if __name__ == '__main__': unittest.main()
