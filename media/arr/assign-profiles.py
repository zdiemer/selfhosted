#!/usr/bin/env python3
"""Keep every movie, series and Jellyseerr default on a recyclarr-managed profile.

recyclarr creates and maintains the TRaSH quality profiles, but it never assigns
them: until this existed, all 46 movies and 11 series sat on Radarr/Sonarr's
stock "Any" profile and Jellyseerr sent every request there, so none of the
guide's scoring applied (a 4MovieRulz Indian dub pack won Train to Busan).

Rules, from recyclarr.assign in values.yaml:
  - a movie/series on a profile recyclarr does not manage moves to `default`
    (anime series to `anime`); a deliberate choice of another managed
    profile is left alone
  - Jellyseerr's Radarr/Sonarr defaults (and Sonarr's anime default) point at
    those same profiles

Report-only by default; --apply writes. Profiles are looked up by name, so
recyclarr must have run once (upgrade.sh runs it first).
"""
import argparse
import importlib.util
import json
import pathlib
import subprocess

import yaml

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('harden', HERE / 'harden-downloads.py')
harden = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harden)

# Runs inside the Jellyseerr pod so its API key never leaves the container.
JELLYSEERR_JS = r'''
const fs = require('fs');
const key = JSON.parse(fs.readFileSync('/app/config/settings.json')).main.apiKey;
const req = JSON.parse(fs.readFileSync(0));
fetch('http://127.0.0.1:5055/api/v1' + req.path, {method: req.method || 'GET',
  headers: {'X-Api-Key': key, 'Content-Type': 'application/json'},
  body: req.body ? JSON.stringify(req.body) : undefined})
  .then(async r => { if (!r.ok) { console.error(r.status, await r.text()); process.exit(1); }
                     process.stdout.write(await r.text()); });
'''


def jellyseerr(path, method='GET', body=None):
    cmd = ['kubectl', '-n', harden.NAMESPACE, 'exec', '-i', 'deploy/jellyseerr', '--', 'node', '-e', JELLYSEERR_JS]
    out = subprocess.check_output(cmd, input=json.dumps({'path': path, 'method': method, 'body': body}).encode())
    return json.loads(out) if out.strip() else None


def profiles(api):
    return {p['name']: p['id'] for p in api.call('/api/v3/qualityprofile')}


def resolve(by_name, names, app):
    missing = [n for n in names if n not in by_name]
    if missing:
        raise SystemExit(f'{app}: profiles {missing} do not exist yet - run recyclarr first')
    return [by_name[n] for n in names]


def reconcile_items(api, app, items, editor, want, managed, apply):
    """want(item) -> profile id for an item on an unmanaged profile."""
    moves = {}
    for item in items:
        if item['qualityProfileId'] not in managed:
            moves.setdefault(want(item), []).append(item['id'])
    for pid, ids in moves.items():
        if apply:
            key = 'movieIds' if app == 'radarr' else 'seriesIds'
            api.call(editor, 'PUT', {key: ids, 'qualityProfileId': pid})
    total = sum(map(len, moves.values()))
    print(f"{app}: {total}/{len(items)} on unmanaged profiles {'moved' if apply else 'to move'}", flush=True)
    return total


def reconcile_jellyseerr(kind, want, apply):
    drift = 0
    for server in jellyseerr(f'/settings/{kind}'):
        patch = {}
        for field, (pid, name) in want.items():
            if server.get(field + 'Id') != pid:
                patch[field + 'Id'], patch[field + 'Name'] = pid, name
        if patch:
            drift += 1
            if apply:
                # The id travels in the path; Jellyseerr rejects it in the body.
                body = {k: v for k, v in {**server, **patch}.items() if k != 'id'}
                jellyseerr(f"/settings/{kind}/{server['id']}", 'PUT', body)
        print(f"jellyseerr {kind} '{server['name']}': " + ('verified' if not patch else 'updated' if apply else f'drift {sorted(patch)}'), flush=True)
    return drift


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    assign = yaml.safe_load((HERE / 'values.yaml').read_text())['recyclarr']['assign']
    drift = 0

    radarr = harden.API('radarr')
    r_by_name = profiles(radarr)
    r_default, r_anime = resolve(r_by_name, [assign['radarr']['default'], assign['radarr']['anime']], 'radarr')
    drift += reconcile_items(radarr, 'radarr', radarr.call('/api/v3/movie'), '/api/v3/movie/editor',
                             lambda m: r_default, {r_default, r_anime}, args.apply)
    drift += reconcile_jellyseerr('radarr', {'activeProfile': (r_default, assign['radarr']['default'])}, args.apply)

    sonarr = harden.API('sonarr')
    s_by_name = profiles(sonarr)
    s_default, s_anime = resolve(s_by_name, [assign['sonarr']['default'], assign['sonarr']['anime']], 'sonarr')
    drift += reconcile_items(sonarr, 'sonarr', sonarr.call('/api/v3/series'), '/api/v3/series/editor',
                             lambda s: s_anime if s['seriesType'] == 'anime' else s_default,
                             {s_default, s_anime}, args.apply)
    drift += reconcile_jellyseerr('sonarr', {'activeProfile': (s_default, assign['sonarr']['default']),
                                             'activeAnimeProfile': (s_anime, assign['sonarr']['anime'])}, args.apply)

    if drift and not args.apply:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
