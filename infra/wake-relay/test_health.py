import unittest

import health as h

NOW = 1_000_000.0


class Evaluate(unittest.TestCase):
    def test_recent_round_is_healthy(self):
        ok, reason = h.evaluate(5000, {'at': NOW - 120, 'up': 11, 'total': 11, 'down': []}, NOW)
        self.assertTrue(ok)
        self.assertIn('11/11', reason)

    def test_recent_round_with_down_nodes_is_still_healthy_and_says_so(self):
        # The relay is healthy even when the cluster is not; the reason names the gap.
        ok, reason = h.evaluate(5000, {'at': NOW - 60, 'up': 9, 'total': 11, 'down': ['zachd-ubuntu-5']}, NOW)
        self.assertTrue(ok)
        self.assertIn('zachd-ubuntu-5', reason)

    def test_stale_round_is_unhealthy(self):
        self.assertFalse(h.evaluate(5000, {'at': NOW - 900}, NOW)[0])

    def test_no_heartbeat_after_grace_is_unhealthy(self):
        self.assertFalse(h.evaluate(400, None, NOW)[0])

    def test_just_booted(self):
        self.assertTrue(h.evaluate(40, None, NOW)[0])
        # a heartbeat left over from before the reboot is not held against it during grace
        self.assertTrue(h.evaluate(40, {'at': NOW - 86400}, NOW)[0])


if __name__ == '__main__':
    unittest.main()
