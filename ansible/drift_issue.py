"""Publish a drift report (check.sh's DRIFT_REPORT) as one GitHub issue (#398).

    python3 drift_issue.py REPORT [--repo owner/name] [--dry-run]

One open issue labelled `node-drift` carries the current report:
  - drift or failures, no open issue   -> open one
  - drift or failures, issue open      -> rewrite its body; comment only when
                                          the set of drift lines changed, so a
                                          steady state notifies nobody
  - fleet clean, issue open            -> comment and close it
  - fleet clean, no issue              -> nothing

The repository is public. Every line is passed through redact() first, and the
script refuses to post anything that still looks like a credential.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys

LABEL = 'node-drift'
TITLE = 'Node drift: hosts differ from the Ansible inventory'
SIGNATURE = re.compile(r'<!-- drift-signature: ([0-9a-f]{16}) -->')
MAX_BODY = 60000

# key = value / key: value, for keys that name a credential.
SECRET_ASSIGN = re.compile(
    r'(?i)\b([\w.-]*(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|auth)[\w.-]*)'
    r'(\s*[=:]\s*)("[^"]*"|\'[^\']*\'|[^\s`;,]+)')
# Shapes that must never reach the issue, whatever key they sit under.
NEVER = [
    re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'),
    re.compile(r'\bK10[0-9a-f]{40,}::'),          # k3s join token
    re.compile(r'\bgh[pousr]_[A-Za-z0-9]{30,}'),  # GitHub token
    re.compile(r'\bops_[A-Za-z0-9]{20,}'),        # 1Password service account
    re.compile(r'\btskey-[A-Za-z0-9-]{20,}'),     # Tailscale key
]


def redact(line):
    return SECRET_ASSIGN.sub(lambda m: m.group(1) + m.group(2) + '«redacted»', line)


def parse(report):
    """(table rows, {node: [lines]}, clean nodes) from a drift-report.md."""
    rows, sections, clean, node = [], {}, [], None
    for line in report.splitlines():
        m = re.match(r'\| (\S+) \| (\d+) \| (\d+) \|$', line)
        if m:
            rows.append((m.group(1), int(m.group(2)), int(m.group(3))))
        elif line.startswith('Clean: '):
            clean = [n.strip() for n in line[len('Clean: '):].split(',') if n.strip()]
        elif line.startswith('## '):
            node = line[3:].strip()
            sections[node] = []
        elif node and line.startswith('- '):
            sections[node].append(redact(line))
    return rows, sections, clean


def signature(sections):
    flat = sorted('%s %s' % (n, l) for n, ls in sections.items() for l in ls)
    return hashlib.sha256('\n'.join(flat).encode()).hexdigest()[:16]


def body(report_head, rows, sections, clean, sig):
    out = [report_head, '', '| Node | Drifted | Failed |', '|---|---|---|']
    out += ['| %s | %d | %d |' % r for r in rows if r[1] or r[2]]
    out.append('')
    if clean:
        out += ['Clean: ' + ', '.join(clean), '']
    for node, lines in sections.items():
        out += ['## ' + node, ''] + lines + ['']
    out += ['---',
            'Rewritten daily by `scripts/systemd/selfhosted-node-drift.timer` on zachd-ubuntu '
            '(`ansible/drift-issue.sh`). It comments only when the drift changes, and closes '
            'itself once every node is clean.',
            '',
            'To clear a line: `ansible/apply.sh <node>` brings the host to the inventory, or '
            'record a deliberate per-node exception in `ansible/inventory/host_vars/`.',
            '',
            '<!-- drift-signature: %s -->' % sig]
    text = '\n'.join(out)
    if len(text) > MAX_BODY:
        text = text[:MAX_BODY - 200] + '\n\n(truncated: run `ansible/check.sh` for the full report)\n\n' \
            + '<!-- drift-signature: %s -->' % sig
    return text


def gh(args, dry_run, input_text=None, read=False):
    if dry_run and not read:
        print('DRY-RUN gh ' + ' '.join(args) + ('' if input_text is None else ' <<body (%d chars)' % len(input_text)))
        return ''
    return subprocess.run(['gh'] + args, input=input_text, text=True, check=True,
                          capture_output=True).stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('report')
    ap.add_argument('--repo', default='zdiemer/selfhosted')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    report = open(a.report).read()
    rows, sections, clean = parse(report)
    if not rows:
        sys.exit('drift_issue: %s has no node table; not touching the issue' % a.report)
    head = next((l for l in report.splitlines() if l.startswith('From `')), '')
    head = '# Node drift report\n\n' + head + '\nEach line is a setting where the host differs from the inventory (`ansible/`).'
    sig = signature(sections)
    text = body(head, rows, sections, clean, sig)
    for pattern in NEVER:
        if pattern.search(text):
            sys.exit('drift_issue: the report matches %r, which looks like a credential. '
                     'Not posting it; fix the task that printed it.' % pattern.pattern)

    drifted = [r for r in rows if r[1] or r[2]]
    issues = json.loads(gh(['issue', 'list', '-R', a.repo, '--state', 'open', '--label', LABEL,
                            '--json', 'number,body', '--limit', '5'], a.dry_run, read=True) or '[]')
    issue = issues[0] if issues else None

    if not drifted:
        if issue:
            gh(['issue', 'comment', str(issue['number']), '-R', a.repo, '--body',
                'Every node is clean (%d nodes). Closing.' % len(rows)], a.dry_run)
            gh(['issue', 'close', str(issue['number']), '-R', a.repo], a.dry_run)
            print('drift_issue: fleet clean; closed #%d' % issue['number'])
        else:
            print('drift_issue: fleet clean; no open issue')
        return

    summary = ', '.join('%s %d%s' % (n, d, (' (%d failed)' % f) if f else '') for n, d, f in drifted)
    if not issue:
        existing = gh(['label', 'list', '-R', a.repo, '--search', LABEL, '--json', 'name'], a.dry_run, read=True)
        if LABEL not in [l['name'] for l in json.loads(existing or '[]')]:
            gh(['label', 'create', LABEL, '-R', a.repo, '--color', 'c5def5',
                '--description', 'Scheduled Ansible drift report (ansible/drift-issue.sh)'], a.dry_run)
        url = gh(['issue', 'create', '-R', a.repo, '--title', TITLE, '--label', LABEL,
                  '--label', 'area:cluster', '--body-file', '-'], a.dry_run, input_text=text)
        print('drift_issue: opened %s (%s)' % (url.strip() or 'an issue', summary))
        return

    n = str(issue['number'])
    old = SIGNATURE.search(issue.get('body') or '')
    gh(['issue', 'edit', n, '-R', a.repo, '--body-file', '-'], a.dry_run, input_text=text)
    if old and old.group(1) == sig:
        print('drift_issue: #%s unchanged (%s)' % (n, summary))
        return
    old_lines = {l for l in (issue.get('body') or '').splitlines() if l.startswith('- ')}
    new_lines = {l for ls in sections.values() for l in ls}
    added, gone = sorted(new_lines - old_lines), sorted(old_lines - new_lines)
    note = ['Drift changed: now %s.' % summary, '']
    if added:
        note += ['New:', ''] + added[:20] + (['- (+%d more)' % (len(added) - 20)] if len(added) > 20 else []) + ['']
    if gone:
        note += ['Resolved:', ''] + gone[:20] + (['- (+%d more)' % (len(gone) - 20)] if len(gone) > 20 else [])
    gh(['issue', 'comment', n, '-R', a.repo, '--body-file', '-'], a.dry_run, input_text='\n'.join(note))
    print('drift_issue: #%s updated, drift changed (%s)' % (n, summary))


if __name__ == '__main__':
    main()
