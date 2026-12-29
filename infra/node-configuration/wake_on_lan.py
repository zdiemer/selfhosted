"""Single-host Wake-on-LAN transaction. Sent to onnode as Python source.

Arms magic-packet wake on the node's default-route interface and makes it
survive a reboot. Every node renders netplan through NetworkManager, and
netplan writes `wake-on-lan=0` (disable) into each profile it generates unless
`wakeonlan` is set, so NetworkManager switched WoL off at every boot.

Two persistent pieces, then the live setting:

- NetworkManager's connection default `ethernet.wake-on-lan=64` (magic). It
  only affects profiles left at "default": NetworkManager's own
  "Wired connection 1" and NetworkManager-written netplan profiles.
- For a profile netplan generates from its own YAML (`netplan-<id>`), a
  drop-in passing `ethernet.wake-on-lan: "64"` through to that profile.
  Not `wakeonlan: true`, which also emits a systemd .link file; that file
  carries no naming policy, and udev uses only the first .link that matches.
  Before installing it, netplan renders the config twice into a scratch
  root, without and with the drop-in. The step refuses unless the first
  render matches the live /run files and the second differs from it only by
  that one key.
- `ethtool -s <dev> wol g` for now, no reboot or reconnect.

No NetworkManager restart, no device reapply: `nmcli general reload conf`
and `nmcli connection reload` only re-read files. The step proves no pod
veth left cni0 and the default route is unchanged, and undoes itself on
failure. Wake after a full power loss also needs the firmware's WoL / "power
on by PCIe" setting; see docs/cold-start.md.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

NM_CONF = Path('/etc/NetworkManager/conf.d/91-selfhosted-wake-on-lan.conf')
DROPIN = Path('/etc/netplan/60-selfhosted-wake-on-lan.yaml')
NETPLAN = Path('/etc/netplan')
RUN = Path('/run')
BACKUP = Path('/run/selfhosted-wake-on-lan.json')
MAGIC = '64'
NM_CONTENT = ('# Managed by selfhosted/infra/node-configuration (wake_on_lan.py)\n'
              '[connection-selfhosted-wake-on-lan]\n'
              'match-device=type:ethernet\n'
              'ethernet.wake-on-lan=' + MAGIC + '\n')
OVERRIDE = '#Netplan: passthrough override'


def out(*args):
    return subprocess.check_output(args, text=True)


def run(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)


def wake_flags(ethtool_text):
    """(supported, current) Wake-on flag strings from `ethtool <dev>`."""
    supported = re.search(r'Supports Wake-on:\s*(\S+)', ethtool_text)
    current = re.search(r'^\s*Wake-on:\s*(\S+)', ethtool_text, re.M)
    return (supported.group(1) if supported else ''), (current.group(1) if current else '')


def dropin_text(netplan_id):
    # JSON strings are valid YAML scalars, so the ID needs no YAML quoting rules.
    return ('# Managed by selfhosted/infra/node-configuration (wake_on_lan.py)\n'
            'network:\n  version: 2\n  ethernets:\n'
            f'    {json.dumps(netplan_id)}:\n'
            '      networkmanager:\n        passthrough:\n'
            f'          ethernet.wake-on-lan: "{MAGIC}"\n')


def render(extra=None):
    """netplan's /run output for the live /etc/netplan (plus `extra`), as {relpath: text}."""
    with tempfile.TemporaryDirectory() as root:
        etc = Path(root, 'etc/netplan')
        etc.mkdir(parents=True)
        for f in NETPLAN.glob('*.yaml'):
            if f != DROPIN:
                shutil.copy2(f, etc / f.name)
        if extra:
            (etc / DROPIN.name).write_text(extra)
            (etc / DROPIN.name).chmod(0o600)
        run('netplan', 'generate', '--root-dir', root)
        base = Path(root, 'run')
        return {str(p.relative_to(base)): p.read_text() for p in base.rglob('*') if p.is_file()}


def only_wol_changed(before, after):
    """True when `after` differs from `before` only by wake-on-lan=64 in [ethernet]."""
    strip = [line for line in before.splitlines() if not line.startswith('wake-on-lan=')]
    new = [line for line in after.splitlines() if not line.startswith('wake-on-lan=') and line != OVERRIDE]
    return strip == new and after.splitlines().count('wake-on-lan=' + MAGIC) == 1 \
        and not any(line.startswith('wake-on-lan=') and line != 'wake-on-lan=' + MAGIC
                    for line in after.splitlines())


def validate(netplan_id):
    """Refuse unless the drop-in changes exactly one key of exactly one profile."""
    target = f'NetworkManager/system-connections/netplan-{netplan_id}.nmconnection'
    baseline, candidate = render(), render(dropin_text(netplan_id))
    for rel, text in baseline.items():
        live = RUN / rel
        if not live.is_file() or live.read_text() != text:
            raise RuntimeError(f'netplan render does not reproduce live /run/{rel}; refusing')
    if set(candidate) != set(baseline) or target not in baseline:
        raise RuntimeError('drop-in changes which files netplan writes: '
                           + ', '.join(sorted(set(candidate) ^ set(baseline)) or [target]))
    changed = sorted(rel for rel in baseline if candidate[rel] != baseline[rel])
    if changed != [target] or not only_wol_changed(baseline[target], candidate[target]):
        raise RuntimeError('drop-in changes more than wake-on-lan: ' + ', '.join(changed))


def cni_ports():
    r = subprocess.run(['ip', '-o', 'link', 'show', 'master', 'cni0'], capture_output=True, text=True)
    return {line.split(':')[1].strip().split('@')[0] for line in r.stdout.splitlines()}


def route():
    fields = out('ip', '-4', 'route', 'get', '1.1.1.1').split()
    return fields[fields.index('dev') + 1], fields[fields.index('src') + 1]


def profile(dev):
    name = out('nmcli', '-g', 'GENERAL.CONNECTION', 'device', 'show', dev).strip()
    uuid = out('nmcli', '-g', 'connection.uuid', 'connection', 'show', name).strip() if name else ''
    return name, uuid


def nm_value(uuid):
    return out('nmcli', '-g', '802-3-ethernet.wake-on-lan', 'connection', 'show', uuid).strip()


def netplan_id(name, uuid):
    """The netplan ID behind a `netplan-<id>` profile netplan renders from its own YAML.

    None for NetworkManager-owned profiles: its auto "Wired connection 1", or
    a 90-NM-<uuid>.yaml NetworkManager writes itself (a drop-in there would be
    folded away the next time NetworkManager saves it).
    """
    if not name.startswith('netplan-') or (NETPLAN / f'90-NM-{uuid}.yaml').exists():
        return None
    return name[len('netplan-'):]


def write(path, text, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        f.write(text)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def reload_nm(netplan_changed):
    run('nmcli', 'general', 'reload', 'conf')
    if netplan_changed:
        run('netplan', 'generate')
        run('nmcli', 'connection', 'reload')


def restore(state):
    for key, path in (('nm_conf', NM_CONF), ('dropin', DROPIN)):
        if state[key] is None:
            path.unlink(missing_ok=True)
        else:
            write(path, state[key], 0o644 if path == NM_CONF else 0o600)
    reload_nm(True)
    run('ethtool', '-s', state['dev'], 'wol', state['wol'])


def main(action):
    if action == 'rollback':
        restore(json.loads(BACKUP.read_text()))
        BACKUP.unlink()
        print('wake-on-lan: rolled back')
        return
    if action not in ('check', 'apply'):
        raise RuntimeError('invalid action')
    if subprocess.run(['systemctl', 'is-active', '--quiet', 'NetworkManager']).returncode:
        raise SystemExit('wake-on-lan: REFUSED NetworkManager is not running')
    dev, src = route()
    supported, wol = wake_flags(out('ethtool', dev))
    if 'g' not in supported:
        print(f'wake-on-lan: {dev} cannot wake on a magic packet (skipped)')
        return
    name, uuid = profile(dev)
    if not uuid:
        raise SystemExit(f'wake-on-lan: REFUSED no NetworkManager profile on {dev}')
    nid = netplan_id(name, uuid)
    dropin = dropin_text(nid) if nid else None
    pending_conf = not NM_CONF.exists() or NM_CONF.read_text() != NM_CONTENT
    pending_dropin = dropin is not None and (not DROPIN.exists() or DROPIN.read_text() != dropin)
    print(f'wake-on-lan: {dev} profile {name!r} nm={nm_value(uuid) or "none"} live={wol}; '
          f'{"netplan drop-in for " + nid if nid else "NetworkManager default"}', flush=True)
    if not (pending_conf or pending_dropin or 'g' not in wol):
        print(f'wake-on-lan: {dev} verified (unchanged)')
        return
    if pending_dropin:
        validate(nid)
    if action == 'check':
        print('wake-on-lan: would change ' + ', '.join(
            n for n, p in (('nm default', pending_conf), ('netplan drop-in', pending_dropin),
                           ('live wol', 'g' not in wol)) if p))
        return
    state = dict(dev=dev, wol=wol,
                 nm_conf=NM_CONF.read_text() if NM_CONF.exists() else None,
                 dropin=DROPIN.read_text() if DROPIN.exists() else None)
    write(BACKUP, json.dumps(state), 0o600)
    ports = cni_ports()
    try:
        if pending_conf:
            write(NM_CONF, NM_CONTENT, 0o644)
        if pending_dropin:
            write(DROPIN, dropin, 0o600)
        reload_nm(pending_dropin)
        run('ethtool', '-s', dev, 'wol', 'g')
        lost = sorted(p for p in ports - cni_ports()
                      if subprocess.run(['ip', 'link', 'show', p], capture_output=True).returncode == 0)
        if lost:
            raise RuntimeError('veths detached from cni0: ' + ','.join(lost))
        if route() != (dev, src):
            raise RuntimeError(f'default route changed from {dev} {src}')
        if 'g' not in wake_flags(out('ethtool', dev))[1]:
            raise RuntimeError('ethtool did not take wol g')
        if nid and 'magic' not in nm_value(uuid):
            raise RuntimeError(f'profile {name!r} still has wake-on-lan={nm_value(uuid)}')
    except BaseException:
        restore(state)
        raise
    print(f'wake-on-lan: {dev} armed (magic), persists; {len(cni_ports())} cni0 ports kept')


if __name__ == '__main__':
    main(sys.argv[1])
