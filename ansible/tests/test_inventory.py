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
        self.assertEqual(apply.CI_NODES, {n for n in group('k3s') if host_vars(n)['ci_runner']})
        self.assertEqual(set(apply.POWER_PROFILES), {n for n in group('k3s') if host_vars(n)['power_profile']})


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
            if role in ('host_files', 'upgrade'):
                continue  # host_files maps its own paths; upgrade writes none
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
