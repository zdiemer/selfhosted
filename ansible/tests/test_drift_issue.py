"""drift_issue.py: parsing, redaction, and what it does on GitHub in each state.

    python3 -m unittest discover -s ansible/tests

A fake `gh` on PATH answers `issue list` / `label list` from the environment
and logs every call, so nothing reaches GitHub.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ANSIBLE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ANSIBLE))
import drift_issue  # noqa: E402

DRIFT = """# Node drift report

From `ansible-playbook site.yml --check --diff`, 2027-01-01 09:00 UTC.
Each line is a setting where the host differs from the inventory (`ansible/`).

| Node | Drifted | Failed |
|---|---|---|
| zachd-ubuntu | 0 | 0 |
| zachd-ubuntu-4 | 1 | 0 |

Clean: zachd-ubuntu

## zachd-ubuntu-4

- `base`: Cap journald storage: /etc/systemd/journald.conf.d/size-limit.conf: host has `SystemMaxUse=200M`; want `SystemMaxUse=500M`
"""

CLEAN = """# Node drift report

From `ansible-playbook site.yml --check --diff`, 2027-01-02 09:00 UTC.
Each line is a setting where the host differs from the inventory (`ansible/`).

| Node | Drifted | Failed |
|---|---|---|
| zachd-ubuntu | 0 | 0 |
| zachd-ubuntu-4 | 0 | 0 |

Clean: zachd-ubuntu, zachd-ubuntu-4
"""

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ['GH_LOG'], 'a') as f:
    f.write(json.dumps({'args': sys.argv[1:], 'stdin': sys.stdin.read() if '--body-file' in sys.argv else None}) + '\\n')
if sys.argv[1:3] == ['issue', 'list']:
    print(os.environ.get('GH_ISSUES', '[]'))
elif sys.argv[1:3] == ['label', 'list']:
    print(os.environ.get('GH_LABELS', '[]'))
elif sys.argv[1:3] == ['issue', 'create']:
    print('https://github.com/zdiemer/selfhosted/issues/999')
"""


class Parsing(unittest.TestCase):
    def test_table_sections_and_clean(self):
        rows, sections, clean = drift_issue.parse(DRIFT)
        self.assertEqual(rows, [('zachd-ubuntu', 0, 0), ('zachd-ubuntu-4', 1, 0)])
        self.assertEqual(list(sections), ['zachd-ubuntu-4'])
        self.assertEqual(clean, ['zachd-ubuntu'])

    def test_signature_ignores_the_timestamp(self):
        later = DRIFT.replace('09:00 UTC', '10:00 UTC')
        self.assertEqual(drift_issue.signature(drift_issue.parse(DRIFT)[1]),
                         drift_issue.signature(drift_issue.parse(later)[1]))

    def test_redact_credential_assignments(self):
        line = "- `x`: /etc/foo.conf: host has `node.session.auth.password = hunter2`; want `db_token: abc123`"
        out = drift_issue.redact(line)
        self.assertNotIn('hunter2', out)
        self.assertNotIn('abc123', out)
        self.assertIn('node.session.auth.password = «redacted»', out)

    def test_redact_leaves_ordinary_settings(self):
        line = "- `base`: x: host has `vm.swappiness=0`; want `vm.swappiness=10`"
        self.assertEqual(drift_issue.redact(line), line)


class Publishing(unittest.TestCase):
    def run_it(self, report, issues=(), labels=(), dry_run=False):
        with tempfile.TemporaryDirectory() as d:
            gh = Path(d, 'gh')
            gh.write_text(FAKE_GH)
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            log, rep = Path(d, 'log'), Path(d, 'report.md')
            log.touch()
            rep.write_text(report)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ['PATH'], GH_LOG=str(log),
                       GH_ISSUES=json.dumps(list(issues)), GH_LABELS=json.dumps(list(labels)))
            p = subprocess.run([sys.executable, str(ANSIBLE / 'drift_issue.py'), str(rep)]
                               + (['--dry-run'] if dry_run else []),
                               env=env, capture_output=True, text=True)
            calls = [json.loads(l) for l in log.read_text().splitlines()]
            return p, calls

    def verbs(self, calls):
        return [' '.join(c['args'][:2]) for c in calls]

    def test_drift_and_no_issue_opens_one_with_the_label(self):
        p, calls = self.run_it(DRIFT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.verbs(calls), ['issue list', 'label list', 'label create', 'issue create'])
        create = calls[-1]
        self.assertIn('node-drift', create['args'])
        self.assertIn('zachd-ubuntu-4', create['stdin'])
        self.assertIn('<!-- drift-signature:', create['stdin'])

    def test_same_drift_rewrites_the_body_without_a_comment(self):
        _, first = self.run_it(DRIFT, labels=[{'name': 'node-drift'}])
        body = first[-1]['stdin']
        p, calls = self.run_it(DRIFT.replace('09:00', '10:00'), issues=[{'number': 7, 'body': body}])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.verbs(calls), ['issue list', 'issue edit'])
        self.assertIn('unchanged', p.stdout)

    def test_changed_drift_comments_with_new_and_resolved(self):
        _, first = self.run_it(DRIFT, labels=[{'name': 'node-drift'}])
        body = first[-1]['stdin']
        changed = DRIFT.replace('SystemMaxUse=200M', 'SystemMaxUse=100M')
        p, calls = self.run_it(changed, issues=[{'number': 7, 'body': body}])
        self.assertEqual(self.verbs(calls), ['issue list', 'issue edit', 'issue comment'])
        comment = calls[-1]['stdin']
        self.assertIn('New:', comment)
        self.assertIn('100M', comment)
        self.assertIn('Resolved:', comment)
        self.assertIn('200M', comment)

    def test_clean_fleet_closes_the_open_issue(self):
        p, calls = self.run_it(CLEAN, issues=[{'number': 7, 'body': 'x'}])
        self.assertEqual(self.verbs(calls), ['issue list', 'issue comment', 'issue close'])

    def test_clean_fleet_and_no_issue_does_nothing(self):
        p, calls = self.run_it(CLEAN)
        self.assertEqual(self.verbs(calls), ['issue list'])

    def test_refuses_a_report_that_carries_a_credential(self):
        leaked = DRIFT.replace('want `SystemMaxUse=500M`', 'want `K10' + 'a' * 64 + '::server:abc`')
        p, calls = self.run_it(leaked)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('looks like a credential', p.stderr)
        self.assertEqual(calls, [])

    def test_no_table_touches_nothing(self):
        p, calls = self.run_it('garbage\n')
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(calls, [])

    def test_dry_run_writes_nothing(self):
        p, calls = self.run_it(DRIFT, dry_run=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.verbs(calls), ['issue list', 'label list'])
        self.assertIn('DRY-RUN gh issue create', p.stdout)


if __name__ == '__main__':
    unittest.main()
