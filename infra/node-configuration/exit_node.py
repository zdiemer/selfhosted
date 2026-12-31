"""Advertise, verify or withdraw a node as a Tailscale exit node. Runs on the host as root.

apply.py sends this file's source with one JSON argument: the node's entry from
EXIT_NODES ({"routes": [...LAN CIDRs...]}), or null when the node is not one.

An exit node forwards its tailnet clients' traffic to the internet over both IP
families. IPv4 forwarding is already on for every k3s node. IPv6 forwarding is
not, and turning it on has a trap: with net.ipv6.conf.<if>.forwarding=1 the
kernel stops processing Router Advertisements on that interface unless
accept_ra is 2. These nodes take their IPv6 addresses and default route from
RAs handled by the kernel (NetworkManager's ipv6.method is `ignore`), so the
default route would quietly expire about 30 minutes later, and with it the
node's IPv6. So accept_ra=2 is written first, then forwarding:

  /etc/sysctl.d/80-selfhosted-exit-node.conf

systemd-sysctl applies it at boot, and its udev rule re-applies the per-interface
key when the NIC appears. The advertisement itself (`tailscale set
--advertise-exit-node --advertise-routes=...`) persists in tailscaled's state.

With null, a node that advertises nothing and has no file is left alone. One
that does has its advertisement withdrawn, IPv6 forwarding turned off and
accept_ra put back, in that order, and the file removed.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys

CONF = Path('/etc/sysctl.d/80-selfhosted-exit-node.conf')
SYSCTL_DIRS = [Path('/etc/sysctl.d'), Path('/run/sysctl.d'), Path('/usr/local/lib/sysctl.d'),
               Path('/usr/lib/sysctl.d'), Path('/lib/sysctl.d')]
SYSCTL_CONF = Path('/etc/sysctl.conf')  # read last, after every sysctl.d file
EXIT_ROUTES = {'0.0.0.0/0', '::/0'}


def run(*args, capture=True):
    result = subprocess.run(args, capture_output=capture, text=True, check=True)
    return result.stdout.strip() if capture else ''


def sysctl(key, value=None):
    if value is None:
        return run('sysctl', '-n', key)
    run('sysctl', '-q', '-w', '%s=%s' % (key, value))
    return value


def uplink():
    route = run('ip', '-4', 'route', 'get', '1.1.1.1').split()
    return route[route.index('dev') + 1]


def conf_text(dev, kernel_ra):
    lines = ['# Managed by selfhosted/infra/node-configuration (exit_node.py)',
             '# Tailscale exit node: forward IPv6 for tailnet clients.']
    if kernel_ra:
        lines += ['# Keep taking RAs (address, default route) while forwarding.',
                  'net.ipv6.conf.%s.accept_ra = 2' % dev]
    lines += ['net.ipv6.conf.all.forwarding = 1', '']
    return '\n'.join(lines)


def later_overrides(keys):
    """Files that systemd-sysctl reads after ours and that set one of our keys."""
    seen, files = set(), []
    for d in SYSCTL_DIRS:
        for f in sorted(d.glob('*.conf')) if d.is_dir() else []:
            if f.name not in seen:
                seen.add(f.name)
                files.append(f)
    files.sort(key=lambda f: f.name)
    later = [f for f in files if f.name > CONF.name]
    if SYSCTL_CONF.is_file():
        later.append(SYSCTL_CONF)
    hits = []
    for f in later:
        for line in f.read_text(errors='replace').splitlines():
            key = line.split('=', 1)[0].strip().lstrip('-')
            if '=' in line and not line.lstrip().startswith(('#', ';')) and key in keys:
                hits.append('%s: %s' % (f, line.strip()))
    return hits


def prefs():
    return json.loads(run('tailscale', 'debug', 'prefs'))


def advertised(p):
    return set(p.get('AdvertiseRoutes') or [])


def install(entry):
    routes = sorted(entry['routes'])
    if sysctl('net.ipv4.ip_forward') != '1':
        raise SystemExit('exit node: FAILED net.ipv4.ip_forward is off (k3s should have set it)')
    dev = uplink()
    ra_key = 'net.ipv6.conf.%s.accept_ra' % dev
    # 1: the kernel handles RAs and needs 2 to keep doing so. 2: already set
    # (a re-run). 0: something else (NetworkManager, networkd) handles them.
    kernel_ra = sysctl(ra_key) in ('1', '2')
    text = conf_text(dev, kernel_ra)
    keys = {'net.ipv6.conf.all.forwarding'} | ({ra_key} if kernel_ra else set())
    hits = later_overrides(keys)
    if hits:
        raise SystemExit('exit node: FAILED a later sysctl file would undo ours at boot: ' + '; '.join(hits))
    before = run('ip', '-6', 'route', 'show', 'default')
    if kernel_ra:
        sysctl(ra_key, 2)
    sysctl('net.ipv6.conf.all.forwarding', 1)
    if not CONF.exists() or CONF.read_text() != text:
        CONF.write_text(text)
        CONF.chmod(0o644)
    if kernel_ra and sysctl(ra_key) != '2':
        raise SystemExit('exit node: FAILED %s did not stick' % ra_key)
    if before and not run('ip', '-6', 'route', 'show', 'default'):
        raise SystemExit('exit node: FAILED IPv6 default route vanished')
    run('tailscale', 'set', '--advertise-exit-node', '--advertise-routes=' + ','.join(routes), capture=False)
    got = advertised(prefs())
    if got != EXIT_ROUTES | set(routes):
        raise SystemExit('exit node: FAILED advertising %s' % sorted(got))
    print('exit node: advertising exit + %s via %s (accept_ra %s, ipv6 forwarding on)'
          % (','.join(routes), dev, '2' if kernel_ra else 'not kernel-managed'))


def remove():
    had_conf = CONF.exists()
    if not advertised(prefs()) and not had_conf:
        print('exit node: none')
        return
    run('tailscale', 'set', '--advertise-exit-node=false', '--advertise-routes=', capture=False)
    if had_conf:
        ra = [l.split('=')[0].strip() for l in CONF.read_text().splitlines() if '.accept_ra' in l]
        sysctl('net.ipv6.conf.all.forwarding', 0)
        for key in ra:
            sysctl(key, 1)
        CONF.unlink()
    if advertised(prefs()):
        raise SystemExit('exit node: FAILED still advertising %s' % sorted(advertised(prefs())))
    print('exit node: withdrawn')


def main(argv):
    if not shutil.which('tailscale'):
        print('exit node: tailscale not installed')
        return
    entry = json.loads(argv[1])
    install(entry) if entry else remove()


if __name__ == '__main__':
    main(sys.argv)
