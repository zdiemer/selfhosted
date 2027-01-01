"""Run Ansible on a k3s node's host through onnode's helper pod (#386, #395).

The pod is dev/onnode's: kube-system/onnode-<node>, privileged, hostPID, and
started by `onnode <node> true` (site.yml's first play). Every command,
including file transfers, is wrapped in `nsenter -t 1` into PID 1's
namespaces, so modules, temp files and the Python interpreter are the host's.
Nothing runs in the pod's own filesystem.

This needs no SSH and no human, and it works only on a joined, Ready node.
Bootstrap (#397) needs the tailnet SSH transport in #394.
"""
import time

from ansible.utils.display import Display
from ansible_collections.kubernetes.core.plugins.connection.kubectl import Connection as Kubectl

display = Display()

DOCUMENTATION = r"""
name: nodehost
short_description: Run on a k3s node's host through onnode's helper pod
description:
  - Wraps kubernetes.core.kubectl. Every command is entered into the host's
    namespaces with nsenter, so the pod is only a doorway.
options:
  kubectl_pod:
    description: Helper pod name. Defaults to onnode-<inventory_hostname>.
    default: ''
    vars:
      - name: ansible_kubectl_pod
  kubectl_namespace:
    default: kube-system
    vars:
      - name: ansible_kubectl_namespace
  kubectl_container:
    default: host
    vars:
      - name: ansible_kubectl_container
  kubectl_context:
    default: ''
    vars:
      - name: ansible_kubectl_context
    env:
      - name: K8S_AUTH_CONTEXT
  kubectl_kubeconfig:
    default: ''
    vars:
      - name: ansible_kubectl_kubeconfig
    env:
      - name: K8S_AUTH_KUBECONFIG
  kubectl_extra_args:
    default: ''
    vars:
      - name: ansible_kubectl_extra_args
  kubectl_local_env_vars:
    default: {}
    type: dict
    vars:
      - name: ansible_kubectl_local_env_vars
"""

HOST_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin'
# Runs in the pod's busybox sh. Touching /tmp/last is onnode's keepalive: the
# pod exits after 15 idle minutes, and an exec that doesn't touch it is idle.
ENTER = ('touch /tmp/last 2>/dev/null; '
         'exec nsenter -t 1 -m -u -i -n -p -- /usr/bin/env -i HOME=/root USER=root LOGNAME=root '
         'LANG=C.UTF-8 PATH=' + HOST_PATH + ' "$@"')


# kubectl's own errors when the exec stream broke before any output came back:
# the API server's proxy to the kubelet dropped (502), the upgrade was refused,
# or the websocket closed. Usually nothing ran, but a stream can also break
# after the command started and before it printed, so a retry must be safe to
# run twice. Modules are idempotent. The one command that isn't is Ansible's
# `mkdir <tmp>/ansible-tmp-<unique>`, which fails if the first attempt already
# made it (zachd-ubuntu-6, 2027-01-01), so a retry makes that mkdir -p. An
# error after output started is never retried.
SETUP_ERRORS = (b'error sending request', b'proxy error', b'unable to upgrade connection',
                b'502 Bad Gateway', b'connection reset by peer', b'broken pipe',
                b'websocket: close 1006', b'unexpected EOF',
                # kubectl could not reach the API server at all, so nothing started.
                b'connect: connection refused', b'i/o timeout', b'TLS handshake timeout',
                # The API server answered but could not serve yet: an etcd leader
                # election or a k3s restart on a server (#544).
                b'apiserver not ready', b'currently unable to handle the request')
TMPDIR_MKDIR = '&& mkdir "` echo '
# Waits 2, 4, 6, 8 and 10 s between attempts: 30 s, long enough for etcd to
# elect a leader and a restarted k3s to serve again.
RETRIES = 6


class Connection(Kubectl):
    transport = 'kubectl'  # option names stay kubectl_*
    documentation = DOCUMENTATION

    def _build_exec_cmd(self, cmd):
        if not self.get_option('kubectl_pod'):
            self.set_option('kubectl_pod', 'onnode-' + self._play_context.remote_addr)
        return super()._build_exec_cmd(['/bin/sh', '-c', ENTER, 'nodehost'] + list(cmd))

    def exec_command(self, cmd, in_data=None, sudoable=False):
        for attempt in range(1, RETRIES + 1):
            rc, out, err = super().exec_command(cmd, in_data=in_data, sudoable=sudoable)
            if rc == 0 or out or not any(e in err for e in SETUP_ERRORS) or attempt == RETRIES:
                return rc, out, err
            display.vvv('nodehost: exec did not start (%s), retry %d'
                        % (err.strip().splitlines()[-1][:120].decode(errors='replace'), attempt),
                        host=self._play_context.remote_addr)
            time.sleep(2 * attempt)
            if isinstance(cmd, str) and 'ansible-tmp-' in cmd:
                cmd = cmd.replace(TMPDIR_MKDIR, '&& mkdir -p "` echo ')
