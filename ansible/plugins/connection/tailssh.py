"""Connection plugin: root on a tailnet host over `tailscale ssh` (#397).

For join.yml only. A host that is not a k3s Node yet has no onnode helper pod,
so nodehost can't reach it. Every command and file transfer is one
`tailscale ssh root@<host> <command>`. The tailnet policy's SSH rule is in
check mode: the first connection can wait for the owner to approve a browser
link, so ./join.sh makes one interactive connection before Ansible starts.
"""
import shlex
import subprocess

from ansible.errors import AnsibleConnectionFailure, AnsibleError
from ansible.module_utils.common.text.converters import to_bytes
from ansible.plugins.connection import ConnectionBase

DOCUMENTATION = '''
  name: tailssh
  short_description: Run as root on a tailnet host with tailscale ssh
  description:
    - Runs every command as C(tailscale ssh root@<host> <command>). No OpenSSH,
      no keys; the tailnet policy decides who may connect.
  options:
    remote_addr:
      description: The host's tailnet name.
      default: inventory_hostname
      vars:
        - name: inventory_hostname
        - name: ansible_host
'''


class Connection(ConnectionBase):
    transport = 'tailssh'
    has_pipelining = True

    def _connect(self):
        self._connected = True
        return self

    def _run(self, command, in_data=None):
        argv = ['tailscale', 'ssh', 'root@' + self._play_context.remote_addr, command]
        try:
            p = subprocess.run(argv, input=in_data, capture_output=True,
                               stdin=None if in_data is not None else subprocess.DEVNULL)
        except FileNotFoundError as e:
            raise AnsibleConnectionFailure('tailscale is not on PATH here') from e
        return p.returncode, p.stdout, p.stderr

    def exec_command(self, cmd, in_data=None, sudoable=True):
        super().exec_command(cmd, in_data=in_data, sudoable=sudoable)
        rc, out, err = self._run(cmd, in_data)
        # 255 is tailscale ssh's own failure (no route, policy denied), not the command's.
        if rc == 255 and not out:
            raise AnsibleConnectionFailure('tailscale ssh to %s failed: %s'
                                           % (self._play_context.remote_addr, err.decode(errors='replace').strip()))
        return rc, out, err

    def put_file(self, in_path, out_path):
        super().put_file(in_path, out_path)
        with open(in_path, 'rb') as f:
            data = f.read()
        rc, _, err = self._run('cat > %s' % shlex.quote(out_path), data)
        if rc != 0:
            raise AnsibleError('put %s: %s' % (out_path, err.decode(errors='replace').strip()))

    def fetch_file(self, in_path, out_path):
        super().fetch_file(in_path, out_path)
        rc, out, err = self._run('cat %s' % shlex.quote(in_path))
        if rc != 0:
            raise AnsibleError('fetch %s: %s' % (in_path, err.decode(errors='replace').strip()))
        with open(to_bytes(out_path), 'wb') as f:
            f.write(out)

    def close(self):
        self._connected = False
