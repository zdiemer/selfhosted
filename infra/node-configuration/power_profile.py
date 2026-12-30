"""Install, verify or remove a node's CPU power profile. Runs on the host as root.

apply.py sends this file's source with one JSON argument: the node's profile from
POWER_PROFILES, or null when the node has none. A profile is persisted as a
oneshot systemd unit, so it re-applies on every boot:

  /usr/local/sbin/selfhosted-power-profile       writes RAPL limits, governor, EPP, boost
  /etc/systemd/system/selfhosted-power-profile.service

Keys: pl1_w / pl2_w (Intel RAPL package limits, W), governor, epp, boost (bool:
cpufreq/boost on AMD and acpi-cpufreq, the inverse of intel_pstate/no_turbo on
Intel), and thermald ('off').

The unit runs after cpufrequtils/loadcpufreq (Ubuntu's cpufrequtils init script
sets the governor from /etc/default/cpufrequtils at boot, and would otherwise win)
and before thermald. thermald with no config file uses PL1 as one of its cooling
devices and moves it anywhere up to the CPU's TDP as the temperature allows, so it
overrides any cap we set: on zachd-ubuntu-2 a 45 W PL1 crept to 100 W, and after
a thermald restart to 61-65 W, within half an hour. A profile that sets RAPL
limits should therefore also set thermald='off'; that disables and stops thermald
(the CPU's own PROCHOT throttling at Tjmax still protects it) and leaves a marker
so removing the profile, or dropping the key, re-enables it. Without the key a
running thermald is restarted after applying, which is enough for a governor-only
profile.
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
MARKER = Path('/var/lib/selfhosted-power-profile/thermald-disabled')
THERMALD = 'thermald.service'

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
    if 'boost' in profile:
        on = 1 if profile['boost'] else 0
        lines.append('if [ -e %s/cpufreq/boost ]; then echo %d > %s/cpufreq/boost; '
                     'else echo %d > %s/intel_pstate/no_turbo; fi' % (cpus, on, cpus, 1 - on, cpus))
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
    if (cpus / 'cpufreq/boost').exists():
        state['boost'] = read(cpus / 'cpufreq/boost') == '1'
    elif (cpus / 'intel_pstate/no_turbo').exists():
        state['boost'] = read(cpus / 'intel_pstate/no_turbo') == '0'
    return state


def systemctl(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode


def write(path, text, mode):
    if not path.exists() or path.read_text() != text:
        path.write_text(text)
    path.chmod(mode)


def thermald_active():
    return systemctl('is-active', '--quiet', THERMALD, check=False) == 0


def thermald_off():
    if systemctl('cat', THERMALD, check=False) != 0:
        return  # not installed
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.write_text('disabled by selfhosted/infra/node-configuration power_profile.py\n')
    systemctl('disable', '--now', THERMALD)


def thermald_restore():
    if MARKER.exists():
        systemctl('enable', '--now', THERMALD)
        MARKER.unlink()


def install(profile):
    if profile.get('thermald') not in (None, 'off'):
        return 'power profile: FAILED, thermald must be absent or "off", got %r' % profile['thermald']
    write(SCRIPT, script_text(profile), 0o755)
    write(UNIT, UNIT_TEXT % SCRIPT, 0o644)
    systemctl('daemon-reload')
    systemctl('enable', NAME)
    if profile.get('thermald') == 'off':
        thermald_off()  # before applying, so it can't move PL1 afterwards
    else:
        thermald_restore()
    systemctl('restart', NAME)  # apply now, not just at the next boot
    if profile.get('thermald') != 'off' and thermald_active():
        systemctl('restart', THERMALD)  # re-read the new limits (see docstring)
    state = current()
    want = {k: v for k, v in profile.items() if k != 'thermald'}
    wrong = {k: (state.get(k), v) for k, v in want.items() if state.get(k) != v}
    if profile.get('thermald') == 'off' and thermald_active():
        wrong['thermald'] = ('active', 'off')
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
    thermald_restore()
    return 'power profile: removed (firmware defaults return at next boot)'


def main(argv):
    profile = json.loads(argv[1]) if len(argv) > 1 else None
    print(install(profile) if profile else remove())


if __name__ == '__main__':
    main(sys.argv)
