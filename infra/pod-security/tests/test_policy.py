import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('admission', ROOT / 'apply.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
POLICY = json.loads((ROOT / 'policy.json').read_text())


class Policy(unittest.TestCase):
    def test_default_and_exceptions_are_explicit(self):
        self.assertEqual(module.level('new-app', POLICY), 'baseline')
        self.assertEqual(module.level('fsu', POLICY), 'restricted')
        self.assertEqual(module.level('kubevirt', POLICY), 'privileged')
        self.assertTrue(all(POLICY['exceptions'].values()))
        self.assertEqual(module.level('vmlab', POLICY), 'baseline')
        self.assertEqual(module.level('arc-talaria', POLICY), 'baseline')

    def test_version_pinned_for_all_modes(self):
        labels = module.labels('docs', POLICY)
        for mode in ['enforce', 'audit', 'warn']:
            self.assertEqual(labels[f'pod-security.kubernetes.io/{mode}-version'], 'v1.35')
        self.assertEqual(labels['pod-security.kubernetes.io/enforce'], 'baseline')
        self.assertEqual(labels['pod-security.kubernetes.io/audit'], 'restricted')

    def test_audit_does_not_remove_dangerous_fields(self):
        original = {'spec': {'hostPID': True, 'serviceAccountName': 'app',
                    'containers': [{'name': 'app', 'image': 'test', 'securityContext': {'privileged': True}}],
                    'volumes': [{'name': 'host', 'hostPath': {'path': '/'}}]}}
        pod = module.audit_pod(original, 'scratch')
        self.assertTrue(pod['spec']['hostPID'])
        self.assertTrue(pod['spec']['containers'][0]['securityContext']['privileged'])
        self.assertEqual(pod['spec']['volumes'], original['spec']['volumes'])
        self.assertEqual(original['spec']['serviceAccountName'], 'app')
        self.assertEqual(pod['spec']['serviceAccountName'], 'default')

    def test_dormant_cronjob_and_runner_templates_are_checked(self):
        template = {'spec': {'containers': [{'name': 'x', 'image': 'test'}]}}
        objects = [dict(kind='CronJob', metadata={'namespace': 'app', 'name': 'scheduled'},
                        spec={'jobTemplate': {'spec': {'template': template}}}),
                   dict(kind='AutoscalingRunnerSet', metadata={'namespace': 'ci', 'name': 'runner'},
                        spec={'template': template})]
        self.assertEqual(len(list(module.templates(objects))), 2)

    def test_stateful_claim_becomes_pvc_not_hostpath(self):
        obj = {'kind': 'StatefulSet', 'metadata': {'namespace': 'db', 'name': 'db'},
               'spec': {'template': {'spec': {'containers': [{'name': 'db', 'image': 'test'}]}},
                        'volumeClaimTemplates': [{'metadata': {'name': 'data'}}]}}
        template = next(module.templates([obj]))[2]
        self.assertIn('persistentVolumeClaim', template['spec']['volumes'][0])
        self.assertNotIn('volumes', obj['spec']['template']['spec'])



ns_spec = importlib.util.spec_from_file_location('namespace', ROOT / 'namespace.py')
namespace = importlib.util.module_from_spec(ns_spec)
ns_spec.loader.exec_module(namespace)
REPO = ROOT.parents[1]


class Namespaces(unittest.TestCase):
    def test_declared_once_with_a_reason(self):
        groups = [set(POLICY['namespaces']), set(POLICY['created_elsewhere']), set(POLICY['transient'])]
        for i, a in enumerate(groups):
            for b in groups[i + 1:]:
                self.assertFalse(a & b)
        for group in ('namespaces', 'created_elsewhere', 'transient'):
            self.assertTrue(all(POLICY[group].values()), group)

    def test_every_level_names_a_declared_namespace(self):
        declared = set(POLICY['namespaces']) | set(POLICY['created_elsewhere'])
        self.assertEqual(set(POLICY['restricted']) - declared, set())
        self.assertEqual(set(POLICY['exceptions']) - declared, set())

    def test_runner_namespaces_match_actions_runner_repos(self):
        import re
        values = (REPO / 'infra/actions-runner/values.yaml').read_text()
        repos = re.findall(r'^  - name: (\S+)', values.split('\nrepos:', 1)[1].split('\n\S', 1)[0], re.M)
        arc = {n for n in POLICY['created_elsewhere'] if n.startswith('arc-')}
        self.assertEqual(arc, {'arc-' + r for r in repos})

    def test_drift(self):
        good = namespace.labels('docs', POLICY)
        problems, absent = namespace.drift({
            'docs': good, 'kube-system': namespace.labels('kube-system', POLICY),
            'stray': {}, 'psa-check-baseline-1234': {}, 'csi-smoke': {},
            'media': good}, POLICY)
        self.assertIn('stray: not declared in policy.json', problems)
        self.assertTrue(any(p.startswith('media: labels differ') for p in problems))
        self.assertEqual(len(problems), 2)
        self.assertIn('games', absent)

    def test_every_upgrade_script_ensures_a_declared_namespace(self):
        import re
        import subprocess
        files = subprocess.run(['git', 'grep', '-l', 'namespace.py" ensure', '--', '*.sh'], cwd=REPO,
                               capture_output=True, text=True, check=True).stdout.split()
        self.assertGreater(len(files), 40)
        for f in files:
            text = (REPO / f).read_text()
            for arg in re.findall(r'namespace\.py" ensure (\S+)', text):
                arg = arg.strip('"')
                if arg.startswith('$'):
                    var = arg.strip('${}')
                    m = re.search(r'^%s="?\$\{%s:-([a-z0-9-]+)\}' % (var, var), text, re.M)
                    arg = m.group(1) if m else None
                if arg is None:
                    continue  # derived at run time (actions-runner's NS_CTRL); ensure checks it then
                with self.subTest(f=f):
                    self.assertTrue(arg in POLICY['namespaces'] or namespace.transient(arg, POLICY), arg)

    def test_nothing_creates_an_unlabelled_namespace(self):
        import subprocess
        hits = subprocess.run(['git', 'grep', '-n', '-E', r'kubectl create (namespace|ns) |--create-namespace',
                               '--', '*.sh'], cwd=REPO, capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(hits, [])


if __name__ == '__main__': unittest.main()
