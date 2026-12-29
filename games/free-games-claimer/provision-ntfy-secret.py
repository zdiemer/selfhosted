#!/usr/bin/env python3
"""Copy ntfy's write-only `alerts` publisher password into the games namespace.

The CronJob's failure pushes need the publisher credential, and a secretKeyRef
cannot cross namespaces. infra/ntfy already seeds the authoritative row into
the cluster from op://homelab/infra-ntfy on every ntfy start, so this copies
that row rather than adding a second vault copy that would drift on rotation.
Same arrangement as dev/agent-workspace/scripts/provision-ntfy-secret.py.

upgrade.sh runs it on every deploy, so a rotation reaches this Secret on the
next upgrade. The password is never decoded, printed, or written to disk.
"""

import json
import os
import subprocess

SOURCE_NAMESPACE = "infra"
SOURCE_SECRET = "ntfy-seed"
SOURCE_KEY = "pw-alerts"
TARGET_NAMESPACE = os.environ.get("NAMESPACE", "games")
TARGET_SECRET = "free-games-claimer-ntfy"

source = json.loads(subprocess.check_output(
    ["kubectl", "-n", SOURCE_NAMESPACE, "get", "secret", SOURCE_SECRET, "-o", "json"]))
password = source["data"].get(SOURCE_KEY)
if not password:
    raise SystemExit(
        f"{SOURCE_NAMESPACE}/{SOURCE_SECRET} has no {SOURCE_KEY}: the ntfy "
        "release has no `alerts` user. See infra/ntfy/values.local.yaml.example.")

secret = {
    "apiVersion": "v1",
    "kind": "Secret",
    "metadata": {"name": TARGET_SECRET, "namespace": TARGET_NAMESPACE},
    "type": "Opaque",
    "data": {"NTFY_PASSWORD": password},
}
subprocess.run(
    ["kubectl", "apply", "--server-side", f"--field-manager={TARGET_SECRET}", "-f", "-"],
    input=json.dumps(secret).encode(), check=True)
