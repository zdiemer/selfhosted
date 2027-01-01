"""Print the node's kernel, k3s and Tailscale versions as JSON (read-only)."""
import glob
import json
import os
import re
import subprocess


def run(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def vkey(name):
    return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', name)]


kernels = sorted((os.path.basename(p)[len('vmlinuz-'):] for p in glob.glob('/boot/vmlinuz-*')), key=vkey)
grub_default = ''
try:
    for line in open('/etc/default/grub'):
        if line.startswith('GRUB_DEFAULT='):
            grub_default = line.split('=', 1)[1].strip().strip('"\'')
except OSError:
    pass
k3s = run('k3s', '--version').split()
daemon = re.search(r'^Daemon: (\S+)', run('tailscale', 'version', '--daemon'), re.M)
print(json.dumps({
    'running': os.uname().release,
    'installed': kernels,
    'next': kernels[-1] if kernels else '',
    'grub_default': grub_default,
    'k3s_binary': k3s[2] if len(k3s) > 2 else '',
    'tailscale_daemon': daemon.group(1).split('-t')[0] if daemon else '',
    'tailscale_package': run('dpkg-query', '-W', '-f=${Version}', 'tailscale').strip(),
}))
