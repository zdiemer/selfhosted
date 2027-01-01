#!/usr/bin/env python3
"""Host changes that need their own health gate or rollback (#386, #397).

Everything else this script used to apply (sysctls, Tailscale DNS, resolv.conf,
NetworkManager, the power profile, the k3s drop-in, exit-node routes, earlyoom,
and the memory-tier and CI-runner labels) is the Ansible inventory's now:
ansible/apply.sh <node>. What stays here is the three changes that can cut a
node off and so need more than an apply:

  --node-ip      the K3s node-ip pin (#391). --apply writes it and restarts k3s
                 under `onnode --unit` with a healthz/readyz gate and
                 auto-revert; it refuses an etcd member unless every server is
                 Ready, then waits for InternalIPs to converge and restarts once
                 more. --restart is that second restart alone.
  --hardening    harden.py: the security sysctls and Apport, with a /run
                 snapshot, post-apply verification and auto-restore.
  --wake-on-lan  wake_on_lan.py: the NetworkManager default and netplan drop-in,
                 validated, with auto-restore if cni0 or the default route moves.

Each checks by default; --apply changes exactly one --node; --rollback undoes
the last change from its /run snapshot (so only until that node reboots).
"""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import time

# Per-node desired state lives in the Ansible inventory (#386).
INVENTORY = Path(__file__).resolve().parents[2] / 'ansible/inventory'


def inventory():
    """{node: merged vars} from group_vars/all.yml overlaid with each host_vars file."""
    import yaml
    defaults = yaml.safe_load((INVENTORY / 'group_vars/all.yml').read_text()) or {}
    hosts = {}
    for path in sorted((INVENTORY / 'host_vars').glob('*.yml')):
        hosts[path.stem] = {**defaults, **(yaml.safe_load(path.read_text()) or {})}
    return defaults, hosts


DEFAULTS, HOSTS = inventory()

# K3s node-ip pins (#391), written by `--node-ip` to
# /etc/rancher/k3s/config.yaml.d/20-node-ip.yaml. Every node gets its IPv4
# InternalIP; host_vars `node_ip_v6` adds a stable EUI-64 IPv6 address, never
# a rotating SLAAC privacy address.
NODE_IP_V6 = {name: v['node_ip_v6'] for name, v in HOSTS.items() if v.get('node_ip_v6')}
NODE_IP_SOURCE = (Path(__file__).resolve().parent / 'node_ip.py').read_text()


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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--hardening', action='store_true', help='the host security baseline (harden.py)')
    mode.add_argument('--wake-on-lan', action='store_true', help='Wake-on-LAN on the default-route interface')
    mode.add_argument('--node-ip', action='store_true', help='the K3s node-ip pin (#391); --apply restarts k3s')
    parser.add_argument('--apply', action='store_true', help='change the one --node')
    parser.add_argument('--node', action='append', help='limit to these nodes (repeatable); default all')
    parser.add_argument('--restart', action='store_true',
                        help='with --node-ip: one plain k3s restart on a node whose pin is in place')
    parser.add_argument('--rollback', action='store_true', help='undo the last change on the one --node, before reboot')
    args = parser.parse_args()
    if args.rollback and args.apply:
        parser.error('--rollback and --apply are separate runs')
    if (args.apply or args.rollback or args.restart) and len(args.node or []) != 1:
        parser.error('select exactly one --node for a host change')
    if args.restart and not args.node_ip or args.restart and (args.apply or args.rollback):
        parser.error('--restart takes --node-ip and exactly one --node')
    nodes = json.loads(subprocess.check_output(['kubectl', 'get', 'nodes', '-o', 'json']))['items']
    if args.node:
        nodes = [n for n in nodes if n['metadata']['name'] in args.node]
        missing = set(args.node) - {n['metadata']['name'] for n in nodes}
        if missing:
            raise SystemExit('unknown node(s): ' + ', '.join(sorted(missing)))
    if args.node_ip:
        action = ('restart' if args.restart else 'rollback' if args.rollback
                  else 'apply' if args.apply else 'check')
        for node in nodes:
            print(node['metadata']['name'], 'node-ip', action, flush=True)
            node_ip_change(node, action)
        return
    here = Path(__file__).resolve().parent
    policy = (here / '99-z-k3s-security.conf').read_text() if args.hardening else ''
    source = (here / ('harden.py' if args.hardening else 'wake_on_lan.py')).read_text()
    action = 'rollback' if args.rollback else 'apply' if args.apply else 'check'
    for node in nodes:
        name = node['metadata']['name']
        print(name, action, flush=True)
        subprocess.run(['onnode', name, '--via', 'pod', '-f', '-', '--',
                        'python3', '-c', source, action], input=policy, text=True, check=True)


if __name__ == '__main__':
    main()
