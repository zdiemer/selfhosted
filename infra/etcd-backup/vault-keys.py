#!/usr/bin/env python3
"""Keep the etcd restore keys in 1Password (#356).

A snapshot of this cluster restores only with the server token and
/var/lib/rancher/k3s/server/cred/encryption-config.json (secrets encryption is
on). Those live in the 1Password document NAME in the homelab vault, never on
the NAS next to the snapshots: a copy of the snapshots alone exposes no Secret.

  vault-keys.py check    every server agrees, and the vault copy matches (exit 1 if not)
  vault-keys.py backup   store or update the vault copy, then read it back

Values are never printed: only sha256 prefixes. Needs `onnode` and, for the
vault, an op session (eval "$(~/Code/selfhosted/scripts/op-session.sh ensure)").
"""
import hashlib
import json
import subprocess
import sys

NAME = 'infra-etcd-restore-keys'
VAULT = 'homelab'
SERVERS = ['zachd-ubuntu', 'zachd-ubuntu-3', 'zachd-ubuntu-5']
FILES = {
    'token': '/var/lib/rancher/k3s/server/token',
    'encryption-config.json': '/var/lib/rancher/k3s/server/cred/encryption-config.json',
}
READ = f'''
import json
print(json.dumps({{k: open(p).read() for k, p in {FILES!r}.items()}}))
'''


def short(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def live(server):
    out = subprocess.run(['onnode', server, '-f', '-', '--', 'python3', '-'], input=READ,
                         capture_output=True, text=True, timeout=300, check=False)
    if out.returncode:
        raise SystemExit(f'{server}: could not read the restore keys (onnode exit {out.returncode})')
    return json.loads(out.stdout.strip().splitlines()[-1])


def vault():
    out = subprocess.run(['op', 'document', 'get', NAME, '--vault', VAULT], capture_output=True, text=True, check=False)
    if out.returncode:
        if 'isn\'t an item' in out.stderr or 'not found' in out.stderr.lower():
            return None
        raise SystemExit(f'cannot read {NAME} from 1Password: {out.stderr.strip()[:200]}')
    return json.loads(out.stdout)


def agreed():
    keys = {s: live(s) for s in SERVERS}
    for s, k in keys.items():
        print(f'  {s}: ' + ', '.join(f'{f} {short(v)}' for f, v in sorted(k.items())))
    first = keys[SERVERS[0]]
    if any(k != first for k in keys.values()):
        raise SystemExit('FAIL: the servers disagree; fix that before trusting any copy')
    return first


def main(argv):
    if len(argv) != 2 or argv[1] not in ('check', 'backup'):
        raise SystemExit(__doc__)
    keys = agreed()
    saved = vault()
    if argv[1] == 'check':
        if saved is None:
            raise SystemExit(f'FAIL: no {NAME} in the {VAULT} vault; run backup')
        if saved != keys:
            raise SystemExit(f'FAIL: {NAME} does not match the servers; run backup')
        print(f'ok: {NAME} matches all {len(SERVERS)} servers')
        return
    body = json.dumps(keys, indent=1).encode()
    if saved == keys:
        print(f'unchanged: {NAME} already matches')
        return
    verb = ['edit', NAME] if saved is not None else ['create', '-', '--title', NAME]
    if saved is not None:
        verb += ['-']
    subprocess.run(['op', 'document', *verb, '--file-name', 'etcd-restore-keys.json', '--vault', VAULT],
                   input=body, check=True, stdout=subprocess.DEVNULL)
    if vault() != keys:
        raise SystemExit(f'FAIL: {NAME} did not read back identical')
    print(f'{"updated" if saved is not None else "created"}: {NAME}, read back identical')


if __name__ == '__main__':
    main(sys.argv)
