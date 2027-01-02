#!/usr/bin/env python3
"""The cluster's namespaces, declared in policy.json (#571).

    namespace.py ensure NAME   create a declared namespace with its labels; no-op if it exists
    namespace.py check         every live namespace is declared and carries its labels

Every upgrade.sh calls `ensure` instead of `kubectl create namespace` or helm's
--create-namespace. Both of those made a namespace with no pod-security
labels, which the API server treats as privileged until apply.py ran. `ensure`
creates it already labelled, so no pod can be admitted before the labels
exist. It doesn't relabel an existing namespace: a change of level goes
through apply.py, which dry-runs every workload against the new level first.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from apply import labels  # noqa: E402


def load():
    return json.loads((ROOT / 'policy.json').read_text())


def transient(name, policy):
    return any(name == t or (t.endswith('-') and name.startswith(t)) for t in policy['transient'])


def kubectl(*args, body=None):
    return subprocess.run(['kubectl', *args], input=json.dumps(body) if body is not None else None,
                          text=True, capture_output=True)


def ensure(name, policy):
    if name in policy['created_elsewhere']:
        sys.exit(f'namespace.py: {name} is created by {policy["created_elsewhere"][name]}, not by ensure')
    if name not in policy['namespaces'] and not transient(name, policy):
        sys.exit(f'namespace.py: {name} is not declared. Add it to "namespaces" in '
                 f'{ROOT / "policy.json"} (and "restricted" or "exceptions" if it is not baseline).')
    want = labels(name, policy)
    got = kubectl('get', 'namespace', name, '-o', 'json')
    if got.returncode == 0:
        have = json.loads(got.stdout)['metadata'].get('labels', {})
        wrong = {k: v for k, v in want.items() if have.get(k) != v}
        if wrong:
            print(f'namespace.py: {name} exists but its labels differ from policy.json '
                  f'({", ".join(sorted(wrong))}); run infra/pod-security/apply.py', file=sys.stderr)
        return
    if 'NotFound' not in got.stderr:
        sys.exit(f'namespace.py: reading namespace {name}: {got.stderr.strip()}')
    made = kubectl('create', '-f', '-', body={
        'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': name, 'labels': want}})
    if made.returncode and 'AlreadyExists' not in made.stderr:
        sys.exit(f'namespace.py: creating {name}: {made.stderr.strip()}')
    print(f'namespace/{name} created ({want["pod-security.kubernetes.io/enforce"]})')


def drift(live, policy):
    """Problems with the live namespaces, given {name: labels}."""
    declared = set(policy['namespaces']) | set(policy['created_elsewhere'])
    problems = []
    for name, have in sorted(live.items()):
        if transient(name, policy):
            continue
        if name not in declared:
            problems.append(f'{name}: not declared in policy.json')
            continue
        wrong = sorted(k for k, v in labels(name, policy).items() if have.get(k) != v)
        if wrong:
            problems.append(f'{name}: labels differ from policy.json: {", ".join(wrong)}')
    absent = sorted(declared - set(live))
    return problems, absent


def check(policy):
    got = kubectl('get', 'namespaces', '-o', 'json')
    if got.returncode:
        sys.exit(got.stderr.strip())
    live = {n['metadata']['name']: n['metadata'].get('labels', {})
            for n in json.loads(got.stdout)['items'] if not n['metadata'].get('deletionTimestamp')}
    problems, absent = drift(live, policy)
    for name in absent:
        print(f'{name}: declared, not created yet (its upgrade.sh creates it)')
    for line in problems:
        print(line)
    print(f'{len(live)} namespaces, {len(problems)} problems')
    return 1 if problems else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('ensure').add_argument('name')
    sub.add_parser('check')
    args = parser.parse_args()
    policy = load()
    if args.command == 'ensure':
        ensure(args.name, policy)
        return 0
    return check(policy)


if __name__ == '__main__':
    sys.exit(main())
