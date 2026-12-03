#!/usr/bin/env python3
"""Apply Bazarr's settings over its API, from values.yaml and the live apps.

Bazarr keeps its settings in /config (config.yaml + its SQLite DB), so like the
arr apps they are runtime state rather than chart values. This makes them
reproducible: run by upgrade.sh after every deploy, idempotent.

  - Radarr and Sonarr connections, using the keys from their own config.xml.
  - One language profile, "English": English subtitles, *excluded when the audio
    is already English*. That mirrors Jellyfin's Smart subtitle mode: a Korean
    film gets English subtitles, an English one is left alone.
  - Embedded subtitles count as present, except PGS and VobSub. Those are
    images: a client that cannot draw them makes Jellyfin burn them in, a full
    video transcode (media/jellyfin/README.md). An .srt sidecar avoids that.
  - Every downloaded subtitle is re-timed against the audio (ffsubsync), which
    is what fixes the "subtitles drift" class of complaint.

Without --apply, prints the settings it would send (keys elided) and exits.
"""
import argparse
import importlib.util
import json
import subprocess
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('harden', HERE / 'harden-downloads.py')
harden = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harden)

PROFILE_ID = 1


def desired(values, radarr_key, sonarr_key, release):
    b = values['bazarr']
    profile = {
        'profileId': PROFILE_ID, 'name': 'English', 'cutoff': None, 'originalFormat': None, 'tag': None,
        'mustContain': [], 'mustNotContain': [],
        'items': [{'id': 1, 'language': 'en', 'hi': 'False', 'forced': 'False',
                   'audio_exclude': 'True', 'audio_only_include': 'False'}],
    }
    form = [
        ('settings-general-use_radarr', 'true'),
        ('settings-general-use_sonarr', 'true'),
        ('settings-radarr-ip', f'{release}-radarr'),
        ('settings-radarr-port', str(values['apps']['radarr']['port'])),
        ('settings-radarr-base_url', '/'),
        ('settings-radarr-ssl', 'false'),
        ('settings-radarr-apikey', radarr_key),
        ('settings-sonarr-ip', f'{release}-sonarr'),
        ('settings-sonarr-port', str(values['apps']['sonarr']['port'])),
        ('settings-sonarr-base_url', '/'),
        ('settings-sonarr-ssl', 'false'),
        ('settings-sonarr-apikey', sonarr_key),
        ('languages-enabled', 'en'),
        ('languages-profiles', json.dumps([profile])),
        ('settings-general-movie_default_enabled', 'true'),
        ('settings-general-movie_default_profile', str(PROFILE_ID)),
        ('settings-general-serie_default_enabled', 'true'),
        ('settings-general-serie_default_profile', str(PROFILE_ID)),
        ('settings-general-use_embedded_subs', 'true'),
        ('settings-general-ignore_pgs_subs', 'true'),
        ('settings-general-ignore_vobsub_subs', 'true'),
        ('settings-subsync-use_subsync', 'true'),
        ('settings-subsync-use_subsync_threshold', 'false'),
        ('settings-subsync-use_subsync_movie_threshold', 'false'),
    ]
    form += [('settings-general-enabled_providers', p) for p in b['providers']]
    return form


class Bazarr:
    def __init__(self, namespace, release):
        self.exec = ['kubectl', '-n', namespace, 'exec', '-i', f'deploy/{release}-bazarr', '-c', 'bazarr', '--']
        config = yaml.safe_load(subprocess.check_output(self.exec + ['cat', '/config/config/config.yaml']))
        self.key = config['auth']['apikey']
        self.port = config['general']['port']

    def call(self, path, form=None):
        # The API key and form travel on stdin as a curl config, never argv.
        lines = [f'url = "http://127.0.0.1:{self.port}/api/{path}"',
                 'header = ' + json.dumps('X-API-KEY: ' + self.key)]
        if form is not None:
            lines.append('request = "POST"')
            lines += ['data-urlencode = ' + json.dumps(f'{k}={v}') for k, v in form]
        out = subprocess.check_output(self.exec + ['curl', '-fsS', '--max-time', '120', '--config', '-'],
                                      input=('\n'.join(lines) + '\n').encode())
        return json.loads(out) if out.strip() else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args()
    values = yaml.safe_load((HERE / 'values.yaml').read_text())
    if not values.get('bazarr', {}).get('enabled'):
        print('bazarr disabled; nothing to do'); return
    radarr, sonarr = harden.API('radarr'), harden.API('sonarr')
    form = desired(values, radarr.key, sonarr.key, harden.RELEASE)
    if not args.apply:
        for k, v in form:
            print(k, '=', '<elided>' if k.endswith('apikey') else v)
        return
    bazarr = Bazarr(harden.NAMESPACE, harden.RELEASE)
    bazarr.call('system/settings', form)
    s = bazarr.call('system/settings')
    g = s['general']
    print(f"bazarr: radarr={g['use_radarr']} sonarr={g['use_sonarr']} providers={','.join(g['enabled_providers'])} "
          f"ignore_pgs={g['ignore_pgs_subs']} subsync={s['subsync']['use_subsync']}")
    profiles = bazarr.call('system/languages/profiles')
    print('bazarr: profiles', [(p['profileId'], p['name'], [i['language'] for i in p['items']]) for p in profiles])


if __name__ == '__main__':
    main()
