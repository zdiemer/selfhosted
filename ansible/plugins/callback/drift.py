"""Collect every changed (= drifted, in --check) task per host into a Markdown report.

Enabled by ansible.cfg. Writes $DRIFT_REPORT (default ./drift-report.md).
Phase 4 (#398) posts this file to an issue.
"""
import datetime
import os

from ansible import context
from ansible.playbook.handler import Handler
from ansible.plugins.callback import CallbackBase

DOCUMENTATION = r"""
name: drift
type: aggregate
short_description: Markdown drift report from a --check run
description: Lists each changed task per host, with its message or diff target.
"""


def _detail(result):
    r = result._result
    if 'msg' in r and result._task.action in ('debug', 'ansible.builtin.debug'):
        msg = r['msg']
        return msg if isinstance(msg, str) else repr(msg)
    if r.get('stdout'):
        lines = r['stdout'].strip().splitlines()
        return ', '.join(lines[:12]) + (' (+%d more)' % (len(lines) - 12) if len(lines) > 12 else '')
    diffs = r.get('diff') or []
    for d in diffs if isinstance(diffs, list) else [diffs]:
        if not isinstance(d, dict):
            continue
        before, after = d.get('before'), d.get('after')
        if isinstance(before, str) and isinstance(after, str):
            if not before:
                return 'missing: ' + str(result._task.args.get('dest') or r.get('dest') or r.get('path') or d.get('after_header'))
            path = result._task.args.get('dest') or result._task.args.get('path') or r.get('dest') or r.get('path') or d.get('before_header')
            if result._task.action.endswith('lineinfile'):
                return '%s: want `%s`' % (path, result._task.args.get('line'))
            b, a = _settings(before), _settings(after)
            if b == a:
                return 'comments only: %s' % path
            gone, new = [x for x in b if x not in a], [x for x in a if x not in b]
            return '%s: %s' % (path, '; '.join(['host has `%s`' % x for x in gone[:4]]
                                              + ['want `%s`' % x for x in new[:4]]))
        if d.get('before_header'):
            return 'differs: ' + d['before_header']
        if isinstance(before, dict) and isinstance(after, dict):
            changed = {k: (before.get(k), after.get(k)) for k in after if before.get(k) != after.get(k)}
            if changed:
                return '%s: %s' % (r.get('path') or r.get('dest') or '', ', '.join(
                    '%s %s -> %s' % (k, b, a) for k, (b, a) in changed.items()))
    path = r.get('dest') or r.get('path') or r.get('name')
    if path:
        return '%s (%s)' % (path, r.get('state', 'would change'))
    return 'would change'


def _settings(text):
    """A config file's lines with comments and blank lines dropped."""
    return [l.strip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith(('#', ';', '//'))]


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = 'aggregate'
    CALLBACK_NAME = 'drift'
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        self.drift, self.failed = {}, {}

    def _record(self, result, bucket, text):
        task = result._task
        # In --check, a notified handler only echoes the task that drifted.
        if bucket is self.drift and isinstance(task, Handler) and context.CLIARGS.get('check'):
            return
        role = task._role.get_name() if task._role else 'site'
        item = result._result.get('_ansible_item_label') or result._result.get('item')
        name = task.get_name().split(' : ', 1)[-1]
        if item is not None:
            name += ' [%s]' % (item if isinstance(item, str) else item.get('dest', item))
        bucket.setdefault(result._host.get_name(), []).append((role, name, text))

    def v2_runner_on_ok(self, result):
        if result._result.get('changed') and not result._result.get('results'):
            self._record(result, self.drift, _detail(result))

    def v2_runner_item_on_ok(self, result):
        if result._result.get('changed'):
            self._record(result, self.drift, _detail(result))

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if not ignore_errors:
            self._record(result, self.failed, str(result._result.get('msg', ''))[:300])

    def v2_runner_on_unreachable(self, result):
        self._record(result, self.failed, 'unreachable: ' + str(result._result.get('msg', ''))[:300])

    def v2_playbook_on_stats(self, stats):
        hosts = sorted(set(stats.processed) - {'localhost'})
        clean = [h for h in hosts if h not in self.drift and h not in self.failed]
        when = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        if context.CLIARGS.get('check'):
            head = ['# Node drift report', '',
                    'From `ansible-playbook site.yml --check --diff`, %s.' % when,
                    'Each line is a setting where the host differs from the inventory (`ansible/`).']
        else:
            head = ['# Node apply report', '',
                    'From `./apply.sh` (`site.yml -e apply=true`), %s.' % when,
                    'Each line is a change made, or a report-only task that still differs.']
        column = 'Drifted' if context.CLIARGS.get('check') else 'Changed'
        out = head + ['', '| Node | %s | Failed |' % column, '|---|---|---|']
        for h in hosts:
            out.append('| %s | %d | %d |' % (h, len(self.drift.get(h, [])), len(self.failed.get(h, []))))
        out.append('')
        if clean:
            out += ['Clean: ' + ', '.join(clean), '']
        for h in hosts:
            rows = self.failed.get(h, []) + self.drift.get(h, [])
            if not rows:
                continue
            out += ['## ' + h, '']
            for role, name, text in self.failed.get(h, []):
                out.append('- **FAILED** `%s`: %s: %s' % (role, name, text.replace('\n', ' ')))
            for role, name, text in self.drift.get(h, []):
                out.append('- `%s`: %s: %s' % (role, name, text.replace('\n', ' ')))
            out.append('')
        path = os.environ.get('DRIFT_REPORT', 'drift-report.md')
        with open(path, 'w') as f:
            f.write('\n'.join(out))
        self._display.display('drift report: %s (%d of %d nodes drifted)'
                              % (path, len(set(self.drift) | set(self.failed)), len(hosts)))
