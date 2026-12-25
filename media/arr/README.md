
### Preserve FlareSolverr's resource budget during upgrades

FlareSolverr requires the tracked 1Gi memory request / 4Gi limit for the four
Waitress request threads shared by Prowlarr and Talaria. The October 19 version
upgrade retained stale Helm values (512Mi request / 2Gi limit), undoing the live
memory fix while leaving the correct defaults in `values.yaml`. Four concurrent
challenge requests then OOM-killed the browser container.

Use this directory's `upgrade.sh`, which reapplies the tracked values, rather
than a tag-only `helm upgrade --reuse-values`. If deliberately reusing values,
explicitly carry forward any resource-policy changes too. Verify the deployed
container resources after an upgrade; the repository defaults alone do not
prove the live budget. Restoring 1Gi/4Gi passed four simultaneous test solves
with HTTP 200, roughly 1.6Gi sampled peak memory, and zero OOM events. A simple
page test does not establish the worst-case memory cost of real challenges.

## Executable and scam-download protection

`harden-downloads.py --apply` reconciles persistent application settings through
local APIs; `upgrade.sh` runs it after the deployments are ready. Run it without
`--apply` to check for drift. Credentials are read from each application's config
in memory and sent through stdin, never logged or placed in command arguments.

- Sonarr/Radarr: enable **Fail Downloads → Executables + Potentially Dangerous**
  on every indexer and reject blocklisted torrent hashes before sending grabs to
  the downloader. Existing failed-download removal/redownload settings remain in
  place. Prowlarr's application sync also enables hash rejection; its sync retains
  the per-indexer fail-download settings.
- qBittorrent: enable case-insensitive exclusions for executable, installer,
  script and shortcut suffixes, including `.exe`, `.scr`, `.msi`, `.bat`, `.cmd`,
  `.ps1`, `.vbs`, `.js`, `.lnk`, `.url`, and `.sh`. Existing exclusions are retained.
  Normal video, subtitle and archive formats are not blanket-blocked.

This is file-type filtering, not a malware scanner. Exclusions apply to newly
added torrents and do not remove already downloaded files. Re-run the script
when adding indexers so new entries receive the same rejection policy.

### FlareSolverr overload handling

The runner in `files/flaresolverr-runner.py` preserves upstream startup and
logging while limiting `/v1` requests to `flaresolverr.maxBrowserRequests`
(default 4). Waitress has four additional HTTP threads so `/health` does not
queue behind long browser challenges. Overload returns HTTP 503 with
`Retry-After: 5` and a FlareSolverr error body. Clients should retry later;
this does not make unsupported Cloudflare challenges solvable.

The wrapper is mounted from a checksummed ConfigMap. Both probes use the
quiet `/health` endpoint. Regression tests cover saturation, health availability,
exceptions and abandoned responses:

```sh
python3 -m unittest discover -s media/arr/tests -v
```

## Indexer and import repair (2026-10-19)

These settings live in the applications' persistent databases, not Helm values:

- AnimeTosho's generic Torznab preset used `https://feed.animetosho.org`, which
  no longer resolved. Set its base URL to `https://feed.animetosho.net`; keep
  `/api` as the API path. Prowlarr and Sonarr tests passed with that address.
- Internet Archive was initially working through the `pia` proxy, but later
  failed repeated Prowlarr tests through both direct and proxied routes. Raw
  archive.org API requests still work; the .NET indexer requests time out.
  Disabling HTTP/2 did not resolve it and was reverted. The indexer is now
  disabled, with its configuration retained, and that state is synced to
  Sonarr/Radarr. Re-enable only after an actual Prowlarr test succeeds.
- nekoBT's API returned HTTP 500, including through PIA. Disabled it while
  retaining the configuration for a later recovery test.
- Removed the already-disabled Zamunda RIP, GamesTorrents, and Torrent Oyun
  indir records: their definitions no longer exist in Prowlarr.
- KickAss passed a fresh test. Torrent Downloads passed its basic test but its
  actual TV query hit Cloudflare (HTTP 403 through PIA too), and FlareSolverr
  timed out. Disabled it with its original configuration retained. Saving a
  validated indexer clears its stale failure backoff; running a test alone can
  leave it unchanged.
- Sonarr's stuck executable release was removed from the downloader and
  blocklisted. qBittorrent had excluded its sole file (priority zero, zero bytes
  downloaded). The lower-quality duplicate was ignored in Sonarr, retaining
  its downloaded files and the existing 1080p library episode. No replacement
  download was triggered by this cleanup.

After changing Prowlarr, sync its applications and check `/api/v1/health` plus
Sonarr/Radarr `/api/v3/health`. Validate searches through the downstream app too:
a responding indexer homepage does not establish that its search API works.
Run `harden-downloads.py` afterward to verify executable rejection remains set.

### ACG.RIP back to direct (2026-12-25)

ACG.RIP was the reason for the `pia` proxy tag: it refused the house address
and answered through the tunnel. By December that had reversed. Through the
PIA proxy the connection failed outright, while a direct request returned 200,
so ACG.RIP sat in Prowlarr's failure backoff for days and kept Prowlarr's and
Sonarr's IndexerLongTermStatusCheck warning up. Removing the `pia` tag (and
saving, which clears the backoff) fixed it: Prowlarr's test and Sonarr's
test-all pass, and both health lists cleared. No enabled indexer uses the tag
now. If ACG.RIP fails again, compare the two routes before choosing:

```sh
kubectl -n media exec deploy/arr-prowlarr -c prowlarr -- sh -c \
  'curl -s -m 20 -o /dev/null -w "direct %{http_code}\n" https://acg.rip/;
   curl -s -m 20 -o /dev/null -w "pia %{http_code}\n" \
     -x http://arr-qbittorrent.media.svc.cluster.local:8888 https://acg.rip/'
```

### Unreliable RSS sources (2026-10-20)

TorrentByte and kickasstorrents.ws repeatedly timed out solving Cloudflare
challenges during scheduled RSS polling, causing downstream timeout and backoff
warnings. Tokyo Toshokan repeatedly returned a feed that Sonarr reported could
not cover its previous polling window. Fresh connection tests passed for all
three, so their indexers remain enabled.

Prowlarr's **Search only (unreliable RSS)** application profile disables RSS
for these three sources while retaining automatic and interactive searches and
the Standard profile's minimum of three seeders. Full application sync carries
this setting to Sonarr/Radarr. Other sources continue supplying scheduled RSS;
releases unique to these three now require a search. Searches can still encounter
upstream challenge failures. Restore the Standard profile after sustained
successful feed queries, not merely a successful connection test.

The hardening script explicitly selects each application container; the
health-exporter sidecar also mounts the config but does not contain `curl`.

Application sync is scoped by `sync-sonarr` and `sync-radarr` tags. Existing
indexers retain both memberships except Torrentsome/Torrenttip (Radarr only)
and LimeTorrents (Sonarr only): their other app's category validation repeatedly
returned no results and retried failed indexer creation on every sync. Existing
proxy tags are retained. **Give new indexers the appropriate sync tags** or they
will remain available only in Prowlarr. Restore an excluded membership after
its movie/TV category query returns usable results.

### Cloudflare-blocked sources (2026-10-21)

Torrentsome and Torrenttip remained unavailable for over six hours. Fresh
Prowlarr tests for both returned Cloudflare protection errors; earlier requests
also repeatedly exhausted FlareSolverr's challenge timeout. Both indexers are
disabled with their configurations retained. Application sync disabled their
RSS, automatic search, and interactive search in Radarr. Sonarr already excluded
them through application tags. Retest actual movie-category queries successfully
before re-enabling and syncing them.

Prowlarr, Radarr, and Sonarr all returned empty health-check lists afterward.
Executable rejection and qBittorrent's 25 exclusion patterns remained intact.
These warnings became visible after the Grafana Arr alert's severity-label
collision was fixed; the notification was reporting existing source failures.

### TorrentByte and kickasstorrents.ws disabled (2026-12-03)

The two "Search only (unreliable RSS)" sources from 2026-10-20 failed for more
than six hours again, and both Radarr and Prowlarr raised it as a health
warning. Disabled the same way as Torrentsome/Torrenttip, with their
configurations retained, then ran an application sync. Retest a real search
before re-enabling either.

### Download API isolation

The qBittorrent API admits only Traefik and this release's Sonarr, Radarr and
Decluttarr pods. The PIA HTTP proxy admits only Prowlarr. `upgrade.sh` reconciles
qBittorrent's pod-subnet authentication bypass to disabled and disables external
program hooks. Sonarr/Radarr must retain their configured download-client login.
Loopback authentication bypass remains solely for Gluetun's port updates and
local administrative reconciliation.

### qBittorrent is bound to `tun0` (2026-12-02)

qBittorrent was listening on "any interface", so libtorrent also opened
sockets on `eth0`. Gluetun's killswitch allows `eth0` to reach only cluster
and LAN ranges. The result was every UDP tracker announce failing with
`Operation not permitted`, and DHT at **0 nodes** — on every torrent, silently.
Well-seeded torrents hid it (HTTP trackers and PeX still found peers); an old
release with a thin HTTP-tracker swarm crawled at ~170 KiB/s with 3 seeds.
Setting **Advanced → Network interface** to `tun0` brought 33 DHT nodes and
working UDP trackers within seconds, and the same torrent jumped to 27 seeds
and ~30 MB/s.

`harden-downloads.py --apply` reconciles `current_network_interface: tun0`, so
a reset qBittorrent config cannot quietly regress to this. Binding to the
tunnel is also killswitch-aligned: with `tun0` down, qBittorrent has no
interface at all. Check it with `/api/v2/transfer/info` → `dht_nodes` > 0.

## Quality profiles are assigned, not just created (2026-12-02)

recyclarr had been syncing TRaSH profiles for months while **no title used
them**: all 46 movies and 11 series sat on the stock "Any"/"HD-1080p"
profiles, and Jellyseerr sent every request to "Any". So none of the guide's
scoring applied, and Train to Busan was filled by a 4MovieRulz Indian dub pack
(five 2.0 MP3 tracks, desynced Korean).

- Movies: **Remux 2160p (Alternative)**. 4K remux first, then 4K encodes/WEB,
  down through 1080p to DVD for films with nothing better. The library was
  already mostly 4K remuxes; every quality is allowed, so no existing file
  reads as a downgrade target.
- TV: **WEB-1080p (Alternative)**, not plain WEB-1080p, whose WEB-only quality
  list would make every Bluray-1080p season look upgradable.
- Anime (series type `anime`): **[Anime] Remux-1080p**.

`assign-profiles.py --apply` (run by `upgrade.sh` after a one-off recyclarr
sync) moves anything on an unmanaged profile to `recyclarr.assign` and keeps
Jellyseerr's Radarr/Sonarr/anime defaults there. A title deliberately put on
another *managed* profile is left alone. Without `--apply` it reports drift and
exits 1.

Note the guide scores 1080p x265 at -10000 ("x265 (HD)"), so Radarr will not
auto-grab QxR-style 1080p HEVC encodes; that is intended. Grab one by hand and
expect a manual import ("Not a Custom Format upgrade").

## Original-language audio is the default track (2026-12-02)

Jellyfin users play each file's default audio track and show English subtitles
when that audio is not English (media/jellyfin/README.md). Releases flag dubs
default all the time — Italian on Ninja Scroll, Colony, Spider-Man and all of
1883; Ukrainian on When Evil Lurks; English on I Saw the Devil; Portuguese on
41 SVU episodes. The first run changed 66 files.

The `audio-defaults` CronJob (hourly, image built from `audio-defaults/` with
`audio-defaults/build.sh`) asks Radarr/Sonarr for each title's original
language and, when the first default-flagged audio track is not
original-language audio (or is commentary), makes the best original track
default with `mkvpropedit`. Header edit only, no remux. A file whose default is
already original-language is left alone, even if another original track has
more channels (Hellraiser's original stereo mix stays ahead of the 5.1 upmix).
A file still hardlinked to a seeding torrent is copied before editing, so the
torrent's pieces stay valid. MKV only; single-language files are never opened.

Dry run: set `audioDefaults.apply: false`, or run the image with `APPLY=0`.
`NO-ORIGINAL` lines in its log are files with no original-language audio at
all — those need a different release, not a flag.


### Seeding files: server-side copy, one per run (2026-12-03)

A file still hardlinked to a seeding torrent is copied before its flags are
edited, so the torrent's pieces stay valid. That broke on the first 4K remux
(*Spider-Man: Brand New Day*, 78 GB):

- 0.1.1 used `shutil.copy2`. It copies the file mode, and the NAS refuses that
  chmod over NFS (EPERM).
- A streamed copy piles up dirty NFS pages faster than writeback drains them.
  The kernel charges those pages to the pod's 256Mi memory cgroup, so 0.1.1 and
  0.1.2 were OOM-killed. 0.1.2 flushed every 256 MB and still died at 234 MB.
  Flushing every 32 MB holds memory at 86 MiB, but runs at ~25 MB/s, which is
  56 minutes for that file and past the 50-minute deadline.

0.1.3 uses `copy_file_range`. On this NFS 4.2 mount that is a server-side
COPY: the NAS copies the file at ~140 MB/s (74 GB in about 9 minutes), with
8 MiB peak memory in the pod. The 32 MB streamed copy remains as the fallback
for a mount that lacks it. Each run copies at most `MAX_COPIES` (1) seeding
file and prints `DEFER` for the rest. On SIGTERM a run removes its own temp
file. A SIGKILL cannot do that, so each run also deletes any stale
`.audio-defaults.tmp` it finds.

## Backlog search (2026-12-03)

Radarr and Sonarr grab only from RSS. A title that is missing, or below its
profile's cutoff, is never searched again unless someone clicks Search. On
2026-12-03 that was 30 movies and 352 episodes, including three films stored
as bare `.m2ts` streams and five 4K files whose quality Radarr could not parse.

The `backlog-search` CronJob (02:40 nightly; `scripts/backlog-search.py`,
mounted from a ConfigMap into `python:3.15-alpine`, so there is no image to
build) searches the 5 least-recently-searched movies and 3 seasons per night.
Sonarr is searched by season, which finds season packs and costs one indexer
query per season instead of one per episode.

Nothing is searched twice within 30 days. The TRaSH profiles put the
custom-format cutoff at 10000, which no release reaches, so most of the library
stays "cutoff unmet" forever. Without that limit the job would search the same
titles every night. A search grabs only a release that beats the current
file's score, so a monthly cycle settles on the best available release.
`DRY_RUN=1` prints the picks without searching.

The Radarr/Sonarr keys for this job and `audio-defaults` now live in one
`arr-api-keys` Secret.

## Bazarr: subtitle sidecars (2026-12-03)

`bazarr.zachd.duckdns.org`, behind Authelia like the other admin UIs. Bazarr
writes `<video>.en.srt` next to each file. Jellyfin picks those up on its next
library scan. Settings are applied by `configure-bazarr.py` from `upgrade.sh`,
not stored in the chart:

- **One language profile, "English", with "exclude if audio matches" on.** A
  foreign film gets English subtitles; an English film gets none. This is the
  same rule as Jellyfin's Smart subtitle mode, which every user is on.
- **Embedded English text subtitles count; PGS and VobSub do not.** Those are
  images. A client that cannot draw them makes Jellyfin burn them in, which is a
  full video transcode (media/jellyfin/README.md). An `.srt` avoids that, so a
  Blu-ray whose only English track is PGS (*The Orphanage*) gets one.
- **Every downloaded subtitle is re-timed against the audio** with ffsubsync
  (`subsync.use_subsync`, no score threshold). This is the fix for drifting
  subtitles. It decodes the audio track, which is why the memory limit is 2Gi.
- **Providers:** YIFY Subtitles (movies), Gestdown (Addic7ed's catalogue) and
  TVsubtitles (TV). These are the providers in 1.6 that need no account.
  Podnapisi was removed in 1.6. OpenSubtitles.com has the largest catalogue but
  needs a login. If these three come up short, add an account in the UI and
  record it in the vault.

Bazarr is not in the `apps` loop in `arr-apps.yaml`. It has no `/ping` (its
probes are TCP), and no `config.xml` for the health exporter to read. Its own
login is off because Authelia is in front of it.
