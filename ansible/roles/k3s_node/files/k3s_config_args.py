"""Add missing kubelet-arg entries to /etc/rancher/k3s/config.yaml, in place.

Usage: python3 - '["container-log-max-size=10Mi", ...]'

Edits the text rather than re-dumping the YAML, so comments, key order and
quoting stay as they were: it appends `  - "<arg>"` lines after the last item
of the top-level kubelet-arg list, or adds the list at the end. It then parses
the result and refuses to write unless the only difference is those entries.

Runs on the host. Prints only the args it added: a server's config.yaml holds
the join token, and nothing else from the file may reach Ansible's output.
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

import yaml

CONFIG = Path('/etc/rancher/k3s/config.yaml')
want = json.loads(sys.argv[1])
text = CONFIG.read_text() if CONFIG.exists() else ''
before = yaml.safe_load(text) or {}
have = list(before.get('kubelet-arg') or [])
missing = [a for a in want if a not in have]
if not missing:
    print(json.dumps({'added': []}))
    sys.exit(0)

lines = text.splitlines(keepends=True)
add = ''.join('  - "%s"\n' % a for a in missing)
start = next((i for i, l in enumerate(lines) if re.match(r'kubelet-arg:\s*(#.*)?$', l)), None)
if start is None:
    if 'kubelet-arg' in before:  # a flow list or some other shape: don't guess
        sys.exit('kubelet-arg is not a block list; edit config.yaml by hand')
    if lines and not lines[-1].endswith('\n'):
        lines[-1] += '\n'
    lines.append('kubelet-arg:\n' + add)
else:
    end = start + 1
    while end < len(lines) and re.match(r'\s+(- |#)|\s*$', lines[end]):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():  # keep trailing blank lines after
        end -= 1
    lines.insert(end, add)
new = ''.join(lines)

after = yaml.safe_load(new) or {}
expected = dict(before, **{'kubelet-arg': have + missing})
if after != expected:
    sys.exit('refusing to write: the edit changed more than kubelet-arg')

st = CONFIG.stat() if CONFIG.exists() else None
fd, tmp = tempfile.mkstemp(dir=CONFIG.parent, prefix='.config.yaml.')
with os.fdopen(fd, 'w') as f:
    f.write(new)
os.chmod(tmp, st.st_mode & 0o7777 if st else 0o600)
if st:
    os.chown(tmp, st.st_uid, st.st_gid)
os.replace(tmp, CONFIG)
print(json.dumps({'added': missing}))
