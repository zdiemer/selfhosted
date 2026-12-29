#!/usr/bin/env python3
"""Read-only health endpoint for the wake relay, probed by infra/cluster-status.

GET /healthz -> 200 when the last wake round (heartbeat written by
`wake-cluster` at /var/lib/wake-relay/heartbeat.json) is recent, or the Pi has
only just booted; 503 otherwise. Holds no secrets; runs as a DynamicUser.
"""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get('WAKE_RELAY_HEALTH_PORT', '8091'))
HEARTBEAT = os.environ.get('WAKE_RELAY_HEARTBEAT', '/var/lib/wake-relay/heartbeat.json')
MAX_AGE_S = 600       # the timer fires every 3 min; 10 min of silence means it is stuck
GRACE_S = 300         # right after boot, before the first round, report healthy


def evaluate(uptime_s, hb, now):
    """Pure decision, unit-tested: returns (healthy, reason)."""
    if hb is None:
        if uptime_s < GRACE_S:
            return True, 'booting, no round yet'
        return False, 'no heartbeat: wake-relay.timer is not running'
    age = now - float(hb.get('at', 0))
    if age > uptime_s:  # written before this boot: no round yet since power-on
        if uptime_s < GRACE_S:
            return True, 'booting, no round yet'
        return False, f'no round since boot {int(uptime_s)}s ago'
    if age > MAX_AGE_S:
        return False, f'last round {int(age)}s ago'
    down = hb.get('down') or []
    return True, f'last round {int(age)}s ago; {hb.get("up")}/{hb.get("total")} nodes up' + (f'; down: {", ".join(down)}' if down else '')


def snapshot():
    with open('/proc/uptime') as f:
        uptime = float(f.read().split()[0])
    try:
        with open(HEARTBEAT) as f:
            hb = json.load(f)
    except (FileNotFoundError, ValueError):
        hb = None
    ok, reason = evaluate(uptime, hb, time.time())
    return ok, {'ok': ok, 'reason': reason, 'uptimeSeconds': int(uptime), 'host': os.uname().nodename}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split('?')[0] != '/healthz':
            self.send_error(404)
            return
        try:
            ok, body = snapshot()
        except Exception as e:
            ok, body = False, {'ok': False, 'reason': type(e).__name__}
        data = json.dumps(body).encode()
        self.send_response(200 if ok else 503)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass  # one probe a minute; nothing worth journaling


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()
