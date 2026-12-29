#!/usr/bin/env python3
"""wake-cluster: bring the homelab back from the LAN after a power loss.

Runs on an always-on box on the LAN (the Raspberry Pi `pi-relay`). Sends
Wake-on-LAN magic packets and Intel AMT power-on requests to cluster nodes that
are down. Safe to run repeatedly: it only acts on nodes that answer neither the
probe port nor ping, never power-cycles a running machine on its own, and only
asks AMT to power on a machine AMT itself reports as off.

  wake-cluster                    status table (same as `status`)
  wake-cluster wake [NODE...]     wake every down node (or just these); ignores holds
  wake-cluster auto               timer mode: like `wake`, but respects holds and logs
  wake-cluster hold NODE [HOURS]  keep `auto` away from a node you powered off (default 24h)
  wake-cluster unhold NODE
  wake-cluster power NODE on|off|cycle|reset   explicit AMT power action (AMT nodes only)
  wake-cluster log [N]            last N wake events (default 30)
"""
import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import amt as amtlib  # noqa: E402

CONF = Path(os.environ.get('WAKE_RELAY_CONF', '/etc/wake-relay'))
STATE_DIR = Path(os.environ.get('WAKE_RELAY_STATE', '/var/lib/wake-relay'))
AMT_RETRY_S = 600        # don't re-send an AMT power-on to one node more often than this
DEFAULT_HOLD_H = 24


# ---------- pure helpers (unit-tested) ----------

def magic_packet(mac):
    raw = bytes.fromhex(mac.replace(':', '').replace('-', ''))
    if len(raw) != 6:
        raise ValueError(f'bad MAC {mac!r}')
    return b'\xff' * 6 + raw * 16


def classify(probe_ok, ping_ok):
    if probe_ok:
        return 'up'
    return 'booting' if ping_ok else 'down'


def plan(node, status, amt_state, now, state, honour_holds):
    """Return the list of actions for one node: 'wol', 'amt-on', or a skip reason."""
    if status != 'down':
        return []
    name = node['name']
    if honour_holds and state.get('holds', {}).get(name, 0) > now:
        return ['held']
    actions = []
    if node.get('mac'):
        actions.append('wol')
    if node.get('amt') and amt_state in amtlib.OFF_STATES:
        if now - state.get('amt_sent', {}).get(name, 0) >= AMT_RETRY_S:
            actions.append('amt-on')
        else:
            actions.append('amt-wait')
    if not actions:
        actions.append('no-remote-wake')
    return actions


# ---------- I/O ----------

def load_nodes():
    for p in (CONF / 'nodes.json', HERE / 'nodes.json'):
        if p.exists():
            return json.loads(p.read_text())['nodes']
    sys.exit('nodes.json not found')


def load_passwords():
    p = CONF / 'amt.json'
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, PermissionError):
        return {}


def load_state():
    try:
        return json.loads((STATE_DIR / 'state.json').read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / 'state.json.tmp'
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_DIR / 'state.json')


def event(msg):
    line = f'{time.strftime("%Y-%m-%d %H:%M:%S")} {msg}'
    print(line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / 'events.log', 'a') as f:
            f.write(line + '\n')
    except OSError:
        pass


def write_heartbeat(res):
    # Read by health.py (an unprivileged DynamicUser): fresh = the timer works.
    hb = {'at': time.time(), 'up': sum(r['status'] == 'up' for r in res.values()),
          'down': sorted(k for k, r in res.items() if r['status'] == 'down'), 'total': len(res)}
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_DIR / 'heartbeat.json.tmp'
        tmp.write_text(json.dumps(hb))
        tmp.chmod(0o644)
        tmp.replace(STATE_DIR / 'heartbeat.json')
    except OSError:
        pass


def tcp_ok(ip, port, timeout=1.5):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def ping_ok(ip):
    return subprocess.run(['ping', '-c1', '-W1', ip], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def send_wol(mac, broadcast='255.255.255.255'):
    pkt = magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in (9, 7):
            s.sendto(pkt, (broadcast, port))
            s.sendto(pkt, ('192.168.7.255', port))  # 192.168.4.0/22 directed broadcast


def amt_for(node, passwords):
    cfg = node.get('amt')
    if not cfg or cfg['item'] not in passwords:
        return None
    return amtlib.Amt(node['ip'], passwords[cfg['item']], tls=cfg.get('tls', False))


def probe(node, passwords):
    ok = tcp_ok(node['ip'], node['probe'])
    pg = ok or ping_ok(node['ip'])
    amt_state, amt_note = None, ''
    a = amt_for(node, passwords)
    if a:
        try:
            amt_state = a.power_state()
        except Exception as e:  # unreachable AMT is information, not a failure
            amt_note = type(e).__name__
    elif node.get('amt'):
        amt_note = 'no-pw'
    return {'status': classify(ok, pg), 'amt_state': amt_state, 'amt_note': amt_note}


def survey(nodes, passwords):
    with ThreadPoolExecutor(max_workers=len(nodes)) as ex:
        return dict(zip([n['name'] for n in nodes], ex.map(lambda n: probe(n, passwords), nodes)))


def short(name):
    return name.replace('zachd-ubuntu', 'u').replace('u-laptop', 'lap') or name


def print_table(nodes, res):
    print(f'{"node":8} {"state":8} amt')
    for n in nodes:
        r = res[n['name']]
        amt = ''
        if n.get('amt'):
            amt = amtlib.STATE.get(r['amt_state'], str(r['amt_state'])) if r['amt_state'] is not None else r['amt_note']
        mark = {'up': 'up', 'booting': 'boot..', 'down': 'DOWN'}[r['status']]
        print(f'{short(n["name"]):8} {mark:8} {amt}')
    up = sum(r['status'] == 'up' for r in res.values())
    print(f'{up}/{len(nodes)} up')


def do_wake(nodes, targets, honour_holds, verbose=True):
    passwords = load_passwords()
    state = load_state()
    state.setdefault('amt_sent', {})
    chosen = [n for n in nodes if not targets or n['name'] in targets or short(n['name']) in targets]
    res = survey(chosen, passwords)
    now = time.time()
    acted = False
    for n in chosen:
        r = res[n['name']]
        for act in plan(n, r['status'], r['amt_state'], now, state, honour_holds):
            if act == 'wol':
                send_wol(n['mac'])
                event(f'{n["name"]}: down, sent Wake-on-LAN to {n["mac"]}')
                acted = True
            elif act == 'amt-on':
                try:
                    rv = amt_for(n, passwords).request_power('on')
                    event(f'{n["name"]}: AMT reports {amtlib.STATE.get(r["amt_state"])}, power-on -> {rv}')
                    state['amt_sent'][n['name']] = now
                    acted = True
                except Exception as e:
                    event(f'{n["name"]}: AMT power-on failed: {e}')
            elif act == 'held' and verbose:
                print(f'{n["name"]}: held, not waking')
            elif act == 'no-remote-wake' and verbose:
                print(f'{n["name"]}: down and has no WoL/AMT path (needs a button or AC-restore)')
    save_state(state)
    write_heartbeat(res)
    if verbose:
        if not acted:
            print('nothing to wake')
        print()
        print_table(chosen, res)


def need_root():
    if os.geteuid() != 0:
        # sudoers grants the wake-relay group exactly /usr/local/bin/wake-cluster
        os.execvp('sudo', ['sudo', '-n', '/usr/local/bin/wake-cluster', *sys.argv[1:]])


def main(argv):
    nodes = load_nodes()
    cmd = argv[0] if argv else 'status'
    if cmd in ('status', 'wake', 'auto', 'power', 'hold', 'unhold'):
        need_root()  # AMT passwords and state are root-only
    if cmd == 'status':
        print_table(nodes, survey(nodes, load_passwords()))
    elif cmd == 'wake':
        do_wake(nodes, set(argv[1:]), honour_holds=False)
    elif cmd == 'auto':
        do_wake(nodes, set(), honour_holds=True, verbose=False)
    elif cmd in ('hold', 'unhold'):
        name = argv[1]
        if name not in [n['name'] for n in nodes]:
            sys.exit(f'unknown node {name}')
        state = load_state()
        holds = state.setdefault('holds', {})
        if cmd == 'hold':
            hours = float(argv[2]) if len(argv) > 2 else DEFAULT_HOLD_H
            holds[name] = time.time() + hours * 3600
            event(f'{name}: held for {hours:g}h')
        else:
            holds.pop(name, None)
            event(f'{name}: hold released')
        save_state(state)
    elif cmd == 'power':
        name, action = argv[1], argv[2]
        node = next((n for n in nodes if n['name'] == name or short(n['name']) == name), None)
        a = node and amt_for(node, load_passwords())
        if not a:
            sys.exit(f'{name}: no AMT configured')
        rv = a.request_power(action)
        event(f'{node["name"]}: manual AMT {action} -> {rv}')
    elif cmd == 'log':
        n = int(argv[1]) if len(argv) > 1 else 30
        try:
            print(''.join((STATE_DIR / 'events.log').read_text().splitlines(True)[-n:]), end='')
        except FileNotFoundError:
            print('no events yet')
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
