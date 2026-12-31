#!/usr/bin/env python3
"""Restore an off-node etcd snapshot into a throwaway k3s and check it (#356).

  restore-test.py [--node zachd-ubuntu] [--keep]

What it proves: a copy on the NAS, plus the restore keys from 1Password (not
the servers' own copies), make a working control plane whose Secrets decrypt
and match the live cluster.

How: a Job in the etcd-backup namespace (deny-all NetworkPolicy, so the
restored cluster can reach nothing and nothing can reach it):

  pick     python: newest scheduled snapshot for --node, checked against .sha256
  k3s      k3s server --cluster-reset --cluster-reset-restore-path, then a
           server-only k3s (no agent, nothing schedules) on loopback
  verify   python: reads every Secret through that API and compares each with
           the live cluster's at the same resourceVersion

The live side is summarised as sha256 per Secret into a temporary Secret with
the keys, and the Job prints counts only: pod logs are shipped to Grafana
Cloud, so no value or digest of one may reach them. Everything is deleted at
the end unless --keep.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import time

NS = 'etcd-backup'
NAME = 'etcd-restore-test'
KEYS_DOC = 'infra-etcd-restore-keys'

PICK = r'''
import hashlib, os, sys
from pathlib import Path
d = Path('/backup') / os.environ['NODE']
snaps = sorted((p for p in d.glob('etcd-snapshot-*') if not p.name.endswith('.sha256')),
               key=lambda p: p.stat().st_mtime, reverse=True)
if not snaps: sys.exit(f'no snapshots in {d}')
snap = snaps[0]
want = Path(f'{snap}.sha256').read_text().split()[0]
h = hashlib.sha256()
with open(snap, 'rb') as f:
    while b := f.read(1 << 20): h.update(b)
if h.hexdigest() != want: sys.exit(f'{snap.name}: sha256 mismatch')
Path('/work/snap').write_text(str(snap))
print(f'picked {snap.name} ({snap.stat().st_size >> 20} MiB), sha256 ok', flush=True)
'''

K3S = r'''
set -eu
mkdir -p /data/server/cred
cp /keys/encryption-config.json /data/server/cred/encryption-config.json
TOKEN="$(cat /keys/token)"
SNAP="$(cat /work/snap)"
COMMON="--data-dir /data --token $TOKEN --secrets-encryption --disable-agent
  --bind-address 127.0.0.1 --advertise-address 127.0.0.1 --node-ip 127.0.0.1
  --disable traefik,servicelb,metrics-server,local-storage,coredns
  --disable-cloud-controller --disable-helm-controller --disable-network-policy
  --etcd-disable-snapshots"
echo "restoring $(basename "$SNAP")"
# shellcheck disable=SC2086
k3s server $COMMON --cluster-reset --cluster-reset-restore-path "$SNAP" >/work/reset.log 2>&1 \
  || { tail -20 /work/reset.log; exit 1; }
echo "restore done; starting the restored server"
# shellcheck disable=SC2086
k3s server $COMMON >/work/server.log 2>&1 &
PID=$!
while [ ! -e /work/done ]; do
  kill -0 "$PID" 2>/dev/null || { echo "k3s exited"; tail -30 /work/server.log; exit 1; }
  sleep 2
done
kill "$PID"; wait "$PID" || true
RC="$(cat /work/done)"
# k3s's own messages (component names and errors, no data) to see why.
[ "$RC" = 0 ] || grep -iE 'level=(error|fatal)|E[0-9]{4} ' /work/server.log | tail -15
exit "$RC"
'''

VERIFY = r'''
import hashlib, json, ssl, sys, time, urllib.error, urllib.request
from pathlib import Path
tls = Path('/data/server/tls')
def done(code, msg):
    print(msg, flush=True); Path('/work/done').write_text(str(code)); sys.exit(code)
for _ in range(600):
    if (tls / 'client-admin.crt').exists() and (tls / 'server-ca.crt').exists():
        break
    if Path('/work/done').exists(): sys.exit(1)
    time.sleep(1)
def get(path):
    # Reload every call: --cluster-reset writes throwaway certs first, and the
    # restored server replaces them with the cluster's own CA from the snapshot.
    ctx = ssl.create_default_context(cafile=str(tls / 'server-ca.crt'))
    ctx.load_cert_chain(str(tls / 'client-admin.crt'), str(tls / 'client-admin.key'))
    with urllib.request.urlopen('https://127.0.0.1:6443' + path, context=ctx, timeout=30) as r:
        return r.read()
last = ''
for i in range(300):
    try:
        if get('/readyz') == b'ok': break
    except urllib.error.HTTPError as e:
        # The failing checks' names only (body lines like "[-]etcd failed").
        last = ' '.join(l for l in e.read().decode(errors='replace').splitlines() if l.startswith('[-]'))
    except Exception as e:
        last = type(e).__name__ + ': ' + str(e)[:120]
    time.sleep(2)
else:
    done(1, 'FAIL: restored apiserver never became ready; last: ' + last)
try:
    items = json.loads(get('/api/v1/secrets'))['items']
except Exception as e:
    done(1, f'FAIL: listing Secrets failed (encryption key wrong?): {type(e).__name__}')
want = json.loads(Path('/keys/expected.json').read_text())
same = diff = 0
for s in items:
    key = s['metadata']['namespace'] + '/' + s['metadata']['name']
    rv = s['metadata']['resourceVersion']
    dig = hashlib.sha256(json.dumps(s.get('data') or {}, sort_keys=True).encode()).hexdigest()
    if key in want and want[key][0] == rv:
        if want[key][1] == dig: same += 1
        else: diff += 1
ns = len(json.loads(get('/api/v1/namespaces'))['items'])
deploys = len(json.loads(get('/apis/apps/v1/deployments'))['items'])
msg = (f'restored: {ns} namespaces, {deploys} deployments, {len(items)} secrets decrypted; '
       f'{same} unchanged since the snapshot match the live cluster, {diff} differ')
if diff or same < 50:
    done(1, 'FAIL: ' + msg)
done(0, 'ok: ' + msg)
'''


def kubectl(*args, **kw):
    return subprocess.run(['kubectl', '-n', NS, *args], check=True, text=True, capture_output=True, **kw)


def k3s_image():
    v = json.loads(subprocess.check_output(['kubectl', 'version', '-o', 'json']))['serverVersion']['gitVersion']
    return 'rancher/k3s:' + v.replace('+', '-')


def expected():
    items = json.loads(subprocess.check_output(['kubectl', 'get', 'secrets', '-A', '-o', 'json']))['items']
    return {f"{s['metadata']['namespace']}/{s['metadata']['name']}": [
        s['metadata']['resourceVersion'],
        hashlib.sha256(json.dumps(s.get('data') or {}, sort_keys=True).encode()).hexdigest()]
        for s in items}


def job(node, image):
    common = {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}}
    mounts = [{'name': 'work', 'mountPath': '/work'}]
    return {
        'apiVersion': 'batch/v1', 'kind': 'Job',
        'metadata': {'name': NAME, 'labels': {'app.kubernetes.io/name': NAME}},
        'spec': {'backoffLimit': 0, 'activeDeadlineSeconds': 1500, 'template': {
            'metadata': {'labels': {'app.kubernetes.io/name': NAME}},
            'spec': {
                'restartPolicy': 'Never', 'automountServiceAccountToken': False,
                'securityContext': {'runAsUser': 0, 'seccompProfile': {'type': 'RuntimeDefault'}},
                # Keep the throwaway control plane off the servers and laptops.
                'affinity': {'nodeAffinity': {'requiredDuringSchedulingIgnoredDuringExecution': {
                    'nodeSelectorTerms': [{'matchExpressions': [
                        {'key': 'node-role.kubernetes.io/control-plane', 'operator': 'DoesNotExist'},
                        {'key': 'kubernetes.io/hostname', 'operator': 'NotIn',
                         'values': ['zachd-ubuntu-laptop', 'zachd-ubuntu-laptop-2', 'zachd-ubuntu-laptop-6']}]}]}}},
                'initContainers': [{
                    'name': 'pick', 'image': 'python:3.14.7-alpine', 'command': ['python3', '-c', PICK],
                    'env': [{'name': 'NODE', 'value': node}], 'securityContext': common,
                    'volumeMounts': mounts + [{'name': 'backup', 'mountPath': '/backup', 'readOnly': True}]}],
                'containers': [
                    {'name': 'k3s', 'image': image, 'command': ['/bin/sh', '-c', K3S],
                     'resources': {'requests': {'cpu': '500m', 'memory': '1Gi'}, 'limits': {'memory': '4Gi'}},
                     'volumeMounts': mounts + [
                         {'name': 'data', 'mountPath': '/data'},
                         {'name': 'backup', 'mountPath': '/backup', 'readOnly': True},
                         {'name': 'keys', 'mountPath': '/keys', 'readOnly': True}]},
                    {'name': 'verify', 'image': 'python:3.14.7-alpine', 'command': ['python3', '-c', VERIFY],
                     'securityContext': common,
                     'volumeMounts': mounts + [
                         {'name': 'data', 'mountPath': '/data', 'readOnly': True},
                         {'name': 'keys', 'mountPath': '/keys', 'readOnly': True}]}],
                'volumes': [
                    {'name': 'work', 'emptyDir': {}},
                    {'name': 'data', 'emptyDir': {'sizeLimit': '8Gi'}},
                    {'name': 'backup', 'persistentVolumeClaim': {'claimName': 'etcd-snapshots', 'readOnly': True}},
                    {'name': 'keys', 'secret': {'secretName': NAME, 'defaultMode': 0o400}}]}}}}


def cleanup():
    subprocess.run(['kubectl', '-n', NS, 'delete', 'job', NAME, '--ignore-not-found', '--wait=true'],
                   capture_output=True, check=False)
    subprocess.run(['kubectl', '-n', NS, 'delete', 'secret', NAME, '--ignore-not-found'], capture_output=True, check=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--node', default='zachd-ubuntu')
    ap.add_argument('--keep', action='store_true', help='leave the Job and Secret for debugging')
    args = ap.parse_args()
    got = subprocess.run(['op', 'document', 'get', KEYS_DOC, '--vault', 'homelab'], capture_output=True, text=True, check=False)
    if got.returncode:
        sys.exit(f'cannot read {KEYS_DOC} from 1Password (signed in?)')
    keys = json.loads(got.stdout)
    cleanup()
    secret = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': NAME}, 'type': 'Opaque',
              'stringData': {**keys, 'expected.json': json.dumps(expected())}}
    kubectl('apply', '-f', '-', input=json.dumps(secret))
    del keys, secret
    image = k3s_image()
    print(f'==> restore test: newest {args.node} copy, {image}')
    kubectl('apply', '-f', '-', input=json.dumps(job(args.node, image)))
    try:
        state = ''
        for _ in range(320):
            state = kubectl('get', 'job', NAME, '-o',
                            'jsonpath={range .status.conditions[?(@.status=="True")]}{.type} {end}').stdout
            if 'Complete' in state or 'Failed' in state:
                break
            time.sleep(5)
        for c in ('pick', 'k3s', 'verify'):
            out = subprocess.run(['kubectl', '-n', NS, 'logs', f'job/{NAME}', '-c', c],
                                 capture_output=True, text=True, check=False).stdout.strip()
            for line in out.splitlines()[-12:]:
                print(f'  [{c}] {line}')
        if 'Complete' not in state:
            sys.exit('FAIL: restore test did not complete')
        print('==> restore test passed')
    finally:
        if not args.keep:
            cleanup()


if __name__ == '__main__':
    main()
