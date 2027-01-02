#!/usr/bin/env python3
"""Pass an executable post-renderer to helm 3 and helm 4 alike.

Helm 3 took `--post-renderer ./post-render.py`. Helm 4 takes only the *name*
of a postrenderer/v1 plugin and refuses a path outright ("plugin ... not
found"). The workspace image runs helm 4 and zachd-ubuntu still runs helm 3,
so the upgrade.sh scripts that post-render (csi-smb, crowdsec,
democratic-csi) need to work under both.

On helm 4 this writes a one-file plugin whose command is the script itself,
under a per-user cache directory, and puts that directory first on
HELM_PLUGINS for the helm call. Nothing is installed with `helm plugin
install`, and the script stays the single source of the patch logic.

    # bash
    eval "$(python3 "$ROOT/scripts/lib/helm_post_renderer.py" "$HERE/post-render.py")"
    helm upgrade ... "${HELM_POST_RENDER_ARGS[@]}"

    # python
    argv, env = helm_post_renderer.args(path)
    subprocess.run(['helm', 'template', ..., *argv], env=env)
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path


def helm_major(helm: str = 'helm') -> int:
    out = subprocess.run([helm, 'version', '--template', '{{.Version}}'],
                         check=True, capture_output=True, text=True).stdout
    m = re.match(r'v?(\d+)\.', out.strip())
    if not m:
        raise RuntimeError(f'cannot parse helm version {out!r}')
    return int(m.group(1))


def _plugin_root() -> Path:
    base = os.environ.get('XDG_CACHE_HOME') or os.path.join(Path.home(), '.cache')
    return Path(base) / 'selfhosted' / 'helm-postrenderers'


def _existing_plugin_path(helm: str, env: dict[str, str]) -> str:
    out = subprocess.run([helm, 'env', 'HELM_PLUGINS'], check=True,
                         capture_output=True, text=True, env=env).stdout.strip()
    return out


def args(script: str | os.PathLike[str], helm: str = 'helm',
         env: dict[str, str] | None = None) -> tuple[list[str], dict[str, str]]:
    """Return (helm argv, environment) that post-render through `script`."""
    env = dict(os.environ if env is None else env)
    path = Path(script).resolve()
    if not os.access(path, os.X_OK):
        raise RuntimeError(f'{path} is not executable')
    if helm_major(helm) < 4:
        return ['--post-renderer', str(path)], env

    # Named after the chart directory plus a short hash of the full path, so two
    # checkouts (or two charts) never share or overwrite each other's plugin.
    digest = hashlib.sha256(str(path).encode()).hexdigest()[:10]
    name = f'selfhosted-{path.parent.name}-{digest}'
    root = _plugin_root()
    plugin_dir = root / name
    plugin_dir.mkdir(parents=True, exist_ok=True)
    manifest = (
        f'name: {name}\n'
        'version: 1.0.0\n'
        'type: postrenderer/v1\n'
        'apiVersion: v1\n'
        'runtime: subprocess\n'
        'runtimeConfig:\n'
        '  platformCommand:\n'
        f'    - command: {shlex.quote(str(path))}\n'
    )
    target = plugin_dir / 'plugin.yaml'
    if not target.exists() or target.read_text() != manifest:
        tmp = target.with_suffix('.tmp')
        tmp.write_text(manifest)
        tmp.replace(target)

    existing = _existing_plugin_path(helm, env)
    paths = [str(root)] + [p for p in existing.split(os.pathsep) if p and p != str(root)]
    env['HELM_PLUGINS'] = os.pathsep.join(paths)
    return ['--post-renderer', name], env


def main() -> int:
    if len(sys.argv) != 2:
        print('usage: helm_post_renderer.py <post-render executable>', file=sys.stderr)
        return 2
    try:
        argv, env = args(sys.argv[1])
    except (RuntimeError, subprocess.CalledProcessError) as e:
        print(f'helm_post_renderer: {e}', file=sys.stderr)
        return 1
    if env.get('HELM_PLUGINS') != os.environ.get('HELM_PLUGINS'):
        print(f'export HELM_PLUGINS={shlex.quote(env["HELM_PLUGINS"])}')
    print('HELM_POST_RENDER_ARGS=(' + ' '.join(shlex.quote(a) for a in argv) + ')')
    return 0


if __name__ == '__main__':
    sys.exit(main())
