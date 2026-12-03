#!/usr/bin/env python3
"""Make each file's original-language audio track the default one.

Jellyfin plays a file's default audio track (users have "play default audio
track regardless of language" on, see media/jellyfin/README.md). Releases set
that flag carelessly: an Italian or Ukrainian dub, or an English dub on a
Korean film, is routinely flagged default ahead of the original. This walks
Radarr's movies and Sonarr's episode files, asks each app for the title's
original language, and flips the Matroska default flags so the original audio
wins, leaving commentary tracks alone.

Header-only edits (mkvpropedit), no remux. A file that is still hardlinked to a
seeding torrent is copied first, so the torrent's pieces stay valid and only the
library copy changes. Those copies are 20-90 GB remuxes over NFS, so at most
MAX_COPIES (default 1) happen per run and the rest wait for the next hour.

Dry run by default; APPLY=1 writes. Configuration comes from the environment:
RADARR_URL, RADARR_API_KEY, SONARR_URL, SONARR_API_KEY (either app may be
omitted).
"""
import json
import os
import re
import signal
import subprocess
import sys
import urllib.request

# Radarr/Sonarr language name -> the ISO 639-2 codes a Matroska track may carry
# (bibliographic and terminologic forms both occur in the wild).
LANGUAGES = {
    'English': {'eng'}, 'Korean': {'kor'}, 'Japanese': {'jpn'},
    'Chinese': {'chi', 'zho', 'cmn'}, 'Cantonese': {'yue', 'chi', 'zho'},
    'Mandarin': {'cmn', 'chi', 'zho'}, 'Spanish': {'spa'},
    'French': {'fre', 'fra'}, 'German': {'ger', 'deu'}, 'Italian': {'ita'},
    'Dutch': {'dut', 'nld'}, 'Flemish': {'dut', 'nld'}, 'Portuguese': {'por'},
    'Portuguese (Brazil)': {'por'}, 'Russian': {'rus'}, 'Ukrainian': {'ukr'},
    'Polish': {'pol'}, 'Czech': {'cze', 'ces'}, 'Hungarian': {'hun'},
    'Romanian': {'rum', 'ron'}, 'Greek': {'gre', 'ell'}, 'Turkish': {'tur'},
    'Swedish': {'swe'}, 'Danish': {'dan'}, 'Norwegian': {'nor', 'nob', 'nno'},
    'Finnish': {'fin'}, 'Icelandic': {'ice', 'isl'}, 'Hindi': {'hin'},
    'Tamil': {'tam'}, 'Telugu': {'tel'}, 'Bengali': {'ben'}, 'Thai': {'tha'},
    'Vietnamese': {'vie'}, 'Indonesian': {'ind'}, 'Malay': {'may', 'msa'},
    'Tagalog': {'tgl', 'fil'}, 'Arabic': {'ara'}, 'Hebrew': {'heb'},
    'Persian': {'per', 'fas'}, 'Serbian': {'srp'}, 'Croatian': {'hrv'},
    'Bulgarian': {'bul'}, 'Estonian': {'est'}, 'Latvian': {'lav'},
    'Lithuanian': {'lit'}, 'Slovak': {'slo', 'slk'}, 'Catalan': {'cat'},
}
COMMENTARY = re.compile(r'comment|director|audio description|descriptive', re.I)


def api(base, key, path):
    req = urllib.request.Request(base.rstrip('/') + path, headers={'X-Api-Key': key})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def media_files():
    """Yield (path, original language name) for every library file."""
    if os.environ.get('RADARR_URL'):
        base, key = os.environ['RADARR_URL'], os.environ['RADARR_API_KEY']
        for movie in api(base, key, '/api/v3/movie'):
            f = movie.get('movieFile')
            if f:
                yield os.path.join(movie['path'], f['relativePath']), movie['originalLanguage']['name'], f.get('mediaInfo') or {}
    if os.environ.get('SONARR_URL'):
        base, key = os.environ['SONARR_URL'], os.environ['SONARR_API_KEY']
        for series in api(base, key, '/api/v3/series'):
            if not series.get('statistics', {}).get('episodeFileCount', 1):
                continue
            for f in api(base, key, f"/api/v3/episodefile?seriesId={series['id']}"):
                yield f['path'], series['originalLanguage']['name'], f.get('mediaInfo') or {}


def worth_probing(media_info):
    """Single-language files cannot have the wrong default; skip them unread."""
    langs = {l for l in (media_info.get('audioLanguages') or '').split('/') if l}
    return len(langs) > 1


def plan(tracks, codes):
    """Return {track uid: new default flag} or None when nothing should change.

    tracks: mkvmerge -J audio tracks. Only acts when the track players would
    pick (the first default-flagged one) is not original-language audio. Then
    the original-language, non-commentary track with the most channels (first
    wins ties) becomes default and every other default flag is cleared.
    """
    def original(t):
        return (t['properties'].get('language', 'und') in codes
                and not COMMENTARY.search(t['properties'].get('track_name', '')))

    current = [t for t in tracks if t['properties'].get('default_track')]
    # Players take the first default-flagged track. If that is already an
    # original-language track, the release's choice stands: Hellraiser's
    # default is the original stereo mix, deliberately ahead of a 5.1 upmix.
    if current and original(current[0]):
        return None
    candidates = [t for t in tracks if original(t)]
    if not candidates:
        return None
    best = max(candidates, key=lambda t: (t['properties'].get('audio_channels', 0), -tracks.index(t)))
    changes = {best['properties']['uid']: 1}
    for t in tracks:
        if t is not best and t['properties'].get('default_track'):
            changes[t['properties']['uid']] = 0
    return changes


import errno

CHUNK = 8 << 20
FLUSH_EVERY = 32 << 20


def copy(src, dst):
    """Copy file contents only (no mode: chmod is refused over this NFS mount).

    First choice is copy_file_range, which on NFS 4.2 is a server-side COPY:
    the NAS copies the file itself at ~140 MB/s and nothing passes through this
    pod. Measured 2026-12-03 on a 74 GB remux: 8 MiB peak memory.

    Fallback for a mount without it: a streamed copy that fsyncs and drops the
    page cache every FLUSH_EVERY bytes. Without that, dirty NFS pages pile up
    in the pod's memory cgroup faster than writeback drains them: 0.1.1 and
    0.1.2 were OOM-killed at 256Mi before writing 256 MB. Measured at 32 MB:
    86 MiB peak, but only ~25 MB/s.
    """
    with open(src, 'rb') as i, open(dst, 'wb') as o:
        size, done = os.fstat(i.fileno()).st_size, 0
        try:
            while done < size:
                n = os.copy_file_range(i.fileno(), o.fileno(), min(size - done, 1 << 30))
                if n == 0:
                    break
                done += n
        except OSError as exc:
            if done or exc.errno not in (errno.EXDEV, errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL):
                raise
        if done == size:
            o.flush()
            os.fsync(o.fileno())
            return
        i.seek(done)
        o.seek(done)
        pending = 0
        while chunk := i.read(CHUNK):
            o.write(chunk)
            pending += len(chunk)
            if pending >= FLUSH_EVERY:
                o.flush()
                os.fsync(o.fileno())
                for f in (i, o):
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                pending = 0
        o.flush()
        os.fsync(o.fileno())


def apply(path, changes):
    target = path
    if os.stat(path).st_nlink > 1:
        # Still hardlinked to a seeding download: edit a private copy instead.
        target = path + '.audio-defaults.tmp'
        copy(path, target)
    args = ['mkvpropedit', '--quiet', target]
    for uid, flag in changes.items():
        args += ['--edit', f'track:={uid}', '--set', f'flag-default={flag}']
    try:
        subprocess.run(args, check=True)
        if target != path:
            os.replace(target, path)
    finally:
        if target != path and os.path.exists(target):
            os.remove(target)


def main():
    # activeDeadlineSeconds ends the pod with SIGTERM. Exit through Python so
    # apply()'s finally removes a half-written .audio-defaults.tmp.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    write = os.environ.get('APPLY') == '1'
    copies_left = int(os.environ.get('MAX_COPIES', '1'))
    changed = skipped = failed = deferred = 0
    for path, language, media_info in media_files():
        stale = path + '.audio-defaults.tmp'
        if write and os.path.exists(stale):
            # Left by a run that was SIGKILLed (OOM) mid-copy; SIGTERM cleans up itself.
            os.remove(stale)
            print(f'REMOVED stale {stale}', flush=True)
        codes = LANGUAGES.get(language)
        if not codes or not path.lower().endswith('.mkv') or not worth_probing(media_info):
            continue
        try:
            info = json.loads(subprocess.run(['mkvmerge', '-J', path], check=True,
                                             capture_output=True, text=True).stdout)
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            print(f'FAIL probe {path}: {exc}', flush=True)
            failed += 1
            continue
        tracks = [t for t in info.get('tracks', []) if t['type'] == 'audio']
        if not any(t['properties'].get('language') in codes for t in tracks):
            print(f'NO-ORIGINAL ({language}) {path}', flush=True)
            skipped += 1
            continue
        changes = plan(tracks, codes)
        if not changes:
            continue
        names = {t['properties']['uid']: f"{t['properties'].get('language')}:{t['properties'].get('track_name', '')}" for t in tracks}
        summary = ', '.join(f"{'+' if v else '-'}{names[u]}" for u, v in changes.items())
        print(f"{'SET' if write else 'WOULD'} {path}: {summary}", flush=True)
        if write and os.stat(path).st_nlink > 1:
            if copies_left <= 0:
                print(f'DEFER (seeding; copy budget used) {path}', flush=True)
                deferred += 1
                continue
            copies_left -= 1
        if write:
            try:
                apply(path, changes)
            except (subprocess.CalledProcessError, OSError) as exc:
                print(f'FAIL edit {path}: {exc}', flush=True)
                failed += 1
                continue
        changed += 1
    print(f"done: {changed} {'changed' if write else 'to change'}, {deferred} deferred, "
          f"{skipped} without original audio, {failed} failed", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
