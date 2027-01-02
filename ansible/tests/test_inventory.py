"""Inventory and template checks that need no cluster.

    python3 -m unittest discover -s ansible/tests
"""
import sys
import unittest
from pathlib import Path

import yaml

ANSIBLE = Path(__file__).resolve().parents[1]
REPO = ANSIBLE.parent
sys.path.insert(0, str(REPO / 'infra/node-configuration'))
import power_profile  # noqa: E402

INV = ANSIBLE / 'inventory'
HOSTS = yaml.safe_load((INV / 'hosts.yml').read_text())
DEFAULTS = yaml.safe_load((INV / 'group_vars/all.yml').read_text())


def group(name, tree=None):
    tree = tree or HOSTS['all']['children']
    for key, value in tree.items():
        if key == name:
            hosts = set((value or {}).get('hosts') or {})
            for child in ((value or {}).get('children') or {}):
                hosts |= group(child, value['children'])
            return hosts
        found = group(name, (value or {}).get('children') or {}) if (value or {}).get('children') else None
        if found:
            return found
    return set()


def host_vars(name):
    return {**DEFAULTS, **(yaml.safe_load((INV / 'host_vars' / (name + '.yml')).read_text()) or {})}


class Inventory(unittest.TestCase):
    def test_every_node_has_host_vars_and_back(self):
        files = {p.stem for p in (INV / 'host_vars').glob('*.yml')}
        self.assertEqual(files, group('k3s'))

    def test_servers_and_agents_partition_the_fleet(self):
        self.assertFalse(group('servers') & group('agents'))
        self.assertEqual(group('servers') | group('agents'), group('k3s'))

    def test_every_node_records_hardware_and_kubelet_args(self):
        for name in group('k3s'):
            v = host_vars(name)
            with self.subTest(name):
                self.assertTrue({'model', 'cpu', 'ram_gib', 'nic'} <= set(v['hardware']))
                self.assertTrue(v['kubelet_args'], 'kubelet_args are per node, never a default')
                self.assertTrue(all(isinstance(x, str) for x in v['kubelet_args'].values()))

    def test_power_profiles_are_valid(self):
        for name in group('k3s'):
            p = host_vars(name)['power_profile']
            if p is None:
                continue
            with self.subTest(name):
                self.assertTrue(set(p) <= {'pl1_w', 'pl2_w', 'governor', 'epp', 'boost', 'thermald'})
                if 'pl1_w' in p or 'pl2_w' in p:
                    self.assertEqual(p.get('thermald'), 'off', 'RAPL caps need thermald off')

    def test_swap_and_swappiness_agree(self):
        for name in group('k3s'):
            v = host_vars(name)
            with self.subTest(name):
                self.assertIn(v['swap']['kind'], ('none', 'file', 'zram'))
                if v['swap']['kind'] == 'zram':
                    self.assertEqual(v['vm_swappiness'], 180)
                if v['swap']['kind'] == 'file':
                    self.assertIn('path', v['swap'])

    def test_package_lists_are_well_formed(self):
        base = yaml.safe_load((ANSIBLE / 'roles/base/defaults/main.yml').read_text())
        sys.path.insert(0, str(ANSIBLE / 'roles/base/filter_plugins'))
        from packages import undeclared_packages
        self.assertEqual(undeclared_packages(['linux-firmware-realtek', 'language-pack-en', 'zsh'],
                                             ['linux-firmware-*', 'language-pack-*']), ['zsh'])
        fleet_want = set(base['base_packages'])
        fleet_absent = set(base['base_absent_packages'])
        self.assertFalse(fleet_want & fleet_absent)
        for name in group('k3s'):
            v = host_vars(name)
            with self.subTest(name):
                for key in ('host_packages', 'host_absent_packages'):
                    self.assertTrue(all(isinstance(p, str) and p for p in v[key]), key)
                self.assertFalse(set(v['host_packages']) & set(v['host_absent_packages']))
                self.assertFalse(set(v['host_packages']) & fleet_absent, 'a host package the fleet purges')
                self.assertFalse(set(v['host_absent_packages']) & fleet_want, 'purging a base package')

    def test_data_mounts_are_well_formed(self):
        import re
        for name in group('k3s'):
            v = host_vars(name)
            paths = [m['path'] for m in v['data_mounts']]
            with self.subTest(name):
                self.assertEqual(len(paths), len(set(paths)))
                for m in v['data_mounts']:
                    self.assertTrue({'path', 'uuid', 'fstype', 'opts'} <= set(m))
                    self.assertTrue(set(m) <= {'path', 'uuid', 'fstype', 'opts', 'passno', 'required_by'})
                    self.assertRegex(m['path'], r'^/[^ ]*[^/]$')
                    self.assertNotIn(m['path'], ('/', '/boot/efi'))
                    self.assertRegex(m['uuid'], r'^[0-9a-f-]{8,36}$')
                    self.assertIn('nofail', m['opts'].split(','), 'a dead data disk must not stop the boot')
                    for unit in m.get('required_by', []):
                        self.assertRegex(unit, r'^[a-z0-9@_-]+$', 'a service name, no .service')
                    if name in group('servers'):
                        self.assertNotIn('k3s', m.get('required_by', []), 'etcd must start without a data disk')

    def test_versions_are_well_formed(self):
        import re
        k3s_upgrade = (REPO / 'scripts/k3s/k3s_upgrade.py').read_text()
        k3s_re = re.search(r'VERSION = re.compile\(r"(.+?)"\)', k3s_upgrade).group(1)
        self.assertRegex(DEFAULTS['k3s_version'], k3s_re)
        self.assertRegex(DEFAULTS['tailscale_version'], r'^\d+\.\d+\.\d+$')
        for name in group('k3s'):
            with self.subTest(name):
                self.assertRegex(host_vars(name).get('kernel_version', ''), r'^\d+\.\d+\.\d+-\d+-[a-z]+$')

    def test_apply_py_reads_the_same_inventory(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('apply', REPO / 'infra/node-configuration/apply.py')
        apply = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(apply)
        self.assertEqual(apply.NODE_IP_V6, {n: host_vars(n)['node_ip_v6'] for n in group('k3s') if host_vars(n)['node_ip_v6']})


try:
    import jinja2
except ImportError:  # CI installs it; the check needs ansible-core anyway
    jinja2 = None


@unittest.skipUnless(jinja2, 'jinja2 not installed')
class PowerTemplate(unittest.TestCase):
    """roles/power's template must render exactly what power_profile.py writes."""

    def render(self, profile):
        # The template module's defaults: trim_blocks on, lstrip_blocks off.
        env = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True, undefined=jinja2.StrictUndefined)
        text = (ANSIBLE / 'roles/power/templates/selfhosted-power-profile.j2').read_text()
        return env.from_string(text).render(power_profile=profile)

    def test_matches_power_profile_py(self):
        profiles = [host_vars(n)['power_profile'] for n in sorted(group('k3s'))]
        profiles = [p for p in profiles if p] + [{'boost': True}, {'pl1_w': 10}]
        for p in profiles:
            with self.subTest(p):
                want = power_profile.script_text({k: v for k, v in p.items() if k != 'thermald'})
                self.assertEqual(self.render(p), want)

    def test_unit_matches(self):
        unit = (ANSIBLE / 'roles/power/files/selfhosted-power-profile.service').read_text()
        self.assertEqual(unit, power_profile.UNIT_TEXT % power_profile.SCRIPT)


if __name__ == '__main__':
    unittest.main()


class RoleFiles(unittest.TestCase):
    """copy/template never create a parent directory, and --check can't see one
    missing (zachd-ubuntu-2 had no tailscaled.service.d). Every role lists the
    directories it writes into, so the file module makes them and --check
    reports them."""

    def _tasks(self, tasks):
        for t in tasks or []:
            yield t
            for key in ('block', 'rescue', 'always'):
                yield from self._tasks(t.get(key))

    def test_every_destination_directory_is_created(self):
        import os
        for path in sorted((ANSIBLE / 'roles').glob('*/tasks/main.yml')):
            role = path.parts[-3]
            if role in ('host_files', 'data_mounts', 'upgrade'):
                continue  # host_files and data_mounts map their own paths; upgrade writes none
            tasks = list(self._tasks(yaml.safe_load(path.read_text())))
            listed = set()
            for t in tasks:
                if t.get('name') == 'Directories this role writes into':
                    loop = t['loop']
                    listed |= set(loop if isinstance(loop, list) else [])
            for t in tasks:
                for module in ('ansible.builtin.copy', 'ansible.builtin.template'):
                    args = t.get(module)
                    if not args:
                        continue
                    dests = [args['dest']]
                    if '{{ item.dest }}' in args['dest']:
                        dests = [i['dest'] for i in t['loop']]
                    elif '{{ item }}' in args['dest']:
                        dests = [args['dest'].replace('{{ item }}', i) for i in t['loop']]
                    for dest in dests:
                        d = os.path.dirname(dest.replace('{{k3s_service}}', '{{ k3s_service }}')
                                            .replace('"{{ k3s_service }}"', '{{ k3s_service }}'))
                        with self.subTest(role=role, dest=dest):
                            self.assertIn(d, listed, f'{role}: add {d} to "Directories this role writes into"')


class NodehostRetries(unittest.TestCase):
    """The stderr kubectl prints when an exec never started must be retried."""

    # Seen in real runs: #541 (connection refused during the #424 restarts),
    # #544 (the 503 during the 19:17 etcd election on 2026-12-31).
    SEEN = [
        b'error: error sending request: Post "https://10.43.0.1:443/api/v1/...": '
        b'dial tcp 10.43.0.1:443: connect: connection refused',
        b'E0101 03:17:17.795008  165489 memcache.go:265] "Unhandled Error" '
        b'err="couldn\'t get current server API group list: the server is currently '
        b'unable to handle the request"\nError from server (ServiceUnavailable): apiserver not ready',
        b'error: Internal error occurred: error sending request: websocket: close 1006 (abnormal closure): unexpected EOF',
    ]

    def test_setup_errors_cover_seen_failures(self):
        import ast
        src = (ANSIBLE / 'plugins/connection/nodehost.py').read_text()
        tree = ast.parse(src)
        errors = next(ast.literal_eval(n.value) for n in tree.body
                      if isinstance(n, ast.Assign) and n.targets[0].id == 'SETUP_ERRORS')
        for err in self.SEEN:
            self.assertTrue(any(e in err for e in errors), err)
