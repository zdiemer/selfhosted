"""Print what differs between the live CPU power state and a profile (one line each).

Same reads as power_profile.current(), plus thermald. Empty output = matches.
"""
import json
import subprocess
import sys
from pathlib import Path

profile = json.loads(sys.argv[1])
rapl, cpus = Path('/sys/class/powercap/intel-rapl:0'), Path('/sys/devices/system/cpu')


def read(p):
    return p.read_text().strip() if p.exists() else None


live = {}
for key, n in (('pl1_w', 0), ('pl2_w', 1)):
    v = read(rapl / ('constraint_%d_power_limit_uw' % n))
    if v is not None:
        live[key] = int(v) // 1000000
freq = sorted(cpus.glob('cpu[0-9]*/cpufreq'))
for key, leaf in (('governor', 'scaling_governor'), ('epp', 'energy_performance_preference')):
    values = {read(c / leaf) for c in freq}
    live[key] = values.pop() if len(values) == 1 else sorted(v or '-' for v in values)
if (cpus / 'cpufreq/boost').exists():
    live['boost'] = read(cpus / 'cpufreq/boost') == '1'
elif (cpus / 'intel_pstate/no_turbo').exists():
    live['boost'] = read(cpus / 'intel_pstate/no_turbo') == '0'
thermald = subprocess.run(['systemctl', 'is-active', '--quiet', 'thermald']).returncode == 0
marker = Path('/var/lib/selfhosted-power-profile/thermald-disabled').exists()

for key, want in sorted(profile.items()):
    if key == 'thermald':
        if want == 'off' and thermald:
            print('thermald: active, profile says off')
    elif live.get(key) != want:
        print('%s: live %r, profile %r' % (key, live.get(key), want))
if profile.get('thermald') != 'off' and marker:
    print('thermald: disabled by an earlier profile (marker present), profile no longer says off')
