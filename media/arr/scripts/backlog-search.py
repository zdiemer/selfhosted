#!/usr/bin/env python3
"""Search a few missing or below-cutoff titles per run, oldest search first.

Radarr and Sonarr only grab from RSS: once a title is in the library below its
profile's cutoff, or missing because nothing matched on the day it aired,
nobody searches for it again. This works through that backlog a little at a
time so a public indexer never sees a burst.

A title searched within MIN_AGE_DAYS is skipped. The TRaSH profiles set the
custom-format cutoff at 10000, which nothing reaches, so most of the library
stays "cutoff unmet" forever; without the age floor this would re-search the
same titles on every run. A search grabs only a release that beats the current
file's score, so repeating it after a month is cheap and converges.

Sonarr is searched by season, not by episode: one season search finds season
packs and costs one query per indexer instead of one per episode.

Configuration comes from the environment: RADARR_URL, RADARR_API_KEY,
SONARR_URL, SONARR_API_KEY, MOVIES (per run), SEASONS (per run), MIN_AGE_DAYS.
DRY_RUN=1 prints what it would search.
"""
import datetime
import json
import os
import urllib.request

EPOCH = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


def api(base, key, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base.rstrip('/') + path, data=data,
                                 headers={'X-Api-Key': key, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)


def records(base, key, path):
    """Every monitored record of a wanted/* listing."""
    out, page = [], 1
    while True:
        res = api(base, key, f'{path}?page={page}&pageSize=250&monitored=true')
        out += res['records']
        if page * 250 >= res['totalRecords']:
            return out
        page += 1


def when(value):
    return datetime.datetime.fromisoformat(value.replace('Z', '+00:00')) if value else EPOCH


def pick_movies(movies, queued, now, limit, min_age):
    """Released, not already downloading, not searched within min_age: oldest search first."""
    due = [m for m in movies
           if m.get('isAvailable', True) and m['id'] not in queued
           and now - when(m.get('lastSearchTime')) >= min_age]
    due.sort(key=lambda m: (when(m.get('lastSearchTime')), m['id']))
    return due[:limit]


def pick_seasons(episodes, queued, now, limit, min_age):
    """Group aired episodes by (series, season); a season is due when its most
    recently searched episode is older than min_age. Oldest seasons first."""
    seasons = {}
    for e in episodes:
        if e['id'] in queued or when(e.get('airDateUtc')) > now:
            continue
        seasons.setdefault((e['seriesId'], e['seasonNumber']), []).append(e)
    due = []
    for key, eps in seasons.items():
        last = max(when(e.get('lastSearchTime')) for e in eps)
        if now - last >= min_age:
            due.append((last, key, eps))
    due.sort(key=lambda d: (d[0], d[1]))
    return [(key, eps) for _, key, eps in due[:limit]]


def main():
    dry = os.environ.get('DRY_RUN') == '1'
    now = datetime.datetime.now(datetime.timezone.utc)
    min_age = datetime.timedelta(days=int(os.environ.get('MIN_AGE_DAYS', '30')))

    if os.environ.get('RADARR_URL'):
        base, key = os.environ['RADARR_URL'], os.environ['RADARR_API_KEY']
        queued = {q['movieId'] for q in api(base, key, '/api/v3/queue?pageSize=1000')['records'] if q.get('movieId')}
        wanted = {m['id']: m for path in ('/api/v3/wanted/missing', '/api/v3/wanted/cutoff')
                  for m in records(base, key, path)}
        picked = pick_movies(list(wanted.values()), queued, now, int(os.environ.get('MOVIES', '5')), min_age)
        for m in picked:
            print(f"radarr: {'would search' if dry else 'search'} {m['title']} ({m.get('year')})", flush=True)
        if picked and not dry:
            api(base, key, '/api/v3/command', {'name': 'MoviesSearch', 'movieIds': [m['id'] for m in picked]})
        print(f'radarr: {len(picked)} of {len(wanted)} wanted', flush=True)

    if os.environ.get('SONARR_URL'):
        base, key = os.environ['SONARR_URL'], os.environ['SONARR_API_KEY']
        queued = {q['episodeId'] for q in api(base, key, '/api/v3/queue?pageSize=1000')['records'] if q.get('episodeId')}
        wanted = {e['id']: e for path in ('/api/v3/wanted/missing', '/api/v3/wanted/cutoff')
                  for e in records(base, key, path)}
        titles = {s['id']: s['title'] for s in api(base, key, '/api/v3/series')}
        picked = pick_seasons(list(wanted.values()), queued, now, int(os.environ.get('SEASONS', '3')), min_age)
        for (series, season), eps in picked:
            print(f"sonarr: {'would search' if dry else 'search'} {titles.get(series, series)} S{season:02d} ({len(eps)} episodes)", flush=True)
            if not dry:
                api(base, key, '/api/v3/command', {'name': 'SeasonSearch', 'seriesId': series, 'seasonNumber': season})
        print(f'sonarr: {len(picked)} seasons, {len(wanted)} wanted episodes', flush=True)


if __name__ == '__main__':
    main()
