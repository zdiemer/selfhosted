#!/usr/bin/env python3
"""Restore the encrypted OpenTofu state from a backup-claude snapshot and prove it decrypts.

Never restores over the live state and never plans or applies. A short-lived
pod in the claude namespace (deny-all NetworkPolicy, read-only repository,
no service-account token) restores only the four `terraform.tfstate` files
into an emptyDir; they are copied, still encrypted, into a new private
scratch directory and decrypted there with the vault key through `tofu state
pull`, whose output goes straight into a parser that keeps only the serial,
lineage and resource count. Prints one line per stack and exits non-zero if
any stack fails to decrypt or does not share the live state's lineage.

    python3 infra/provider-iac/restore-check.py                 # print manifests
    python3 infra/provider-iac/restore-check.py --apply          # latest snapshot
    python3 infra/provider-iac/restore-check.py --apply --snapshot FULL_ID
"""
import argparse
import datetime
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
STACKS = ['cloudflare', 'cloudflare-rules', 'tailscale', 'digitalocean']
LIVE = Path.home() / '.local/state/selfhosted-provider-iac'
# The K8up backup mounts the home PVC here, so this is the state's path in a snapshot.
SNAPSHOT_HOME = '/data/claude-workspace-home'
SNAPSHOT_STATE = SNAPSHOT_HOME + '/.local/state/selfhosted-provider-iac'
NAMESPACE = 'claude'
KEY_REF = 'op://homelab/provider-iac-state/passphrase'

spec = importlib.util.spec_from_file_location('provider_iac_run', ROOT / 'run.py')
run_py = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_py)


def manifests(name, snapshot):
    labels = {'recovery-drill': name}
    meta = {'name': name, 'namespace': NAMESPACE, 'labels': labels}
    security = {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                'capabilities': {'drop': ['ALL']}, 'seccompProfile': {'type': 'RuntimeDefault'}}
    includes = ' '.join(f'--include {SNAPSHOT_STATE}/{stack}/terraform.tfstate' for stack in STACKS)
    pod = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': meta, 'spec': {
        'automountServiceAccountToken': False, 'restartPolicy': 'Never',
        'activeDeadlineSeconds': 1800,
        'initContainers': [{
            'name': 'restore', 'image': 'restic/restic:0.19.1',
            'command': ['sh', '-ec', f'restic --no-lock --no-cache restore {snapshot} --target /work {includes}; '
                                     'chown -R 1000:1000 /work; chmod -R go= /work'],
            'env': [{'name': 'RESTIC_REPOSITORY', 'value': '/repo'},
                    {'name': 'RESTIC_PASSWORD_FILE', 'value': '/credentials/password'},
                    {'name': 'GOMEMLIMIT', 'value': '512MiB'}],
            'securityContext': {**security, 'runAsUser': 0,
                                'capabilities': {'drop': ['ALL'], 'add': ['CHOWN', 'FOWNER', 'DAC_OVERRIDE']}},
            'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': '1', 'memory': '2Gi'}},
            'volumeMounts': [{'name': 'work', 'mountPath': '/work'},
                             {'name': 'repo', 'mountPath': '/repo', 'readOnly': True},
                             {'name': 'password', 'mountPath': '/credentials', 'readOnly': True},
                             {'name': 'tmp', 'mountPath': '/tmp'}],
        }],
        # Holds the restored files, still encrypted, until they are copied out.
        'containers': [{
            'name': 'hold', 'image': 'restic/restic:0.19.1', 'command': ['sleep', '1500'],
            'securityContext': {**security, 'runAsUser': 1000, 'runAsGroup': 1000, 'runAsNonRoot': True},
            'resources': {'requests': {'cpu': '10m', 'memory': '16Mi'}, 'limits': {'memory': '64Mi'}},
            'volumeMounts': [{'name': 'work', 'mountPath': '/work', 'readOnly': True}],
        }],
        'volumes': [{'name': 'work', 'emptyDir': {'sizeLimit': '64Mi'}},
                    {'name': 'repo', 'persistentVolumeClaim': {'claimName': 'k8up-restic-repo', 'readOnly': True}},
                    {'name': 'password', 'secret': {'secretName': 'k8up-restic-password', 'defaultMode': 0o400}},
                    {'name': 'tmp', 'emptyDir': {}}],
    }}
    policy = {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': meta,
              'spec': {'podSelector': {'matchLabels': labels}, 'policyTypes': ['Ingress', 'Egress'],
                       'ingress': [], 'egress': []}}
    return [policy, pod]


def kubectl(*args, **kwargs):
    return subprocess.run(['kubectl', '-n', NAMESPACE, *args], check=True, **kwargs)


def latest_snapshot():
    """Newest K8up snapshot of the workspace home, as a full ID."""
    items = json.loads(kubectl('get', 'snapshots', '-o', 'json', capture_output=True, text=True).stdout)['items']
    home = [s['spec'] for s in items if SNAPSHOT_HOME in (s['spec'].get('paths') or [])]
    if not home:
        raise ValueError('No backup-claude snapshot of the workspace home')
    return max(home, key=lambda s: s['date'])['id']


def state_summary(state_file, workdir, stack, passphrase):
    """Decrypt one state file with tofu; return (serial, lineage, resource instances). Nothing else leaves tofu."""
    config = workdir / 'config' / stack
    shutil.copytree(ROOT / stack, config, ignore=shutil.ignore_patterns('*.local', '.terraform'))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('TF_LOG', 'TF_CLI_ARGS')) and k not in ['TF_WORKSPACE', 'TF_ENCRYPTION']}
    env.update(TF_IN_AUTOMATION='1', TF_DATA_DIR=str(workdir / 'data' / stack),
               TF_ENCRYPTION=run_py.encryption(passphrase))

    def tofu(*arguments):
        return subprocess.run(['tofu', '-chdir=' + str(config), *arguments], env=env,
                              capture_output=True, text=True)
    # The live plugin directory is only read: providers are not downloaded again.
    init = tofu('init', '-input=false', '-lockfile=readonly', '-backend-config=path=' + str(state_file),
                '-plugin-dir=' + str(LIVE / stack / 'plugins' / 'providers'))
    # The local backend reads the state during init, so a wrong key fails here.
    if init.returncode and 'decryption failed' in init.stderr:
        raise ValueError(f'{stack}: state did not decrypt')
    if init.returncode:
        raise ValueError(f'{stack}: tofu init failed')
    pulled = tofu('state', 'pull')
    if pulled.returncode or not pulled.stdout.strip():
        raise ValueError(f'{stack}: state did not decrypt')
    state = json.loads(pulled.stdout)
    del pulled
    return state['serial'], state['lineage'], sum(len(r.get('instances', [])) for r in state.get('resources', []))


def encrypted_header(state_file):
    """The plaintext envelope of an encrypted state: serial and lineage only."""
    envelope = json.loads(state_file.read_text())
    if 'encrypted_data' not in envelope or 'resources' in envelope:
        raise ValueError(f'{state_file} is not an encrypted state file')
    return envelope['serial'], envelope['lineage']


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--snapshot', help='full snapshot ID (default: the newest backup-claude snapshot)')
    parser.add_argument('--name', default='iac-state-restore-' + datetime.date.today().strftime('%Y%m%d'))
    parser.add_argument('--apply', action='store_true', help='create the pod and run the check')
    parser.add_argument('--keep', action='store_true', help='keep the scratch copy and the pod afterwards')
    args = parser.parse_args()
    if not re.fullmatch('iac-state-restore-[a-z0-9-]{1,30}', args.name):
        raise ValueError('Name must start iac-state-restore- and be DNS safe')
    snapshot = args.snapshot or latest_snapshot()
    if not re.fullmatch('[a-f0-9]{64}', snapshot):
        raise ValueError('Use a full snapshot ID')
    rendered = manifests(args.name, snapshot)
    if not args.apply:
        print(json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': rendered}, indent=2))
        return 0

    os.umask(0o077)
    scratch = Path(os.environ.get('WORKSPACE_SCRATCH', tempfile.gettempdir()))
    workdir = Path(tempfile.mkdtemp(prefix=args.name + '-', dir=scratch))
    failed = False
    try:
        kubectl('create', '-f', '-', input=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': rendered}),
                text=True, stdout=subprocess.DEVNULL)
        kubectl('wait', 'pod/' + args.name, '--for=condition=Ready', '--timeout=600s', stdout=subprocess.DEVNULL)
        restored = workdir / 'restored'
        restored.mkdir()
        archive = kubectl('exec', args.name, '-c', 'hold', '--', 'tar', '-C', '/work' + SNAPSHOT_STATE, '-cf', '-', '.',
                          capture_output=True).stdout
        subprocess.run(['tar', '-C', str(restored), '-xf', '-', '--no-same-owner'], input=archive, check=True)
        live = workdir / 'live'
        for stack in STACKS:
            # A consistent copy of the live state: the wrapper holds this lock while it writes.
            (live / stack).mkdir(parents=True)
            with (LIVE / stack / 'runner.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.copy2(LIVE / stack / 'terraform.tfstate', live / stack / 'terraform.tfstate')
        passphrase = run_py.vault_read(KEY_REF)
        print(f'snapshot {snapshot[:8]} → {workdir}')
        for stack in STACKS:
            try:
                backup = restored / stack / 'terraform.tfstate'
                if not backup.is_file():
                    raise ValueError(f'{stack}: not in the snapshot')
                header = encrypted_header(backup)
                serial, lineage, count = state_summary(backup, workdir / 'backup', stack, passphrase)
                if (serial, lineage) != header:
                    raise ValueError(f'{stack}: decrypted serial/lineage differ from the envelope')
                live_serial, live_lineage, live_count = state_summary(
                    live / stack / 'terraform.tfstate', workdir / 'live-check', stack, passphrase)
                if lineage != live_lineage:
                    raise ValueError(f'{stack}: lineage {lineage} is not the live {live_lineage}')
                behind = '' if serial == live_serial else f' (live is serial {live_serial}: changed after the snapshot)'
                print(f'  {stack}: decrypted, serial {serial}, lineage matches, {count} resource instances '
                      f'(live {live_count}){behind}')
            except ValueError as error:
                failed = True
                print(f'  FAIL {error}')
        # The wrong key must be refused, or the file was never encrypted.
        try:
            state_summary(restored / STACKS[0] / 'terraform.tfstate', workdir / 'wrong-key', STACKS[0], 'x' * 48)
            failed = True
            print('  FAIL a wrong key decrypted the state')
        except ValueError as error:
            if 'did not decrypt' not in str(error):
                raise
            print('  wrong key refused')
    finally:
        if not args.keep:
            kubectl('delete', 'pod,networkpolicy', args.name, '--ignore-not-found', '--wait=true',
                    stdout=subprocess.DEVNULL)
            shutil.rmtree(workdir, ignore_errors=True)
    return 1 if failed else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print('restore-check: ' + (str(error) if isinstance(error, ValueError) else type(error).__name__), file=sys.stderr)
        sys.exit(1)
