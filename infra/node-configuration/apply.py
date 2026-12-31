#!/usr/bin/env python3
"""Apply shared node prerequisites using the operator's existing admin identity."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/lib'))
from node_exec import node_session

LABEL = 'infra.zachd.dev/memory-tier'
THRESHOLD = 6 * 1024**3

# Nodes that host GitHub Actions runner pods (infra/actions-runner). The label is
# what runner pods prefer; the PreferNoSchedule taint steers every long-lived
# workload elsewhere, so CI bursts have room without starving anything. Both are
# soft: a runner still falls back to a server when these are busy or down, and
# nothing is evicted. laptop-6 is left out on purpose: it is on Wi-Fi and gets
# unplugged, which would kill jobs mid-run.
CI_KEY = 'infra.zachd.dev/ci-runner'
CI_NODES = {'zachd-ubuntu-laptop', 'zachd-ubuntu-laptop-2'}

# Per-node CPU power profiles, persisted as a boot-time systemd unit by
# power_profile.py. A node not listed here has any installed profile removed.
# Keys: pl1_w / pl2_w (RAPL long/short-term package limits, watts), governor, epp,
# boost (bool), thermald ('off'; set it whenever pl1_w/pl2_w are set, see power_profile.py).
#
# zachd-ubuntu-2 is a 2018 Mac mini (i7-8700B). Linux can't drive its fan (the
# T2 owns it), and it ran 75 C idle / 95-100 C under load with millions of
# throttle events, because /etc/default/cpufrequtils pinned the `performance`
# governor and RAPL allowed 100/125 W. Benchmarked 2026-12-30 (openssl sha256):
# 45/55 W + powersave/balance_performance cut idle power 20 -> 10 W and idle temp
# 75 -> 61 C, all-core throttles 128 -> 0, for -0.5% all-core and +3% single-core
# throughput. Single-core turbo still touches 100 C; that is cooling (#381).
#
# The other upcycled nodes only drop the `performance` governor that a hand-written
# /etc/default/cpufrequtils pinned on them (max clocks even at idle). Which
# governor is the dynamic one depends on the driver: under intel_pstate (active)
# and amd-pstate-epp it is `powersave` + an EPP hint; under acpi-cpufreq and
# intel_cpufreq (passive) `powersave` means *minimum clocks*, so those use
# `schedutil`.
#
# zachd-ubuntu-4 and -5 are the purpose-built servers; benchmarked 2026-12-30
# (openssl sha256, under their normal load). ubuntu-4 (i9-13900H) gets the
# balanced EPP only: idle 60 -> 50 W and 83 -> 78 C, single-core throttling gone,
# all-core -2% (noise); a 45/65 W cap cost ~24% all-core, so no RAPL cap.
# ubuntu-5 (Ryzen 9 9955HX) is left on `performance`: ollama-vision keeps it at
# load ~25, balanced changed nothing, and boost off cost ~30% single-core. It sits
# at ~94 C by AMD design (boost to the thermal limit; Tjmax 100 C).
# zachd-ubuntu-6 (Ryzen 7 6800H, a cheap mini PC) ran pinned at ~92 C / ~50 W
# package around the clock; boost off: idle 92 -> 61 C and 32 -> 12 W, all-core
# 84 -> 63 C and 47 -> 24 W, for -20-25% peak CPU (3.2 GHz cap).
BALANCED = {'governor': 'powersave', 'epp': 'balance_performance'}
POWER_PROFILES = {
    'zachd-ubuntu-1': {'governor': 'schedutil'},          # Ryzen 3 2200G, acpi-cpufreq
    # thermald (no config) moves PL1 up to the 65 W TDP as a cooling knob, overriding
    # the cap within half an hour; PROCHOT at Tjmax still protects the CPU.
    'zachd-ubuntu-2': {'pl1_w': 45, 'pl2_w': 55, **BALANCED, 'thermald': 'off'},
    'zachd-ubuntu-3': BALANCED,                            # i5-8500T, intel_pstate
    'zachd-ubuntu-4': BALANCED,                            # i9-13900H, intel_pstate; no cap
    'zachd-ubuntu-6': {**BALANCED, 'boost': False},       # Ryzen 7 6800H, amd-pstate-epp
    'zachd-ubuntu-laptop-2': {'governor': 'schedutil'},   # i5-5300U, intel_cpufreq
    'zachd-ubuntu-laptop-6': {'governor': 'schedutil'},   # Pentium N5030, intel_cpufreq
}
POWER_SOURCE = (Path(__file__).resolve().parent / 'power_profile.py').read_text()

# Tailscale exit nodes: a personal VPN home (#378). Each also advertises the
# home LAN, so LAN-only devices (router, printer, TV) are reachable through it;
# two of them make that route fail over on its own. Both are wired, always-on
# workers with no stability history (not ubuntu-2's lockups, laptop-6's Wi-Fi
# or bad RAM, or a control-plane node). The tailnet policy auto-approves both
# (infra/provider-iac/tailscale/policy.hujson autoApprovers). A node not listed
# here has any exit-node advertisement and its IPv6-forwarding sysctl removed.
HOME_LAN = '192.168.4.0/22'
EXIT_NODES = {
    'zachd-ubuntu-4': {'routes': [HOME_LAN]},
    'zachd-ubuntu-6': {'routes': [HOME_LAN]},
}
EXIT_SOURCE = (Path(__file__).resolve().parent / 'exit_node.py').read_text()

# K3s node-ip pins (#391), written by `--node-ip` to
# /etc/rancher/k3s/config.yaml.d/20-node-ip.yaml. Every node gets its IPv4
# InternalIP. A node listed here also keeps a stable IPv6 address: EUI-64
# (`...ff:fe...`), never a SLAAC privacy address, which rotates and expires.
# These two were pinned by hand in October 2026 (scripts/k3s/README.md), and
# keeping them as they are avoids restarting two of the three etcd members for
# no gain. Any other node is IPv4-only: its only IPv6 candidates rotate, and
# flannel, the network policies and infra/host-containment all key on IPv4.
NODE_IP_V6 = {
    'zachd-ubuntu-3': ['fd35:ace4:a929:1:b20c:d1ff:fe66:8b0e'],  # eno1
    'zachd-ubuntu-5': ['fd35:ace4:a929:1:3a05:25ff:fe3a:5204'],  # enp4s0
}
NODE_IP_SOURCE = (Path(__file__).resolve().parent / 'node_ip.py').read_text()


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

# NetworkManager must never own Kubernetes interfaces. Every node runs netplan's
# NetworkManager renderer, and NM "assumes" cni0, flannel.1 and each pod's veth
# as external devices. When NM restarts -- `netplan apply`, a package upgrade --
# it tears those down: on 2026-12-17 a `netplan apply` on zachd-ubuntu-5
# detached every pod veth from cni0, and every pod on the node lost networking
# while the node itself stayed Ready. Marking them unmanaged makes NM leave
# them alone. `nmcli general reload conf` re-reads the setting without a
# restart; the step proves NM now reports them unmanaged and that no pod lost
# its cni0 port, and fails loudly otherwise.
NM_CODE = """
import shutil, subprocess
from pathlib import Path
if not shutil.which('nmcli') or subprocess.run(['systemctl', 'is-active', '--quiet', 'NetworkManager']).returncode:
    print('networkmanager: not running')
    raise SystemExit
PATH = Path('/etc/NetworkManager/conf.d/90-selfhosted-k8s-unmanaged.conf')
CONTENT = ('# Managed by selfhosted/infra/node-configuration\\n'
           '[keyfile]\\n'
           'unmanaged-devices=interface-name:cni0;interface-name:flannel*;interface-name:veth*\\n')

def k8s(device):
    return device == 'cni0' or device.startswith(('flannel', 'veth'))

def cni_ports():
    r = subprocess.run(['ip', '-o', 'link', 'show', 'master', 'cni0'], capture_output=True, text=True)
    return {l.split(':')[1].strip().split('@')[0] for l in r.stdout.splitlines()}

def exists(link):
    return subprocess.run(['ip', 'link', 'show', link], capture_output=True).returncode == 0

before = cni_ports()
changed = not PATH.exists() or PATH.read_text() != CONTENT
if changed:
    PATH.write_text(CONTENT)
    PATH.chmod(0o644)
    subprocess.run(['nmcli', 'general', 'reload', 'conf'], check=True)
devices = subprocess.check_output(['nmcli', '-t', '-f', 'DEVICE,STATE', 'device'], text=True)
managed = [d for d, _, s in (l.rpartition(':') for l in devices.splitlines()) if k8s(d) and s != 'unmanaged']
# A pod deleted meanwhile takes its veth with it; only a surviving veth that
# left the bridge means NM touched pod networking.
lost = sorted(p for p in before - cni_ports() if exists(p))
if lost:
    raise SystemExit('networkmanager: FAILED veths detached from cni0: ' + ','.join(lost))
if managed:
    raise SystemExit('networkmanager: FAILED still managed: ' + ','.join(managed))
print('networkmanager: k8s interfaces unmanaged, %d cni0 ports kept%s'
      % (len(cni_ports()), '' if changed else ' (unchanged)'))
"""

# k3s waits for tailscaled and never stops retrying. This drop-in was hand-made
# on every node with StartLimitIntervalSec=0 under [Service], where systemd
# ignores it ("Unknown key name ... ignoring") and keeps the default 5 starts
# per 10 s. It belongs in [Unit]. Only `daemon-reload`: never restart k3s here.
K3S_DROPIN_CODE = """
import subprocess
from pathlib import Path
CONTENT = ('# Managed by selfhosted/infra/node-configuration\\n'
           '[Unit]\\nAfter=tailscaled.service\\nWants=tailscaled.service\\n'
           'StartLimitIntervalSec=0\\n\\n'
           '[Service]\\nRestart=always\\nRestartSec=10\\n')
def active(unit):
    return subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode == 0
units = [u for u in ('k3s', 'k3s-agent') if active(u)]
if len(units) != 1:
    raise SystemExit('k3s drop-in: FAILED expected one active k3s unit, found %s' % units)
unit = units[0]
path = Path('/etc/systemd/system/%s.service.d/tailscale.conf' % unit)
pid = subprocess.check_output(['systemctl', 'show', unit, '-p', 'MainPID', '--value'], text=True).strip()
changed = not path.exists() or path.read_text() != CONTENT
if changed:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_suffix('.new').write_text(CONTENT)
    path.with_suffix('.new').chmod(0o644)
    path.with_suffix('.new').replace(path)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
show = dict(l.split('=', 1) for l in subprocess.check_output(
    ['systemctl', 'show', unit, '-p', 'StartLimitIntervalUSec', '-p', 'Restart', '-p', 'MainPID'],
    text=True).splitlines())
if show['StartLimitIntervalUSec'] != '0' or show['Restart'] != 'always':
    raise SystemExit('k3s drop-in: FAILED %s' % show)
if show['MainPID'] != pid:
    raise SystemExit('k3s drop-in: FAILED %s restarted (pid %s -> %s)' % (unit, pid, show['MainPID']))
print('k3s drop-in: %s waits for tailscaled, no start limit%s' % (unit, '' if changed else ' (unchanged)'))
"""


# A node must originate traffic from its Kubernetes InternalIP. Etcd peer
# certificates and infra/host-containment's allowlists are keyed to that
# address, so a node that sources from anything else can still dial out on
# established streams but cannot open new peer connections. zachd-ubuntu-5
# took a fresh DHCP lease (.29) on its 2026-12-03 reboot with .21 hand-added as
# a secondary; nothing noticed until 2026-12-16, when zachd-ubuntu-3 fell
# behind, needed an etcd snapshot from ubuntu-5, and stayed NotReady for 25 h.
# Read-only: drift is reported, never "fixed" here. Pin the address with a DHCP
# reservation on the router (or a reviewed static netplan), then re-run.
# The source check alone is not enough: an `ip route replace ... src` stopgap
# makes it pass until the next reboot or lease change, so a hand-added
# secondary InternalIP or any other address on the interface is drift too.
ADDRESS_CODE = """
import json, subprocess, sys
want = sys.argv[1]
route = subprocess.check_output(['ip', '-4', 'route', 'get', '1.1.1.1'], text=True).split()
src, dev = route[route.index('src') + 1], route[route.index('dev') + 1]
info = json.loads(subprocess.check_output(['ip', '-4', '-j', 'addr', 'show', 'dev', dev]))[0]['addr_info']
held = [a for a in info if a.get('scope') == 'global']
mine = [a for a in held if a['local'] == want]
problems = []
if src != want:
    problems.append('default source ' + src)
if not mine:
    problems.append('InternalIP not on ' + dev)
elif mine[0].get('secondary'):
    problems.append('InternalIP is a secondary address')
others = [a['local'] for a in held if a['local'] != want]
if others:
    problems.append(dev + ' also holds ' + ','.join(others))
if problems:
    print('node address: DRIFT (InternalIP %s): %s' % (want, '; '.join(problems)))
else:
    print('node address: ' + src)
"""


# A userspace OOM killer (#171). With no swap on most nodes, the kernel's own
# OOM killer fires late: on 2026-09-11 zachd-ubuntu-4 thrashed page cache for
# 19 minutes at load 189 with no kill, and on 2026-12-24 the kernel's eventual
# kill took dbus on zachd-ubuntu-3, which stopped NetworkManager and lost the
# DHCP lease. earlyoom picks by oom_score, which already includes kubelet's
# per-QoS oom_score_adj (BestEffort first, Guaranteed last, kubelet and k3s
# -999), so it kills pods in the order kubelet would evict them.
# Thresholds sit below kubelet's eviction (soft 768Mi, hard 512Mi), so kubelet
# still gets to evict gracefully first: SIGTERM at the lower of 3% and 384 MiB
# available, SIGKILL at half that. On a node with swap, earlyoom also waits
# until free swap is under 10%. --avoid keeps the node itself alive: k3s and
# containerd, tailscaled, sshd, systemd and dbus/NetworkManager (the 12-24
# failure). systemd-oomd stays as Ubuntu left it (active on the nodes with swap,
# where it watches user sessions and swap); it does not act on kubepods.
EARLYOOM_ARGS = ('-m 3 -M 393216 -r 3600 --avoid '
                 '^(k3s|k3s-server|k3s-agent|containerd|containerd-shim.*|tailscaled|sshd'
                 '|systemd.*|dbus-daemon|dbus-broker|NetworkManager|earlyoom)$')
EARLYOOM_CODE = """
import os, shutil, subprocess, sys, time
from pathlib import Path
args = sys.argv[1]
conf = Path('/etc/default/earlyoom')
content = ('# Managed by selfhosted/infra/node-configuration (#171)\\n'
           'EARLYOOM_ARGS="%s"\\n' % args)
changed = not conf.exists() or conf.read_text() != content
if changed:
    # Before the package, so its first start already uses these thresholds;
    # --force-confold keeps this file instead of the package default (-m 10).
    conf.write_text(content)
    conf.chmod(0o644)
env = dict(os.environ, DEBIAN_FRONTEND='noninteractive')
if not shutil.which('earlyoom'):
    install = ['apt-get', 'install', '-y', '--no-install-recommends', '-o', 'DPkg::Lock::Timeout=300',
               '-o', 'Dpkg::Options::=--force-confold', 'earlyoom']
    if subprocess.run(install, env=env, stdout=subprocess.DEVNULL).returncode:
        subprocess.run(['apt-get', 'update', '-o', 'DPkg::Lock::Timeout=300'], env=env,
                       stdout=subprocess.DEVNULL, check=True)
        subprocess.run(install, env=env, stdout=subprocess.DEVNULL, check=True)
    changed = True
subprocess.run(['systemctl', 'enable', '--quiet', 'earlyoom'], check=True)
if changed or subprocess.run(['systemctl', 'is-active', '--quiet', 'earlyoom']).returncode:
    subprocess.run(['systemctl', 'restart', 'earlyoom'], check=True)
# Right after a restart (or the package's own first start) MainPID can still
# be 0 or the outgoing process: give the new one a few seconds to settle.
want, argv = [a.encode() for a in args.split()], []
for _ in range(20):
    pid = subprocess.check_output(['systemctl', 'show', 'earlyoom', '-p', 'MainPID', '--value'], text=True).strip()
    try:
        argv = Path('/proc/%s/cmdline' % pid).read_bytes().split(b'\\0') if pid != '0' else []
    except OSError:
        argv = []
    if argv[1:-1] == want:
        break
    time.sleep(0.5)
else:
    raise SystemExit('earlyoom: FAILED running with %r' % argv)
print('earlyoom: active, %s' % ' '.join(args.split()[:4]) + ('' if changed else ' (unchanged)'))
"""


def internal_ip(node):
    for address in node['status']['addresses']:
        if address['type'] == 'InternalIP' and ':' not in address['address']:
            return address['address']
    raise RuntimeError(f"{node['metadata']['name']}: no IPv4 InternalIP")


def node_ips(node):
    """What --node-ip pins on this node: its IPv4 InternalIP, then NODE_IP_V6."""
    return [internal_ip(node)] + NODE_IP_V6.get(node['metadata']['name'], [])


def control_plane_ready():
    """All control-plane nodes Ready and the API server's etcd check passing."""
    nodes = json.loads(subprocess.check_output(['kubectl', 'get', 'nodes', '-o', 'json']))['items']
    servers = [n for n in nodes if 'node-role.kubernetes.io/control-plane' in n['metadata']['labels']]
    ready = [n['metadata']['name'] for n in servers
             if any(c['type'] == 'Ready' and c['status'] == 'True' for c in n['status']['conditions'])]
    readyz = subprocess.run(['kubectl', 'get', '--raw', '/readyz?verbose'], capture_output=True, text=True)
    etcd = readyz.returncode == 0 and '[+]etcd ok' in readyz.stdout
    return len(ready) == len(servers) and etcd, f'{len(ready)}/{len(servers)} servers Ready, etcd ok={etcd}'


def run_node_ip_unit(name, action, want):
    """Run node_ip.py under systemd-run on the host and return its last line.
    The helper pod's exec stream drops while kubelet restarts; keep asking."""
    script = '/run/selfhosted-node-ip.py'
    subprocess.run(['onnode', name, '--via', 'pod', '-f', '-', '--', 'sh', '-c',
                    f'umask 077; cat > {script}'], input=NODE_IP_SOURCE, text=True, check=True)
    unit = f'selfhosted-node-ip-{action}-{int(time.time())}'
    subprocess.run(['onnode', name, '--via', 'pod', '--unit', unit,
                    shlex.join(['python3', script, action, want])], check=True, stdout=subprocess.DEVNULL)
    deadline, shown = time.monotonic() + 600, 0
    while time.monotonic() < deadline:
        time.sleep(10)
        probe = subprocess.run(
            ['onnode', name, '--via', 'pod', '--',
             'sh', '-c', f'systemctl is-active {unit} || true; journalctl -u {unit} -o cat --no-pager'],
            capture_output=True, text=True)
        if probe.returncode:
            continue
        state, _, log = probe.stdout.partition('\n')
        lines = [l for l in log.splitlines() if l.startswith('node-ip: ')]
        for line in lines[shown:]:
            print('  ' + line, flush=True)
        shown = len(lines)
        if state.strip() not in ('active', 'activating') and lines:
            return lines[-1]
    raise SystemExit(f"{name}: {unit} gave no result within 10 minutes; onnode {name} 'journalctl -u {unit}'")


def wait_control_plane(name):
    for _ in range(18):
        ok, why = control_plane_ready()
        if ok:
            break
        time.sleep(10)
    print(f'  control plane: {why}', flush=True)
    if not ok:
        raise SystemExit(f'{name}: control plane unhealthy after restart: {why}')


def node_ip_change(node, action):
    """check runs in the helper pod; apply/rollback restart k3s, so they run under
    systemd-run on the host (run_node_ip_unit)."""
    name = node['metadata']['name']
    want = json.dumps(node_ips(node))
    if action == 'check':
        subprocess.run(['onnode', name, '--via', 'pod', '--', 'python3', '-c', NODE_IP_SOURCE, 'check', want],
                       check=True)
        return
    server = 'node-role.kubernetes.io/control-plane' in node['metadata']['labels']
    if server:
        ok, why = control_plane_ready()
        if not ok:
            raise SystemExit(f'{name}: refusing to restart an etcd member: {why}')
    last = run_node_ip_unit(name, action, want)
    if not last.startswith(('node-ip: verified', 'node-ip: rolled back')):
        raise SystemExit(f'{name}: {last}')
    subprocess.run(['kubectl', 'wait', '--for=condition=Ready', f'node/{name}', '--timeout=180s'],
                   check=True, stdout=subprocess.DEVNULL)
    if server:
        wait_control_plane(name)
    if action != 'apply' or 'restarted' not in last:
        return
    # K3s's embedded cloud controller rewrites status.addresses on its own
    # sync, minutes after kubelet is up; a dropped IPv6 lingers until then.
    for _ in range(42):
        current = json.loads(subprocess.check_output(['kubectl', 'get', 'node', name, '-o', 'json']))
        got = [a['address'] for a in current['status']['addresses'] if a['type'] == 'InternalIP']
        if got == node_ips(node):
            break
        time.sleep(10)
    else:
        raise SystemExit(f'{name}: Node InternalIPs still {got} after 7 minutes, expected {node_ips(node)}')
    print(f'  InternalIP: {", ".join(got)}', flush=True)
    # Then restart once more, so nothing in k3s starts from the stale Node.
    last = run_node_ip_unit(name, 'restart', want)
    if not last.startswith('node-ip: verified'):
        raise SystemExit(f'{name}: {last}')
    subprocess.run(['kubectl', 'wait', '--for=condition=Ready', f'node/{name}', '--timeout=180s'],
                   check=True, stdout=subprocess.DEVNULL)
    if server:
        wait_control_plane(name)


def apply_ci_role(node):
    """Label and taint CI_NODES, and clear both from any node no longer in it."""
    name = node['metadata']['name']
    has_label = CI_KEY in node['metadata'].get('labels', {})
    has_taint = any(t['key'] == CI_KEY for t in node['spec'].get('taints') or [])
    if name in CI_NODES:
        subprocess.run(['kubectl', 'label', 'node', name, f'{CI_KEY}=preferred', '--overwrite'], check=True)
        subprocess.run(['kubectl', 'taint', 'node', name, f'{CI_KEY}=preferred:PreferNoSchedule', '--overwrite'],
                       check=True)
        print(f'  ci-runner: labelled and tainted {CI_KEY}=preferred:PreferNoSchedule', flush=True)
        return
    if has_label:
        subprocess.run(['kubectl', 'label', 'node', name, f'{CI_KEY}-'], check=True)
    if has_taint:
        subprocess.run(['kubectl', 'taint', 'node', name, f'{CI_KEY}-'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='write labels and persistent host sysctl')
    parser.add_argument('--node', action='append', help='limit to these nodes (repeatable); default all')
    parser.add_argument('--hardening', action='store_true', help='only check the host security baseline')
    parser.add_argument('--wake-on-lan', action='store_true',
                        help='only check Wake-on-LAN on the default-route interface')
    parser.add_argument('--node-ip', action='store_true',
                        help='only check the K3s node-ip pin (#391); --apply restarts k3s on that node')
    parser.add_argument('--restart', action='store_true',
                        help='with --node-ip: one plain k3s restart on a node whose pin is in place')
    parser.add_argument('--rollback', action='store_true',
                        help='undo the last --hardening, --wake-on-lan or --node-ip change before reboot')
    args = parser.parse_args()
    if sum([args.hardening, args.wake_on_lan, args.node_ip]) > 1:
        parser.error('--hardening, --wake-on-lan and --node-ip are separate runs')
    host_mode = args.hardening or args.wake_on_lan or args.node_ip
    if args.rollback and (not host_mode or args.apply):
        parser.error('--rollback requires --hardening, --wake-on-lan or --node-ip without --apply')
    if host_mode and (args.apply or args.rollback) and len(args.node or []) != 1:
        parser.error('select exactly one --node for a host change')
    nodes = json.loads(subprocess.check_output(['kubectl', 'get', 'nodes', '-o', 'json']))['items']
    if args.node:
        nodes = [n for n in nodes if n['metadata']['name'] in args.node]
        missing = set(args.node) - {n['metadata']['name'] for n in nodes}
        if missing:
            raise SystemExit('unknown node(s): ' + ', '.join(sorted(missing)))
    if args.restart and not (args.node_ip and len(args.node or []) == 1 and not (args.apply or args.rollback)):
        parser.error('--restart takes --node-ip and exactly one --node')
    if args.node_ip:
        action = ('restart' if args.restart else 'rollback' if args.rollback
                  else 'apply' if args.apply else 'check')
        for node in nodes:
            print(node['metadata']['name'], 'node-ip', action, flush=True)
            node_ip_change(node, action)
        return
    if host_mode:
        here = Path(__file__).resolve().parent
        policy = (here / '99-z-k3s-security.conf').read_text() if args.hardening else ''
        source = (here / ('harden.py' if args.hardening else 'wake_on_lan.py')).read_text()
        action = 'rollback' if args.rollback else 'apply' if args.apply else 'check'
        for node in nodes:
            name = node['metadata']['name']
            print(name, action, flush=True)
            subprocess.run(['onnode', name, '--via', 'pod', '-f', '-', '--',
                            'python3', '-c', source, action], input=policy, text=True, check=True)
        return
    drift = []
    for node in nodes:
        name = node['metadata']['name']
        tier = 'low' if memory_bytes(node['status']['capacity']['memory']) < THRESHOLD else 'standard'
        print(f'{name}: {LABEL}={tier}; vm.max_map_count >= 262144; tailscale accept-dns=false; '
              'host resolv.conf -> resolved upstreams; NetworkManager leaves k8s interfaces; '
              'earlyoom; source address == InternalIP' + ('; ci-runner node' if name in CI_NODES else '')
              + ('; power profile %s' % POWER_PROFILES[name] if name in POWER_PROFILES else '')
              + ('; tailscale exit node + %s' % ','.join(EXIT_NODES[name]['routes']) if name in EXIT_NODES else ''),
              flush=True)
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
                result = execute(['python3', '-c', NM_CODE]).decode().strip()
                if not result.startswith('networkmanager: ') or 'FAILED' in result:
                    raise RuntimeError(f'{name}: NetworkManager step failed: {result}')
                print(f'  {result}', flush=True)
                profile = json.dumps(POWER_PROFILES.get(name))
                result = execute(['python3', '-c', POWER_SOURCE, profile]).decode().strip()
                if not result.startswith('power profile: ') or 'FAILED' in result:
                    raise RuntimeError(f'{name}: power profile step failed: {result}')
                print(f'  {result}', flush=True)
                result = execute(['python3', '-c', K3S_DROPIN_CODE]).decode().strip()
                if not result.startswith('k3s drop-in: ') or 'FAILED' in result:
                    raise RuntimeError(f'{name}: k3s drop-in step failed: {result}')
                print(f'  {result}', flush=True)
                result = execute(['python3', '-c', EXIT_SOURCE, json.dumps(EXIT_NODES.get(name))]).decode().strip()
                if not result.startswith('exit node: ') or 'FAILED' in result:
                    raise RuntimeError(f'{name}: exit node step failed: {result}')
                print(f'  {result}', flush=True)
                # Through onnode's helper pod, not this Job: the Job's 128Mi limit
                # SIGKILLs `apt-get update` (zachd-ubuntu-1, 2026-12-31).
                result = subprocess.run(['onnode', name, '--via', 'pod', '--', 'python3', '-c', EARLYOOM_CODE,
                                         EARLYOOM_ARGS], capture_output=True, text=True).stdout.strip()
                if not result.startswith('earlyoom: active'):
                    raise RuntimeError(f'{name}: earlyoom step failed: {result}')
                print(f'  {result}', flush=True)
                result = execute(['python3', '-c', ADDRESS_CODE, internal_ip(node)]).decode().strip()
                print(f'  {result}', flush=True)
                if 'DRIFT' in result:
                    drift.append(name)
            subprocess.run(['kubectl', 'label', 'node', name, f'{LABEL}={tier}', '--overwrite'], check=True)
            apply_ci_role(node)
    if drift:
        raise SystemExit('address drift on: ' + ', '.join(drift) + ' -- pin with a DHCP reservation, see README')


if __name__ == '__main__':
    main()
