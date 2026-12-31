"""Single-host hardening transaction. Sent to onnode as Python source."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SYSCTL = Path('/etc/sysctl.d/99-z-k3s-security.conf')
DUMPS = Path('/etc/systemd/coredump.conf.d/90-k3s-no-host-coredumps.conf')
CONFIG = Path('/etc/rancher/k3s/config.yaml')
PROC = Path('/proc/sys')
BACKUP = Path('/run/k3s-hardening-172.json')
# July 2026's buildkit workaround set the userns restriction to 0 here on every
# node. buildkit has had its own AppArmor profile since 2026-10-21 and the
# baseline now sets 1 (99-z sorts after 60-, so it wins either way), but a file
# that says 0 is a trap for whoever reads it next. Removed on apply, restored
# on rollback.
SUPERSEDED = (Path('/etc/sysctl.d/60-buildkit-userns.conf'),)
DUMP_POLICY = '[Coredump]\nStorage=none\nProcessSizeMax=0\n'


def run(*args):
    subprocess.run(args, check=True)


def service(flag):
    return subprocess.run(['systemctl', flag, '--quiet', 'apport.service'],
                          stderr=subprocess.DEVNULL).returncode == 0


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        f.write(text)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def settings(policy):
    result = {}
    for line in policy.splitlines():
        key, value = line.split('=', 1)
        paths = list(PROC.glob(key.replace('.', '/')))
        if not paths:
            raise RuntimeError('missing kernel setting ' + key)
        for path in paths:
            result[path] = value
    return result


def restore(state):
    for path in (SYSCTL, DUMPS, *SUPERSEDED):
        original = state['files'][str(path)]
        if original is None:
            path.unlink(missing_ok=True)
        else:
            write(path, *original)
    if state['mode'] is not None:
        CONFIG.chmod(state['mode'])
    if state['enabled']:
        run('systemctl', 'enable', 'apport.service')
    if state['active']:
        run('systemctl', 'start', 'apport.service')
    for name, value in state['values'].items():
        path = Path(name)
        if path.exists() and path.read_text().strip() != value:
            path.write_text(value + '\n')


def main(action, policy):
    if action == 'rollback':
        restore(json.loads(BACKUP.read_text()))
        BACKUP.unlink()
        return
    files = {SYSCTL: policy, DUMPS: DUMP_POLICY}
    for path in (*files, *SUPERSEDED, CONFIG):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise RuntimeError(f'Unexpected file type: {path}')
    expected = settings(policy)
    current = {str(p): p.read_text().strip() for p in expected}
    for p, v in expected.items():
        # Never weaken a permanent BPF disable or a stricter ptrace scope.
        if (p.name == 'unprivileged_bpf_disabled' and current[str(p)] == '1') or (
                p.name == 'ptrace_scope' and int(current[str(p)]) > int(v)):
            raise RuntimeError(f'Stronger existing protection: {p}')
    changed = [p for p, v in expected.items() if current[str(p)] != v]
    pending = [p for p, v in files.items() if not p.exists() or p.read_text() != v]
    stale = [p for p in SUPERSEDED if p.exists()]
    mode = CONFIG.stat().st_mode & 0o777 if CONFIG.exists() else None
    active, enabled = service('is-active'), service('is-enabled')
    print(f'{len(changed)} kernel changes, {len(pending)} drop-ins, {len(stale)} superseded, '
          f'k3s mode={oct(mode) if mode is not None else "absent"}, '
          f'apport active={active} enabled={enabled}', flush=True)
    if not (changed or pending or stale or mode not in (None, 0o600) or active or enabled):
        print('baseline verified')
        return
    if action == 'check':
        return
    if action != 'apply':
        raise RuntimeError('invalid action')
    if active:
        limit = PROC / 'kernel/core_pipe_limit'
        current[str(limit)] = limit.read_text().strip()
    state = dict(mode=mode, active=active, enabled=enabled, values=current,
                 files={str(p): [p.read_text(), p.stat().st_mode & 0o777]
                        if p.exists() else None for p in (*files, *SUPERSEDED)})
    write(BACKUP, json.dumps(state), 0o600)
    try:
        if enabled:
            run('systemctl', 'disable', 'apport.service')
        if active:
            run('systemctl', 'stop', 'apport.service')
        for path in pending:
            write(path, files[path])
        for path in stale:
            path.unlink()
        if mode is not None:
            CONFIG.chmod(0o600)
        run('/usr/lib/systemd/systemd-sysctl', str(SYSCTL))
        for path, value in settings(policy).items():
            if path.read_text().strip() != value:
                raise RuntimeError(f'verification failed for {path}')
        if service('is-active') or service('is-enabled'):
            raise RuntimeError('Apport still configured')
        if mode is not None and CONFIG.stat().st_mode & 0o777 != 0o600:
            raise RuntimeError('k3s mode verification failed')
        subprocess.run(['getent', 'hosts', 'github.com'], check=True, stdout=subprocess.DEVNULL, timeout=15)
        run('systemctl', 'is-active', '--quiet', 'k3s', 'k3s-agent')
    except BaseException:
        restore(state)
        raise
    print('baseline verified')


if __name__ == '__main__':
    main(sys.argv[1], sys.stdin.read())
