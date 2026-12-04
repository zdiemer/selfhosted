#!/usr/bin/env python3
"""Apply shared node prerequisites using the operator's existing admin identity."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/lib'))
from node_exec import node_session

LABEL = 'infra.zachd.dev/memory-tier'
THRESHOLD = 6 * 1024**3


def memory_bytes(value):
    for suffix, multiplier in [('Ki', 1024), ('Mi', 1024**2), ('Gi', 1024**3)]:
        if value.endswith(suffix):
            return int(value[:-len(suffix)]) * multiplier
    return int(value)


HOST_CODE = '''
from pathlib import Path
import subprocess
current = int(subprocess.check_output(['sysctl', '-n', 'vm.max_map_count']))
# Never reduce a larger host setting required by another application.
target = max(262144, current)
path = Path('/etc/sysctl.d/70-shared-search.conf')
content = '# Managed by selfhosted/infra/node-configuration\\nvm.max_map_count = %d\\n' % target
if not path.exists() or path.read_text() != content:
    path.write_text(content)
    path.chmod(0o644)
subprocess.run(['sysctl', '-w', 'vm.max_map_count=%d' % target], check=True, stdout=subprocess.DEVNULL)
assert int(subprocess.check_output(['sysctl', '-n', 'vm.max_map_count'])) >= 262144
print('host prerequisites verified')
'''

# Nodes must never resolve through the tailnet's DNS. A cluster-hosted resolver
# (infra/adguard) set as Tailscale's global nameserver would otherwise become
# the nodes' own resolver: containerd can't pull the image that resolver needs,
# and k3s-resolv-conf.py hands 100.100.100.100 to CoreDNS as a pod upstream. On
# 2026-11-08 that loop black-holed DNS for the whole tailnet. `tailscale set`
# persists in tailscaled's state, so a reboot keeps it.
TAILSCALE_CODE = '''
import json, shutil, subprocess
if not shutil.which('tailscale'):
    print('tailscale dns: not installed')
    raise SystemExit
subprocess.run(['tailscale', 'set', '--accept-dns=false'], check=True)
prefs = json.loads(subprocess.check_output(['tailscale', 'debug', 'prefs']))
assert prefs.get('CorpDNS') is False, prefs.get('CorpDNS')
print('tailscale dns: off')
'''

# Host processes (containerd's image pulls, k3s, apt) must not resolve through
# a cluster service either. Ubuntu points /etc/resolv.conf at systemd-resolved's
# stub, 127.0.0.53:53. infra/adguard's LoadBalancer gives every node an svclb
# pod with hostPort 53, and the CNI portmap rule for that DNATs locally-
# destined port 53 -- including the stub -- into the pod network. So a node's
# DNS silently depended on AdGuard, the pod network and the node firewall's
# peer list; on 2026-12-03 a node whose IP changed lost DNS entirely and could
# not pull images. Pointing /etc/resolv.conf at resolved's upstream list (the
# same file k3s-resolv-conf.py already feeds kubelet) sends queries straight to
# the DHCP-provided servers, which are not local addresses and so are never
# DNATed. resolved keeps that file current; NetworkManager and netplan leave
# the symlink alone.
#
# Guarded: refuses anything but the stock resolved symlink, proves an upstream
# answers before switching, proves resolution after, and restores the previous
# link if that fails.
RESOLV_CODE = """
import os, random, socket, struct
from pathlib import Path
LINK = Path('/etc/resolv.conf')
UPSTREAM = '../run/systemd/resolve/resolv.conf'
KNOWN = {UPSTREAM, '../run/systemd/resolve/stub-resolv.conf',
         '/run/systemd/resolve/resolv.conf', '/run/systemd/resolve/stub-resolv.conf'}

def nameservers(path):
    out = []
    for line in Path(path).read_text().splitlines():
        f = line.split('#', 1)[0].split()
        if len(f) == 2 and f[0] == 'nameserver':
            out.append(f[1])
    return out

def answers(server, name='ghcr.io'):
    qid = random.randrange(65536)
    q = struct.pack('>HHHHHH', qid, 0x0100, 1, 0, 0, 0)
    q += b''.join(bytes([len(p)]) + p.encode() for p in name.split('.')) + b'\\0' + struct.pack('>HH', 1, 1)
    fam = socket.AF_INET6 if ':' in server else socket.AF_INET
    with socket.socket(fam, socket.SOCK_DGRAM) as s:
        s.settimeout(3)
        try:
            s.sendto(q, (server, 53))
            r = s.recv(4096)
        except OSError:
            return False
    return len(r) >= 12 and struct.unpack('>H', r[:2])[0] == qid and (r[3] & 0x0f) == 0 and struct.unpack('>H', r[6:8])[0] > 0

def point(target):
    tmp = LINK.with_name('.resolv.conf.selfhosted')
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(target)
    os.replace(tmp, LINK)

if not LINK.is_symlink():
    raise SystemExit('host dns: REFUSED /etc/resolv.conf is not a symlink')
before = os.readlink(LINK)
if before not in KNOWN:
    raise SystemExit('host dns: REFUSED unexpected target ' + before)
upstreams = [n for n in nameservers('/run/systemd/resolve/resolv.conf')
             if not n.startswith('127.') and n != '::1']
live = [n for n in upstreams[:3] if answers(n)]
if not live:
    raise SystemExit('host dns: REFUSED no upstream answers ' + ','.join(upstreams))
if before != UPSTREAM:
    point(UPSTREAM)
# Verify exactly what a host resolver now reads: the first three servers.
active = nameservers(LINK)[:3]
if not any(answers(n) for n in active) or any(n.startswith('127.') for n in active):
    point(before)
    raise SystemExit('host dns: FAILED after switch, restored ' + before)
print('host dns: upstream ' + ','.join(active) + ('' if before != UPSTREAM else ' (unchanged)'))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='write labels and persistent host sysctl')
    parser.add_argument('--node', action='append', help='limit to these nodes (repeatable); default all')
    args = parser.parse_args()
    nodes = json.loads(subprocess.check_output(['kubectl', 'get', 'nodes', '-o', 'json']))['items']
    if args.node:
        nodes = [n for n in nodes if n['metadata']['name'] in args.node]
        missing = set(args.node) - {n['metadata']['name'] for n in nodes}
        if missing:
            raise SystemExit('unknown node(s): ' + ', '.join(sorted(missing)))
    for node in nodes:
        name = node['metadata']['name']
        tier = 'low' if memory_bytes(node['status']['capacity']['memory']) < THRESHOLD else 'standard'
        print(f'{name}: {LABEL}={tier}; vm.max_map_count >= 262144; tailscale accept-dns=false; '
              'host resolv.conf -> resolved upstreams', flush=True)
        if args.apply:
            with node_session(name) as execute:
                result = execute(['python3', '-c', HOST_CODE]).decode().strip()
                if result != 'host prerequisites verified':
                    raise RuntimeError(f'{name}: host verification failed')
                result = execute(['python3', '-c', TAILSCALE_CODE]).decode().strip()
                if not result.startswith('tailscale dns: '):
                    raise RuntimeError(f'{name}: tailscale DNS verification failed')
                print(f'  {result}', flush=True)
                result = execute(['python3', '-c', RESOLV_CODE]).decode().strip()
                if not result.startswith('host dns: upstream'):
                    raise RuntimeError(f'{name}: host DNS switch failed: {result}')
                print(f'  {result}', flush=True)
            subprocess.run(['kubectl', 'label', 'node', name, f'{LABEL}={tier}', '--overwrite'], check=True)


if __name__ == '__main__':
    main()
