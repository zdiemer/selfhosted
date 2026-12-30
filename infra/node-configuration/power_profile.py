"""Install, verify or remove a node's CPU power profile. Runs on the host as root.

apply.py sends this file's source with one JSON argument: the node's profile from
POWER_PROFILES, or null when the node has none. A profile is persisted as a
oneshot systemd unit, so it re-applies on every boot:

  /usr/local/sbin/selfhosted-power-profile       writes RAPL limits, governor, EPP
  /etc/systemd/system/selfhosted-power-profile.service

The unit runs after cpufrequtils/loadcpufreq (Ubuntu's cpufrequtils init script
sets the governor from /etc/default/cpufrequtils at boot, and would otherwise win)
and before thermald (which takes the RAPL limits it finds at start as its ceiling,
and later raises PL1 back toward that ceiling as the CPU cools). Applying a profile
on a running node therefore also restarts thermald, or it would undo the cap: on
zachd-ubuntu-2 PL1 crept from 45 W back to 100 W within half an hour.
With null, an installed unit is disabled and removed; the live values stay until
the next boot, when firmware defaults return.
"""
import json
from pathlib import Path
import subprocess
import sys

SCRIPT = Path('/usr/local/sbin/selfhosted-power-profile')
UNIT = Path('/etc/systemd/system/selfhosted-power-profile.service')
RAPL = Path('/sys/class/powercap/intel-rapl:0')
CPUS = Path('/sys/devices/system/cpu')
NAME = UNIT.name

UNIT_TEXT = """# Managed by selfhosted/infra/node-configuration (power_profile.py)
[Unit]
Description=selfhosted CPU power profile (RAPL limits, governor, EPP)
After=cpufrequtils.service loadcpufreq.service
Before=thermald.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=%s

[Install]
WantedBy=multi-user.target
"""


def script_text(profile, rapl=None, cpus=None):
    rapl, cpus = rapl or RAPL, cpus or CPUS
    lines = ['#!/bin/sh', '# Managed by selfhosted/infra/node-configuration (power_profile.py)', 'set -e']
    if 'pl1_w' in profile:
        lines.append('echo %d > %s/constraint_0_power_limit_uw' % (profile['pl1_w'] * 1000000, rapl))
    if 'pl2_w' in profile:
        lines.append('echo %d > %s/constraint_1_power_limit_uw' % (profile['pl2_w'] * 1000000, rapl))
    if 'governor' in profile or 'epp' in profile:
        lines.append('for c in %s/cpu[0-9]*/cpufreq; do' % cpus)
        if 'governor' in profile:
            lines.append('  echo %s > "$c/scaling_governor"' % profile['governor'])
        if 'epp' in profile:
            # EPP is only writable under a dynamic governor; set it after the governor.
            lines.append('  echo %s > "$c/energy_performance_preference"' % profile['epp'])
        lines.append('done')
    return '\n'.join(lines) + '\n'


def current(rapl=None, cpus=None):
    rapl, cpus = rapl or RAPL, cpus or CPUS
    read = lambda p: p.read_text().strip() if p.exists() else None
    state = {}
    for key, n in (('pl1_w', 0), ('pl2_w', 1)):
        v = read(rapl / ('constraint_%d_power_limit_uw' % n))
        if v is not None:
            state[key] = int(v) // 1000000
    freq = sorted(cpus.glob('cpu[0-9]*/cpufreq'))
    for key, leaf in (('governor', 'scaling_governor'), ('epp', 'energy_performance_preference')):
        values = {read(c / leaf) for c in freq}
        state[key] = values.pop() if len(values) == 1 else sorted(v or '-' for v in values)
    return state


def systemctl(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode


def write(path, text, mode):
    if not path.exists() or path.read_text() != text:
        path.write_text(text)
    path.chmod(mode)


def install(profile):
    write(SCRIPT, script_text(profile), 0o755)
    write(UNIT, UNIT_TEXT % SCRIPT, 0o644)
    systemctl('daemon-reload')
    systemctl('enable', NAME)
    systemctl('restart', NAME)  # apply now, not just at the next boot
    if systemctl('is-active', '--quiet', 'thermald.service', check=False) == 0:
        systemctl('restart', 'thermald.service')  # re-read the new ceiling (see docstring)
    state = current()
    wrong = {k: (state.get(k), v) for k, v in profile.items() if state.get(k) != v}
    if wrong:
        return 'power profile: FAILED, live values differ: %s' % wrong
    return 'power profile: ' + ' '.join('%s=%s' % kv for kv in sorted(profile.items())) + ' (persisted)'


def remove():
    if not UNIT.exists() and not SCRIPT.exists():
        return 'power profile: none'
    subprocess.run(['systemctl', 'disable', NAME], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for path in (UNIT, SCRIPT):
        if path.exists():
            path.unlink()
    systemctl('daemon-reload')
    return 'power profile: removed (firmware defaults return at next boot)'


def main(argv):
    profile = json.loads(argv[1]) if len(argv) > 1 else None
    print(install(profile) if profile else remove())


if __name__ == '__main__':
    main(sys.argv)
