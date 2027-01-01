#!/usr/bin/env python3
"""Re-plan every adopted provider stack and report drift. Never applies.

Runs `run.py <stack> drift` for each stack: a `tofu plan` with no saved plan
file, so nothing it produces can be applied. A non-empty plan, or a stack that
cannot plan (an expired token, a 1Password failure), is a finding. With
--report, findings open or update one `drift` issue through
scripts/drift-issue.py, and a fully clean run closes it. Only resource
addresses, actions and error summaries are reported, never values.

Refresh-only drift (the provider's computed fields moving while the plan stays
empty) is printed but is not a finding: nothing would change on apply.

It also compares the tunnel's hostnames (cloudflare-tunnel/production.json)
with the hosts the cluster's Ingresses claim. A host on only one side returns a
404, which the tunnel's own health never shows.

    python3 infra/provider-iac/drift.py            # print, exit 2 on findings
    python3 infra/provider-iac/drift.py --report   # what the schedule runs
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
STACKS = ['cloudflare', 'cloudflare-rules', 'cloudflare-tunnel', 'tailscale', 'digitalocean']
KEY = 'provider-iac'
TITLE = 'Provider IaC drift: a stack no longer plans to no changes'


def ensure_session():
    """Sign in to 1Password the way provider.sh does. Returns an error or None."""
    result = subprocess.run([str(REPO / 'scripts' / 'op-session.sh'), 'ensure'], capture_output=True, text=True)
    if result.returncode:
        return '1Password: op-session.sh ensure failed'
    line = result.stdout.strip()
    if line.startswith('export ') and '=' in line:
        name, value = line[len('export '):].split('=', 1)
        os.environ[name.strip()] = value.strip().strip('"\'')
    return None


def vars_file(stack, scratch):
    if stack == 'tailscale':
        path = scratch / 'tailscale.json'
        path.write_text(json.dumps({'policy_path': str(ROOT / 'tailscale' / 'policy.hujson')}))
        return path
    return ROOT / stack / 'production.json'


def plan(stack, scratch):
    result = subprocess.run([sys.executable, str(ROOT / 'run.py'), stack, 'drift',
                             '--vars', str(vars_file(stack, scratch))], capture_output=True, text=True)
    lines = [line for line in result.stdout.splitlines() if line.startswith('{')]
    if lines:
        try:
            return json.loads(lines[-1])
        except ValueError:
            pass
    reason = [line for line in result.stderr.splitlines() if line.startswith('provider-iac:')]
    reason = reason[-1][len('provider-iac: '):] if reason else f'run.py exited {result.returncode}'
    # Another run holds this stack's lock: not drift, try again next time.
    status = 'busy' if 'BlockingIOError' in reason else 'error'
    return {'stack': stack, 'status': status, 'changes': [], 'drift': [], 'errors': [reason]}


HOSTS = 'cloudflare-tunnel hosts'


def ingress_hosts():
    """Every host an Ingress claims outside the tailnet-only DuckDNS names."""
    result = subprocess.run(['kubectl', 'get', 'ingress', '-A', '-o', 'json'], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('kubectl get ingress failed')
    return {rule['host'] for item in json.loads(result.stdout)['items']
            for rule in item['spec'].get('rules', [])
            if rule.get('host') and not rule['host'].endswith('.duckdns.org')}


def tunnel_hosts(inputs, ingress):
    """The tunnel's list against the cluster's. Either side alone is a silent 404."""
    tunnel = {h['hostname'] for h in inputs['hosts']}
    elsewhere = set(inputs.get('served_elsewhere', []))
    changes = [{'address': h, 'action': 'has an Ingress but no tunnel rule (404 at the edge)'}
               for h in sorted(ingress - tunnel - elsewhere)]
    changes += [{'address': h, 'action': 'is on the tunnel but no Ingress serves it (Traefik 404)'}
                for h in sorted(tunnel - ingress)]
    changes += [{'address': h, 'action': 'is in served_elsewhere and on the tunnel'}
                for h in sorted(tunnel & elsewhere)]
    return changes


def hosts_report():
    report = {'stack': HOSTS, 'status': 'clean', 'changes': [], 'drift': [], 'errors': []}
    try:
        inputs = json.loads((ROOT / 'cloudflare-tunnel' / 'production.json').read_text())
        report['changes'] = tunnel_hosts(inputs, ingress_hosts())
    except (ValueError, OSError, KeyError) as error:
        report.update(status='error', errors=[str(error) if isinstance(error, ValueError) else type(error).__name__])
        return report
    if report['changes']:
        report['status'] = 'changes'
    return report


def findings_markdown(reports):
    lines = ['A scheduled `infra/provider-iac/drift.py` run found stacks that no longer plan to no changes. '
             'Someone changed the provider outside OpenTofu, or the stack cannot plan. '
             'The next apply would revert an out-of-band change, so decide which side is right: '
             'commit the change to the stack, or re-apply the stack through the wrapper.', '',
             '| Stack | Status | Detail |', '|---|---|---|']
    for report in reports:
        if report['status'] == 'changes':
            detail = '<br>'.join(f'`{c["address"]}` {c["action"]}' for c in report['changes'])
        elif report['status'] == 'error':
            detail = '<br>'.join(e.replace('|', '/') for e in report['errors'])
        else:
            detail = ''
        lines.append(f'| `{report["stack"]}` | {report["status"]} | {detail} |')
    lines += ['', 'Reproduce: `infra/provider-iac/provider.sh <stack> drift --vars <inputs>` '
              '(see `infra/provider-iac/README.md`, "Drift check").']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--report', action='store_true', help='open, update or close the drift issue')
    parser.add_argument('--stack', action='append', choices=STACKS, help='only these stacks (default: all)')
    args = parser.parse_args()
    stacks = args.stack or STACKS
    session_error = ensure_session()
    with tempfile.TemporaryDirectory(prefix='provider-drift-') as scratch:
        if session_error:
            reports = [{'stack': s, 'status': 'error', 'changes': [], 'drift': [], 'errors': [session_error]}
                       for s in stacks]
        else:
            reports = [plan(stack, Path(scratch)) for stack in stacks]
    if 'cloudflare-tunnel' in stacks:
        reports.append(hosts_report())
    for report in reports:
        extra = f', refresh-only drift on {len(report["drift"])}' if report['drift'] else ''
        print(f'{report["stack"]}: {report["status"]}{extra}')
        for error in report['errors']:
            print('  ' + error)
        for change in report['changes']:
            print(f'  {change["address"]} {change["action"]}')
    sys.stdout.flush()
    dirty = [r for r in reports if r['status'] in ['changes', 'error']]
    busy = any(r['status'] == 'busy' for r in reports)
    if args.report and args.stack is None:
        issue = [sys.executable, str(REPO / 'scripts' / 'drift-issue.py'), '--key', KEY]
        if dirty:
            subprocess.run([*issue, '--title', TITLE, '--label', 'area:providers'],
                           input=findings_markdown(reports), text=True, check=True)
        elif not busy:
            subprocess.run([*issue, '--clean'], check=True)
    return 2 if dirty else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, subprocess.CalledProcessError) as error:
        print('provider-drift: ' + type(error).__name__, file=sys.stderr)
        sys.exit(1)
