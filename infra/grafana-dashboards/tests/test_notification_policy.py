"""Routing checks: only the page list reaches ntfy; only ntfy outage gets email."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from notification_policy import EMAIL, PAGE, notification_settings

RULES = json.loads((ROOT / 'alerts/rules.json').read_text())


class RoutingTest(unittest.TestCase):
    def test_page_list_names_real_rules(self):
        # A typo here would silently stop a page.
        self.assertLessEqual(PAGE | {EMAIL}, {r['uid'] for r in RULES})

    def test_owned_rule_routes(self):
        cfg = json.loads((ROOT / 'notifications.json').read_text()) | {'enabled': True}
        for rule in RULES:
            with self.subTest(rule=rule['uid']):
                result = notification_settings(rule, cfg)
                if rule['uid'] not in PAGE | {EMAIL}:
                    self.assertEqual(result, {'receiver': 'unwired'})
                else:
                    expected = 'ntfy-primary'
                    if rule['uid'] == EMAIL:
                        expected = 'notification-path-email'
                    self.assertEqual(result['receiver'], expected)
                    self.assertEqual(result['repeat_interval'], '24h')
                    self.assertEqual(result['group_wait'], '30s')
                    if rule['uid'] != EMAIL:
                        self.assertEqual(result['group_by'], ['grafana_folder', 'alertname'])
                self.assertEqual(notification_settings(rule, cfg | {'enabled': False}), {'receiver': 'unwired'})

    def test_routine_conditions_stay_quiet(self):
        # The rules that made up most of the noise before 2026-12-02.
        for uid in ('sh-gateway-disconnected', 'sh-cronjob-overdue',
                    'sh-deployment-unavailable', 'sh-container-stuck',
                    'sh-container-oom', 'sh-notification-delivery', 'sh-job-failed'):
            self.assertNotIn(uid, PAGE)


if __name__ == '__main__':
    unittest.main()
