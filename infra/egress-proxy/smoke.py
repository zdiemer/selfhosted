"""Check the preferred lane of each client without embedding credentials in Pods."""
import json
import subprocess
import sys

import yaml


def check(namespace, client):
    def kubectl(*args, **kwargs):
        return subprocess.check_output(['kubectl', '-n', namespace, *args], **kwargs)

    script = """
set -eu
# Let the pod selector propagate before asserting denial status codes.
curl --silent --show-error --retry 4 --retry-all-errors --retry-delay 2 --max-time 15 \
    --proxy "$PROXY" --fail --output /dev/null https://api.ipify.org
denied=$(curl -s --max-time 15 --proxy "$PROXY" --output /dev/null -w '%{http_connect}' https://example.org || :)
anonymous=$(curl -s --max-time 15 --proxy "http://${PROXY##*@}" --output /dev/null -w '%{http_connect}' https://api.ipify.org || :)
echo "authenticated OK, unlisted=$denied, anonymous=$anonymous"
test "$denied" = 403 && test "$anonymous" = 407
"""
    pod = {
        'apiVersion': 'v1', 'kind': 'Pod',
        'metadata': {'generateName': 'egress-smoke-', 'labels': {'egress.zachd/proxied': 'true'}},
        'spec': {'automountServiceAccountToken': False, 'restartPolicy': 'Never',
                 'activeDeadlineSeconds': 150, 'containers': [{
                     'name': 'check', 'image': 'curlimages/curl:8.11.1',
                     'securityContext': {'allowPrivilegeEscalation': False, 'runAsNonRoot': True,
                                         'runAsUser': 100, 'capabilities': {'drop': ['ALL']},
                                         'seccompProfile': {'type': 'RuntimeDefault'}},
                     'env': [{'name': 'PROXY', 'valueFrom': {'secretKeyRef': {
                         'name': 'egress-proxy-client', 'key': 'url'}}}],
                     'command': ['sh', '-c', script]}]}}
    name = kubectl('create', '-f', '-', '-o', 'name', input=json.dumps(pod).encode()).decode().strip()
    try:
        # Short tests can go straight from ContainerCreating to Completed.
        kubectl('wait', '--for=jsonpath={.status.containerStatuses[0].state.terminated.reason}',
                name, '--timeout=165s')
        logs = kubectl('logs', name)
        print(client, logs.decode().strip())
        kubectl('wait', '--for=jsonpath={.status.phase}=Succeeded', name, '--timeout=15s')
    finally:
        kubectl('delete', name, '--wait=false', '--ignore-not-found')


if __name__ == '__main__':
    for client in yaml.safe_load(open(sys.argv[1]))['clients']:
        check(client['namespace'], client['name'])
