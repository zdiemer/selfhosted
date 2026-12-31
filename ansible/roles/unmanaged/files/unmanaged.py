"""List config files nothing declares: not from a package, not written by a
role, not owned by another selfhosted tool. One path per line.

argv[1] is a JSON list of known paths. Directories scanned are the ones
hand edits have turned up in (#386).
"""
import glob
import json
import os
import subprocess
import sys

known = set(json.loads(sys.argv[1]))
patterns = [
    '/etc/sysctl.d/*',
    '/etc/modules-load.d/*',
    '/etc/modprobe.d/*',
    '/etc/NetworkManager/conf.d/*',
    '/etc/apt/apt.conf.d/*',
    '/etc/apt/preferences.d/*',
    '/etc/security/limits.d/*',
    '/etc/systemd/*.conf.d/*',
    '/etc/systemd/system/*.d/*.conf',
    '/etc/systemd/system/*.service',
    '/etc/systemd/system/*.timer',
    '/etc/systemd/system/*.swap',
    '/etc/rancher/k3s/config.yaml.d/*',
    '/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/*',
    '/usr/local/bin/*',
    '/usr/local/sbin/*',
]
found = sorted({p for pat in patterns for p in glob.glob(pat)
                if os.path.isfile(p) and not os.path.islink(p) and p not in known})
owned = set()
if found:
    r = subprocess.run(['dpkg-query', '-S', *found], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        owned.update(x.strip() for x in line.split(':', 1)[1].split(','))
for p in found:
    if p not in owned:
        print(p)
