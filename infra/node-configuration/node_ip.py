"""Pin K3s's node-ip on one host (#391). Sent to the host by apply.py --node-ip.

Without a pin, kubelet picks a secondary IPv6 InternalIP by itself. On most
nodes the only candidates are SLAAC privacy addresses, which rotate and
expire: kubelet keeps the dead one, fails to validate it every ~10 s, and flips
between the ULA and GUA addresses about once a minute. That churns node-status
writes and leaves the host guard's IPv6 allowlist stale (#408).

The pin lives in its own drop-in, /etc/rancher/k3s/config.yaml.d/20-node-ip.yaml,
which is where zachd-ubuntu-3 and -5 were pinned by hand in October. K3s reads
it only at start, so a changed pin restarts k3s or k3s-agent (KillMode=process:
pods keep running) and waits for kubelet to answer again. If it doesn't, the
previous drop-in is put back and the unit restarted again.

Usage: node_ip.py check|apply|restart|rollback '["192.168.4.22", ...]'
`apply` restarts k3s, so run it under systemd-run (onnode --unit), never in the
helper pod's exec stream, which a kubelet restart cuts. `restart` is the plain
second restart apply.py does once the Node's InternalIPs have converged: a k3s
component reads the Node at startup, while the old IPv6 is still on it, and
logs "NodeIPs changed" against that stale copy about once a minute until k3s
restarts again (seen on all eight re-pinned nodes, 2026-12-31).
"""
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

DROPIN = Path('/etc/rancher/k3s/config.yaml.d/20-node-ip.yaml')
CONFIG = Path('/etc/rancher/k3s/config.yaml')
BACKUP = Path('/run/selfhosted-node-ip.json')
HEALTHZ = 'http://127.0.0.1:10248/healthz'
HEADER = ('# Managed by selfhosted/infra/node-configuration (apply.py --node-ip, #391).\n'
          '# IPv4 InternalIP first, then any stable (non-temporary) IPv6 address.\n'
          '# Without a pin, kubelet adopts a rotating IPv6 privacy address.\n')


def render(addresses):
    return HEADER + 'node-ip:\n' + ''.join(f'  - {a}\n' for a in addresses)


def pinned(text):
    """The node-ip values in a K3s config file: list form or comma-separated."""
    values, in_list = [], False
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].rstrip()
        if not line.strip():
            continue
        if line.startswith('node-ip:'):
            inline = line.split(':', 1)[1].strip().strip('"\'')
            if inline:
                values += [v.strip() for v in inline.split(',') if v.strip()]
            in_list = not inline
        elif in_list and line.lstrip().startswith('- '):
            values.append(line.lstrip()[2:].strip().strip('"\''))
        elif not line.startswith((' ', '\t')):
            in_list = False
    return values


def unit():
    for name in ('k3s', 'k3s-agent'):
        if subprocess.run(['systemctl', 'is-enabled', '--quiet', name]).returncode == 0:
            return name
    raise RuntimeError('neither k3s nor k3s-agent is enabled')


def conflicts(name):
    """Any other place that sets node-ip would silently win or merge."""
    found = []
    others = [CONFIG] + sorted(p for p in DROPIN.parent.glob('*.yaml') if p != DROPIN)
    for path in others:
        if path.is_file() and pinned(path.read_text()):
            found.append(str(path))
    exec_start = subprocess.run(['systemctl', 'show', name, '-p', 'ExecStart'],
                                capture_output=True, text=True).stdout
    if '--node-ip' in exec_start:
        found.append(f'{name}.service ExecStart')
    return found


def host_addresses():
    out = json.loads(subprocess.check_output(['ip', '-j', 'addr', 'show']))
    return {a['local']: a for link in out for a in link.get('addr_info', [])
            if a.get('scope') == 'global'}


def validate(addresses):
    if not addresses or ipaddress.ip_address(addresses[0]).version != 4:
        raise RuntimeError('the first node-ip must be the IPv4 InternalIP')
    held = host_addresses()
    for a in addresses:
        info = held.get(a)
        if info is None:
            raise RuntimeError(f'{a} is not on any interface')
        if info.get('secondary'):
            raise RuntimeError(f'{a} is a secondary address (see the README on address drift)')
        if info.get('temporary') or info.get('deprecated'):
            raise RuntimeError(f'{a} is a temporary or deprecated IPv6 address')


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        f.write(text)
        os.fchmod(f.fileno(), 0o600)
    os.replace(f.name, path)


def put_back(text):
    if text is None:
        DROPIN.unlink(missing_ok=True)
    else:
        write(DROPIN, text)


def healthy(name, timeout=180):
    """Kubelet answers, and on a server the local API server is ready."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(HEALTHZ, timeout=5) as r:
                ok = r.status == 200 and r.read().strip() == b'ok'
        except OSError:
            ok = False
        if ok and name == 'k3s':
            ok = subprocess.run(['k3s', 'kubectl', 'get', '--raw', '/readyz'],
                                capture_output=True, timeout=30).returncode == 0
        if ok:
            return True
        time.sleep(5)
    return False


def restart(name):
    subprocess.run(['systemctl', 'restart', name], check=True, timeout=300)
    if not healthy(name):
        raise RuntimeError(f'{name} not healthy within 180 s of restart')


def main(action, addresses):
    name = unit()
    text = DROPIN.read_text() if DROPIN.exists() else None
    current = pinned(text) if text is not None else []
    print(f'node-ip: unit={name} pinned={",".join(current) or "none"} want={",".join(addresses)}',
          flush=True)
    if action == 'restart':
        if current != addresses:
            raise RuntimeError('pin is not in place; run apply first')
        restart(name)
        print('node-ip: verified (restarted ' + name + ' on the converged Node)')
        return
    if action == 'rollback':
        state = json.loads(BACKUP.read_text())
        put_back(state['text'])
        restart(name)
        BACKUP.unlink()
        print('node-ip: rolled back')
        return
    clash = conflicts(name)
    if clash:
        raise RuntimeError('node-ip is also set in ' + ', '.join(clash))
    validate(addresses)
    if current == addresses:
        if action == 'apply' and text != render(addresses):
            # Same addresses, so K3s would read the same config: no restart.
            write(DROPIN, render(addresses))
        print('node-ip: verified' + ('' if action == 'apply' else ' (check)'))
        return
    if action == 'check':
        print('node-ip: DRIFT')
        return
    if action != 'apply':
        raise RuntimeError('invalid action ' + action)
    write(BACKUP, json.dumps({'text': text}))
    write(DROPIN, render(addresses))
    try:
        restart(name)
    except BaseException:
        put_back(text)
        try:
            restart(name)
        finally:
            print('node-ip: FAILED, restored the previous pin', flush=True)
        raise
    print('node-ip: verified (restarted ' + name + ')')


if __name__ == '__main__':
    try:
        main(sys.argv[1], json.loads(sys.argv[2]))
    except Exception as err:  # the operator reads the last line of the journal
        print(f'node-ip: FAILED {err}', flush=True)
        sys.exit(1)
