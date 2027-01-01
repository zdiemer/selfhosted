"""TrueNAS pool, disk and alert metrics for health-exporter (#479).

Polls the NAS every NAS_INTERVAL seconds (default 300) on a background thread
and serves the last result, so Alloy's one-minute scrape never logs in. TrueNAS
rate-limits logins per client address, and every poll is one login.

The transport is infra/truenas/nas itself, shipped next to this file as nas.py
through a chart symlink, so the exporter and the CLI share one client and one
pinned API version. The key is the nas-readonly one (READONLY_ADMIN): the NAS
refuses any write from it.

A member disk is counted per vdev rather than exported as its own alerting
series: when a disk is pulled, TrueNAS drops its device name from the topology,
so a per-disk series would rename itself at exactly the moment it matters.
"""
import importlib.machinery
import importlib.util
import os
import threading
import time
from pathlib import Path

LEVELS = ('INFO', 'NOTICE', 'WARNING', 'ERROR', 'CRITICAL', 'ALERT', 'EMERGENCY')
# Vdev kinds whose members carry data. A spare sits AVAIL until it is used, and
# losing a cache device costs speed, not data.
DATA_KINDS = ('data', 'special', 'dedup', 'log')
SPARE_OK = ('AVAIL', 'INUSE', 'ONLINE')


def label(value):
    return str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ')


def leaves(vdev):
    """The disks under a vdev. A single-disk (stripe) vdev is its own leaf."""
    return vdev.get('children') or [vdev]


def pool_metrics(pools, datasets, alerts):
    """Prometheus lines for pool.query, the pools' root datasets, and alert.list."""
    lines = []
    roots = {d['id']: d for d in datasets}
    for p in pools:
        pool = label(p['name'])
        lines.append(f'home_nas_pool_online{{pool="{pool}"}} {int(p.get("status") == "ONLINE")}')
        lines.append(f'home_nas_pool_healthy{{pool="{pool}"}} {int(bool(p.get("healthy")))}')
        for key in ('size', 'allocated'):
            if isinstance(p.get(key), (int, float)):
                lines.append(f'home_nas_pool_{key}_bytes{{pool="{pool}"}} {p[key]}')
        root = roots.get(p['name'])
        if root:
            for key in ('used', 'available'):
                v = root.get(key)
                v = v.get('parsed') if isinstance(v, dict) else v
                if isinstance(v, (int, float)):
                    lines.append(f'home_nas_dataset_{key}_bytes{{pool="{pool}"}} {v}')
        for kind, vdevs in sorted((p.get('topology') or {}).items()):
            for i, vdev in enumerate(vdevs or []):
                vname = label(vdev.get('name') or f'{kind}-{i}')
                members = leaves(vdev)
                ok = SPARE_OK if kind == 'spare' else ('ONLINE',)
                online = sum(1 for d in members if d.get('status') in ok)
                tags = f'pool="{pool}",kind="{label(kind)}",vdev="{vname}"'
                lines.append(f'home_nas_vdev_disks{{{tags}}} {len(members)}')
                lines.append(f'home_nas_vdev_disks_online{{{tags}}} {online}')
                for d in members:
                    stats = d.get('stats') or {}
                    disk = label(d.get('disk') or d.get('name') or 'unknown')
                    for err in ('read', 'write', 'checksum'):
                        n = stats.get(f'{err}_errors')
                        if isinstance(n, (int, float)):
                            lines.append(f'home_nas_disk_errors{{{tags},disk="{disk}",type="{err}"}} {n}')
    counts = dict.fromkeys(LEVELS, 0)
    for a in alerts:
        if not a.get('dismissed') and a.get('level') in counts:
            counts[a['level']] += 1
    lines += [f'home_nas_alerts{{level="{lvl}"}} {n}' for lvl, n in counts.items()]
    return lines


def load_nas(path):
    loader = importlib.machinery.SourceFileLoader('nas', str(path))
    spec = importlib.util.spec_from_loader('nas', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Collector:
    def __init__(self, interval=None, nas_path=None):
        self.interval = int(interval or os.environ.get('NAS_INTERVAL', '300'))
        self.nas_path = nas_path or Path(__file__).with_name('nas.py')
        self.lock = threading.Lock()
        self.lines = []
        self.success = 0
        self.last_success = 0

    def poll(self):
        nas = load_nas(self.nas_path)
        import ssl
        ctx = ssl.create_default_context(cafile=nas.find_ca())
        ws = nas.WebSocket.connect(nas.HOST, f'/api/{nas.API_VERSION}', ctx)
        try:
            client = nas.Client(ws)
            client.login(os.environ['NAS_USERNAME'], os.environ['NAS_API_KEY'])
            pools = client.call('pool.query')
            names = [p['name'] for p in pools]
            datasets = client.call('pool.dataset.query', [[['id', 'in', names]],
                                                          {'select': ['id', 'used', 'available']}])
            alerts = client.call('alert.list')
        finally:
            ws.close()
        return pool_metrics(pools, datasets, alerts)

    def run_once(self):
        try:
            lines = self.poll()
        except Exception as e:  # a poll failure is a metric, never a crash
            # The message names the failure (rate limit, refused key, timeout),
            # never a credential: nas.py's errors carry neither key nor username.
            print(f'nas poll failed: {type(e).__name__}: {e}', flush=True)
            with self.lock:
                self.success = 0
            return
        with self.lock:
            self.lines, self.success, self.last_success = lines, 1, time.time()

    def loop(self):
        while True:
            self.run_once()
            time.sleep(self.interval)

    def start(self):
        threading.Thread(target=self.loop, daemon=True, name='nas').start()

    def metrics(self):
        with self.lock:
            # Stale pool lines are kept after a failed poll, so a dashboard keeps
            # its last value; the alerts use last_success to tell stale from live.
            return self.lines + [f'home_nas_collection_success {self.success}',
                                 f'home_nas_last_success_timestamp_seconds {self.last_success}']
