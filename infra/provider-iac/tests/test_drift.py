import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = Path(__file__).parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT))
from run import parse_drift


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


drift = load('provider_drift', ROOT / 'drift.py')
drift_issue = load('drift_issue', REPO / 'scripts' / 'drift-issue.py')

PLAN_LINES = '\n'.join(json.dumps(m) for m in [
    {'type': 'version', 'terraform': '1.13.2'},
    {'type': 'resource_drift', 'change': {'resource': {'addr': 'digitalocean_firewall.managed["egress"]'},
                                           'action': 'update'}},
    {'type': 'planned_change', 'change': {'resource': {'addr': 'cloudflare_dns_record.managed["a"]'},
                                           'action': 'update'}},
    {'type': 'diagnostic', 'diagnostic': {'severity': 'error', 'summary': 'Unable to authenticate',
                                          'detail': 'response body: SECRET-VALUE'}},
    {'type': 'diagnostic', 'diagnostic': {'severity': 'warning', 'summary': 'Deprecated'}},
    {'type': 'change_summary', 'changes': {'add': 0, 'change': 1, 'remove': 0}},
]) + '\nnot json\n'


class ParseDrift(unittest.TestCase):
    def test_addresses_actions_and_error_summaries_only(self):
        report = parse_drift(PLAN_LINES)
        self.assertEqual(report['changes'], [{'address': 'cloudflare_dns_record.managed["a"]', 'action': 'update'}])
        self.assertEqual(report['drift'], [{'address': 'digitalocean_firewall.managed["egress"]', 'action': 'update'}])
        self.assertEqual(report['errors'], ['Unable to authenticate'])
        self.assertNotIn('SECRET-VALUE', json.dumps(report))


FAKE_TOFU = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.environ['FAKE_LOG'], 'a') as log:
        log.write(json.dumps(sys.argv[1:]) + '\\n')
    args = [a for a in sys.argv[1:] if not a.startswith('-chdir=')]
    if args[:2] == ['version', '-json']:
        print(json.dumps({'terraform_version': '1.13.2'}))
    elif args[0] == 'plan':
        sys.stdout.write(os.environ['FAKE_PLAN'])
        sys.exit(int(os.environ['FAKE_PLAN_RC']))
    ''')
FAKE_OP = '#!/bin/sh\necho "fake-vault-value-with-at-least-32-characters"\n'


class DriftAction(unittest.TestCase):
    """run.py drift end to end against fake tofu/op: it plans and never applies or saves a plan."""

    def run_drift(self, plan, rc):
        with tempfile.TemporaryDirectory() as home:
            bindir = Path(home) / 'bin'
            bindir.mkdir()
            for name, body in [('tofu', FAKE_TOFU), ('op', FAKE_OP)]:
                (bindir / name).write_text(body)
                (bindir / name).chmod(0o755)
            log = Path(home) / 'calls.jsonl'
            env = dict(os.environ, HOME=home, PATH=f'{bindir}:{os.environ["PATH"]}', FAKE_LOG=str(log),
                       FAKE_PLAN=plan, FAKE_PLAN_RC=str(rc))
            result = subprocess.run([sys.executable, str(ROOT / 'run.py'), 'cloudflare', 'drift', '--vars',
                                     str(ROOT / 'cloudflare' / 'production.json')],
                                    env=env, capture_output=True, text=True)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            state = Path(home) / '.local/state/selfhosted-provider-iac/cloudflare'
            return result, calls, sorted(p.name for p in state.iterdir())

    def test_changes(self):
        result, calls, files = self.run_drift(PLAN_LINES, 2)
        self.assertEqual(result.returncode, 2)
        report = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(report['status'], 'changes')
        plan = [c for c in calls if 'plan' in c]
        self.assertEqual(len(plan), 1)
        self.assertIn('-detailed-exitcode', plan[0])
        self.assertFalse(any(a.startswith('-out') for a in plan[0]))
        self.assertFalse(any('apply' in c for c in calls))
        self.assertNotIn('reviewed.tfplan', files)
        self.assertNotIn('fake-vault-value', result.stdout + result.stderr)

    def test_clean_and_error(self):
        result, _, _ = self.run_drift('', 0)
        self.assertEqual((result.returncode, json.loads(result.stdout.splitlines()[-1])['status']), (0, 'clean'))
        result, _, _ = self.run_drift('', 1)
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual((result.returncode, report['status'], report['errors']),
                         (1, 'error', ['tofu plan exited 1']))


class DriftRunner(unittest.TestCase):
    def fake_run(self, stdout='', stderr='', rc=1):
        return mock.patch.object(drift.subprocess, 'run', return_value=subprocess.CompletedProcess(
            [], rc, stdout=stdout, stderr=stderr))

    def test_lock_held_is_busy_not_drift(self):
        with tempfile.TemporaryDirectory() as scratch, self.fake_run(stderr='provider-iac: BlockingIOError\n'):
            self.assertEqual(drift.plan('cloudflare', Path(scratch))['status'], 'busy')

    def test_vault_failure_is_an_error_finding(self):
        stderr = 'provider-iac: Unable to read required vault reference: op://homelab/x/token\n'
        with tempfile.TemporaryDirectory() as scratch, self.fake_run(stderr=stderr):
            report = drift.plan('cloudflare', Path(scratch))
        self.assertEqual((report['status'], report['errors']),
                         ('error', ['Unable to read required vault reference: op://homelab/x/token']))

    def test_tailscale_vars_point_at_the_tracked_policy(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = drift.vars_file('tailscale', Path(scratch))
            self.assertEqual(json.loads(path.read_text()), {'policy_path': str(ROOT / 'tailscale/policy.hujson')})

    def test_markdown_lists_addresses(self):
        text = drift.findings_markdown([
            {'stack': 'cloudflare', 'status': 'changes', 'changes': [{'address': 'x.y["z"]', 'action': 'update'}],
             'errors': [], 'drift': []},
            {'stack': 'tailscale', 'status': 'error', 'changes': [], 'errors': ['a | b'], 'drift': []}])
        self.assertIn('| `cloudflare` | changes | `x.y["z"]` update |', text)
        self.assertIn('| `tailscale` | error | a / b |', text)


class DriftIssue(unittest.TestCase):
    def run_main(self, argv, open_issues, stdin=''):
        calls = []

        def gh(*args, input=None):
            calls.append(args)
            if args[:2] == ('issue', 'list'):
                return json.dumps(open_issues)
            return 'https://github.com/x/y/issues/9\n'
        with mock.patch.object(drift_issue, 'gh', gh), mock.patch.object(drift_issue.subprocess, 'run'), \
                mock.patch.object(sys, 'argv', ['drift-issue.py', *argv]), \
                mock.patch.object(sys, 'stdin', mock.Mock(read=lambda: stdin)):
            drift_issue.main()
        return [c[:2] for c in calls[1:]]

    def body(self, findings, key='provider-iac'):
        digest = drift_issue.hashlib.sha256(findings.encode()).hexdigest()[:16]
        return {'number': 7, 'body': drift_issue.marker(key, digest) + '\n' + findings}

    def test_clean_with_nothing_open_is_quiet(self):
        self.assertEqual(self.run_main(['--key', 'provider-iac', '--clean'], []), [])

    def test_clean_closes_the_open_issue(self):
        self.assertEqual(self.run_main(['--key', 'provider-iac', '--clean'], [self.body('x')]), [('issue', 'close')])

    def test_other_checks_issue_is_ignored(self):
        calls = self.run_main(['--key', 'provider-iac', '--title', 't'], [self.body('x', key='host-guard')], 'x')
        self.assertEqual(calls, [('issue', 'create')])

    def test_same_findings_edit_without_comment(self):
        self.assertEqual(self.run_main(['--key', 'provider-iac'], [self.body('x')], 'x'), [('issue', 'edit')])

    def test_changed_findings_comment(self):
        self.assertEqual(self.run_main(['--key', 'provider-iac'], [self.body('x')], 'y'),
                         [('issue', 'edit'), ('issue', 'comment')])


class ScheduledArchive(unittest.TestCase):
    """The schedule plans from a `git archive` of a few paths; every file a stack reads must be in it."""

    def archived(self):
        script = (REPO / 'dev/agent-workspace/provider-drift/provider-drift.sh').read_text()
        command = re.search(r'archive "\$ref" (.*?)\|', script, re.S).group(1)
        return [p for p in command.replace('\\', ' ').split() if not p.startswith('-')]

    def test_every_stack_file_reference_is_archived(self):
        archived = self.archived()
        self.assertIn('infra/provider-iac', archived)
        for tf in ROOT.glob('*/*.tf'):
            for relative in re.findall(r'file\("\$\{path\.module\}/([^"]+)"\)', tf.read_text()):
                path = (tf.parent / relative).resolve().relative_to(REPO).as_posix()
                with self.subTest(tf=tf.name, path=path):
                    self.assertTrue(any(path == a or path.startswith(a + '/') for a in archived), path)

    def test_helpers_drift_py_runs_are_archived(self):
        archived = self.archived()
        for path in ['scripts/op-session.sh', 'scripts/lib', 'scripts/drift-issue.py']:
            self.assertIn(path, archived)


if __name__ == '__main__':
    unittest.main()
