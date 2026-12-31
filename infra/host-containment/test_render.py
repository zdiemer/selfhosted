import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('guard', Path(__file__).with_name('apply.py'))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def node(name, *addresses, server=False):
    labels = {'node-role.kubernetes.io/control-plane': 'true'} if server else {}
    return {'metadata': {'name': name, 'labels': labels}, 'spec': {'podCIDR': '10.42.3.0/24'},
            'status': {'addresses': [{'type': 'InternalIP', 'address': a} for a in addresses]}}


class Render(unittest.TestCase):
    def test_ipv4_only_cluster_renders_valid_empty_sets(self):
        nodes = [node('a', '192.168.4.21', server=True), node('b', '192.168.4.22')]
        rules = guard.render(nodes[1], nodes)
        self.assertIn('set nodes6 { type ipv6_addr; }', rules)
        self.assertIn('set control6 { type ipv6_addr; }', rules)
        self.assertNotIn('elements = {  }', rules)
        # Stale set members must not survive a reinstall: replace, don't flush.
        self.assertLess(rules.index('add table'), rules.index('delete table'))
        self.assertNotIn('flush table', rules)
        self.assertIn('set nodes { type ipv4_addr; elements = { 192.168.4.21, 192.168.4.22 }; }', rules)

    def test_stable_ipv6_pins_are_kept(self):
        nodes = [node('a', '192.168.4.21', 'fd35::5204', server=True), node('b', '192.168.4.22')]
        rules = guard.render(nodes[1], nodes)
        self.assertIn('set nodes6 { type ipv6_addr; elements = { fd35::5204 }; }', rules)
        self.assertIn('set control4 { type ipv4_addr; elements = { 192.168.4.21 }; }', rules)


if __name__ == '__main__':
    unittest.main()
