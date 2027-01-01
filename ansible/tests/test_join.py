"""join.yml writes the files k3s_node and node_ip.py own, byte for byte (#397)."""
import sys
import unittest
from pathlib import Path

import jinja2
import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parent / 'infra/node-configuration'))
import node_ip  # noqa: E402

PLAYS = yaml.safe_load((HERE / 'join.yml').read_text())
K3S_NODE = yaml.safe_load((HERE / 'roles/k3s_node/tasks/main.yml').read_text())
# Ansible renders with trim_blocks, so a {% %} line leaves no newline.
ENV = jinja2.Environment(trim_blocks=True, undefined=jinja2.StrictUndefined)


def task(plays, name):
    for play in plays:
        for t in play.get('tasks', []):
            if t.get('name', '').startswith(name):
                return t
            for sub in t.get('block', []):
                if sub.get('name', '').startswith(name):
                    return sub
    raise KeyError(name)


def loop_item(t, dest_suffix):
    for item in t['loop']:
        key = item.get('dest', item.get('name'))
        if key.endswith(dest_suffix):
            return item
    raise KeyError(dest_suffix)


class JoinFiles(unittest.TestCase):
    def test_node_ip_pin_matches_node_ip_render(self):
        item = loop_item(task(PLAYS, 'k3s config before the first start'), '20-node-ip.yaml')
        for v6 in ([], ['2600:1700::5']):
            got = ENV.from_string(item['content']).render(
                join_src={'stdout': '192.168.4.40\n'}, node_ip_v6=v6)
            self.assertEqual(got, node_ip.render(['192.168.4.40'] + v6))

    def test_config_yaml(self):
        item = loop_item(task(PLAYS, 'k3s config before the first start'), '/etc/rancher/k3s/config.yaml')
        args = ['container-log-max-size=10Mi', 'container-log-max-files=3']
        server = yaml.safe_load(ENV.from_string(item['content']).render(join_server=True, k3s_config_kubelet_args=args))
        agent = yaml.safe_load(ENV.from_string(item['content']).render(join_server=False, k3s_config_kubelet_args=args))
        self.assertEqual(server, {'secrets-encryption': True, 'kubelet-arg': args})
        self.assertEqual(agent, {'kubelet-arg': args})
        self.assertEqual(item['mode'], '0600')

    def test_server_join_files_match_k3s_node(self):
        mine = task(PLAYS, 'A server joins through')['loop']
        theirs = task([{'tasks': K3S_NODE}], 'Join URL and tls-san drop-ins')['loop']
        self.assertEqual(mine, theirs)

    def test_hosts_block_matches_k3s_node(self):
        mine = task(PLAYS, '/etc/hosts names every server')['ansible.builtin.blockinfile']
        theirs = task([{'tasks': K3S_NODE}], '/etc/hosts names every server')['ansible.builtin.blockinfile']
        self.assertEqual(mine['marker'], theirs['marker'])
        self.assertEqual(mine['path'], theirs['path'])

    def test_token_is_never_logged(self):
        for name in ('Read the join token', 'It looks like a k3s secure token', 'Install k3s'):
            self.assertIs(task(PLAYS, name).get('no_log'), True, name)


if __name__ == '__main__':
    unittest.main()
