#!/usr/bin/env python3
"""Keep exactly one open GitHub issue per drift check: open, update, close.

A scheduled check pipes its findings in and says whether it is clean:

    some-check | scripts/drift-issue.py --key provider-iac --title "Provider IaC drift" --label area:providers
    scripts/drift-issue.py --key provider-iac --clean

Dirty with no open issue: opens one, labelled `drift`. Dirty with one open:
rewrites its body, and comments only when the findings differ from what the
body already said, so a standing drift does not notify every day. Clean:
closes the open issue with a comment, and otherwise does nothing, so clean
runs stay quiet. The issue is found by a hidden `drift-key` marker, not its
title. zdiemer/selfhosted is public: the caller must pass addresses and
statuses only, never values.
"""
import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys

LABEL = 'drift'


def gh(*args, input=None):
    return subprocess.run(['gh', *args], input=input, text=True, capture_output=True, check=True).stdout


def marker(key, digest):
    return f'<!-- drift-key: {key} findings: {digest} -->'


def find_open(key, repo):
    issues = json.loads(gh('issue', 'list', '--repo', repo, '--state', 'open', '--label', LABEL,
                           '--limit', '100', '--json', 'number,body'))
    pattern = re.compile(r'<!-- drift-key: ' + re.escape(key) + r' findings: ([0-9a-f]+) -->')
    for issue in issues:
        found = pattern.search(issue['body'] or '')
        if found:
            return issue['number'], found.group(1)
    return None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--key', required=True, help='stable name of the check')
    parser.add_argument('--title', help='title for a new issue')
    parser.add_argument('--label', action='append', default=[], help='extra label for a new issue')
    parser.add_argument('--clean', action='store_true', help='the check found nothing')
    parser.add_argument('--repo', default='zdiemer/selfhosted')
    args = parser.parse_args()
    if not re.fullmatch('[a-z0-9-]+', args.key):
        raise ValueError('--key must be lowercase letters, digits and dashes')
    now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    number, previous = find_open(args.key, args.repo)
    if args.clean:
        if number:
            gh('issue', 'close', str(number), '--repo', args.repo, '--comment', f'Clean at {now}. Closing.')
            print(f'closed #{number}')
        return 0
    findings = sys.stdin.read().strip()
    if not findings:
        raise ValueError('Dirty run with no findings on stdin')
    digest = hashlib.sha256(findings.encode()).hexdigest()[:16]
    body = f'{marker(args.key, digest)}\n{findings}\n\nLast checked {now}.\n'
    if number is None:
        if not args.title:
            raise ValueError('--title is needed to open an issue')
        subprocess.run(['gh', 'label', 'create', LABEL, '--repo', args.repo, '--color', 'd4c5f9',
                        '--description', 'Opened and closed by a scheduled drift check'],
                       capture_output=True, text=True)  # already exists: fine
        labels = ','.join([LABEL, *args.label])
        url = gh('issue', 'create', '--repo', args.repo, '--title', args.title, '--label', labels,
                 '--body-file', '-', input=body).strip()
        print('opened ' + url)
        return 0
    gh('issue', 'edit', str(number), '--repo', args.repo, '--body-file', '-', input=body)
    if digest != previous:
        gh('issue', 'comment', str(number), '--repo', args.repo, '--body-file', '-',
           input=f'Findings changed at {now}:\n\n{findings}\n')
        print(f'updated #{number} (findings changed)')
    else:
        print(f'updated #{number} (unchanged)')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, subprocess.CalledProcessError) as error:
        print('drift-issue: ' + (str(error) if isinstance(error, ValueError) else 'gh failed'), file=sys.stderr)
        sys.exit(1)
