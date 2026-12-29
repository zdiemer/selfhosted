import json
import unittest
from pathlib import Path

import wake_relay as w

NODE = {'name': 'zachd-ubuntu-4', 'ip': '192.168.4.27', 'mac': '38:05:25:3b:30:83', 'probe': 10250,
        'amt': {'tls': True, 'item': 'infra-amt-zachd-ubuntu-4'}}
NO_WOL = {'name': 'zachd-ubuntu-laptop', 'ip': '192.168.4.39', 'mac': None, 'probe': 10250}


class MagicPacket(unittest.TestCase):
    def test_layout(self):
        p = w.magic_packet('00:d8:61:62:00:d1')
        self.assertEqual(len(p), 102)
        self.assertEqual(p[:6], b'\xff' * 6)
        self.assertEqual(p[6:12], bytes.fromhex('00d8616200d1'))
        self.assertEqual(p[-6:], bytes.fromhex('00d8616200d1'))

    def test_rejects_short_mac(self):
        with self.assertRaises(ValueError):
            w.magic_packet('00:11:22')


class Classify(unittest.TestCase):
    def test_states(self):
        self.assertEqual(w.classify(True, False), 'up')
        self.assertEqual(w.classify(False, True), 'booting')
        self.assertEqual(w.classify(False, False), 'down')


class Plan(unittest.TestCase):
    def test_up_or_booting_is_left_alone(self):
        self.assertEqual(w.plan(NODE, 'up', 8, 1000, {}, True), [])
        self.assertEqual(w.plan(NODE, 'booting', 8, 1000, {}, True), [])

    def test_down_and_amt_off_gets_both(self):
        self.assertEqual(w.plan(NODE, 'down', 8, 1000, {}, True), ['wol', 'amt-on'])

    def test_amt_never_asked_to_power_on_a_running_machine(self):
        # down on the network but AMT says S0: hung, not off. Only WoL (harmless).
        self.assertEqual(w.plan(NODE, 'down', 2, 1000, {}, True), ['wol'])

    def test_amt_unreachable_still_sends_wol(self):
        self.assertEqual(w.plan(NODE, 'down', None, 1000, {}, True), ['wol'])

    def test_amt_rate_limited(self):
        st = {'amt_sent': {'zachd-ubuntu-4': 1000}}
        self.assertEqual(w.plan(NODE, 'down', 8, 1000 + 60, st, True), ['wol', 'amt-wait'])
        self.assertEqual(w.plan(NODE, 'down', 8, 1000 + w.AMT_RETRY_S, st, True), ['wol', 'amt-on'])

    def test_hold_respected_only_in_auto(self):
        st = {'holds': {'zachd-ubuntu-4': 5000}}
        self.assertEqual(w.plan(NODE, 'down', 8, 1000, st, True), ['held'])
        self.assertEqual(w.plan(NODE, 'down', 8, 1000, st, False), ['wol', 'amt-on'])
        self.assertEqual(w.plan(NODE, 'down', 8, 6000, st, True), ['wol', 'amt-on'])  # expired

    def test_node_without_any_path(self):
        self.assertEqual(w.plan(NO_WOL, 'down', None, 1000, {}, True), ['no-remote-wake'])


class Inventory(unittest.TestCase):
    def test_nodes_json_is_consistent(self):
        nodes = json.loads((Path(w.__file__).parent / 'nodes.json').read_text())['nodes']
        names = [n['name'] for n in nodes]
        self.assertEqual(len(names), len(set(names)))
        for n in nodes:
            self.assertIn(n['probe'], (443, 6443, 10250))
            if n['mac']:
                w.magic_packet(n['mac'])
            if 'amt' in n:
                self.assertTrue(n['amt']['item'].startswith('infra-amt-'))


if __name__ == '__main__':
    unittest.main()
