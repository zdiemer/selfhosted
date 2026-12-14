# jellyfin — the media server

Jellyfin serving `/mnt/vault/media` (NFS, read-write) with VAAPI hardware
transcoding on a two-node GPU pool: `zachd-ubuntu-1` (Vega 8) and
`zachd-ubuntu-6` (Radeon 680M). Movies and TV land in the library via the
sibling [`media/arr`](../arr/) stack; requests come in through
[`media/jellyseerr`](../jellyseerr/).

## Access

| From | Address | Notes |
|---|---|---|
| Anywhere | `https://jellyfin.zachd.duckdns.org` | Traefik ingress, wildcard cert |
| LAN (smart TVs) | `http://<any-node-ip>:30096` | NodePort, no DNS/TLS involved |

Native apps exist for basically every TV platform — Samsung Tizen, LG webOS,
Android TV / Google TV, Fire TV, Roku, Apple TV — plus iOS/Android and the
web UI. Point the app at either address. **Quick Connect** (enable in
Dashboard → General) is the TV sign-in you actually want: the TV shows a
6-digit code, you approve it from your phone's browser, no typing passwords
with a remote.

**Deliberately not behind Authelia.** The TV/phone apps speak the Jellyfin
API directly and cannot complete a forward-auth portal bounce. Jellyfin's own
account system is the gate — same posture as RomM's built-in login.

## Transcoding

The pod requires the `media.zachd/vaapi=true` node label and softly prefers
`zachd-ubuntu-1`; if that node fails, the RWO iSCSI config volume can detach
and follow it to `zachd-ubuntu-6`. Both nodes mount `/dev/dri` into the
privileged container, and both expose `renderD128` with render GID 992. Restore
the durable scheduling labels after rebuilding either node with:

`kubectl label node zachd-ubuntu-1 zachd-ubuntu-6 media.zachd/vaapi=true`

Dashboard → Playback → Transcoding → **VAAPI**, device `/dev/dri/renderD128`.
Enable hardware decode/encode for H.264 and HEVC, the common capability set.
Leave AV1 off because the older Vega 8 cannot decode it in hardware. Setting
`transcode.enabled: false` remains the CPU-only emergency fallback.

### HDR tone mapping (on since 2026-12-03)

About two dozen films are 2160p HDR10 or Dolby Vision. A client that cannot
show HDR (browsers, most phones, SDR TVs) gets a transcode, and without tone
mapping that transcode keeps the HDR signal values and plays grey and washed
out. `EnableTonemapping` is now on (algorithm `bt2390`, VPP tone mapping off).

On these AMD GPUs Jellyfin does it in Vulkan: VAAPI decode, `libplacebo` tone
map, VAAPI H.264 encode, all on the GPU. Tested on the Vega 8 with a 4K HDR10
HEVC remux to 1080p SDR H.264 at 8 Mbit/s: 35 fps, 1.48x realtime, no errors.
The 680M on ubuntu-6 is a newer RDNA2 part with better Vulkan support, but it
has not been tested.

Runtime setting in `encoding.xml`, not a chart value: check it after a
Jellyfin upgrade along with the hardware-acceleration settings below.

## Preferred audio and subtitle language

> Superseded on 2026-12-03 by [Audio and subtitle defaults](#audio-and-subtitle-defaults-2026-12-02):
> users now play the file's default track, which arr's `audio-defaults` job
> keeps on the original language. Kept for the history of the problem files.

The four existing accounts prefer English audio and subtitles as of 2026-10-15:
`AudioLanguagePreference: eng`, `PlayDefaultAudioTrack: false`, and
`SubtitleLanguagePreference: eng`. These are runtime user settings, not Helm
values; apply them to new accounts too. Preserve each user's other settings.
Some multilingual files put Italian first or mark Italian as the default,
including all ten episodes of *1883* and *Spider-Man: Brand New Day*. Preferring
English avoids those flags when an English track exists. Clients can still
override the server's selection or remember a manually selected track.

*Billy the Kid* season 1 has Spanish-default audio and an English track in
all eight episodes. The `masterncommander` account still selected Spanish on
a previously played episode despite its English preference. Setting
`RememberAudioSelections: false` for that account made the playback-info API
select English for all eight episodes. Other accounts retain their existing
remember-audio setting; subtitle memory and watch progress were not changed.

*Noroi: The Curse* was a separate issue: the MIRCrew filename claimed English
subtitles, but both embedded subtitle tracks were Italian. An English SRT
sidecar was added from the [SUBDL VXT WEBRip release](https://subdl.com/subtitle/sd23577/noroi-the-curse/english),
shifted 2.5 seconds earlier after comparing cue timing throughout the film,
then the item was refreshed. Jellyfin's playback-info API confirmed English
subtitles with Japanese audio for all four users; Spider-Man and an 1883
sample selected English audio.

Radarr and Sonarr now have `importExtraFiles: true` with
`extraFileExtensions: srt,ass,ssa,vtt` so future imports retain separate
subtitles. This does not fetch missing subtitles or guarantee that a release
actually contains the languages advertised in its name. Before-change account
and import configurations are backed up as `*-backup-*.json` in Jellyseerr's
`/app/config` volume.

## Playback: what actually happens to a stream

Worth knowing before chasing a playback bug, because the answer is rarely
"the GPU". Most of this library is x265 in MKV — a representative episode is
HEVC Main 10, EAC3 5.1, SRT subtitles. In a browser that fully determines the
path:

- **No browser plays MKV**, so every web session is repackaged to HLS fMP4 on
  the fly. This is unavoidable and has nothing to do with quality settings.
- HEVC video is **copied**, not re-encoded (`-codec:v:0 copy`).
- EAC3 5.1 *is* re-encoded, to stereo AAC, because no browser takes EAC3.
  (`-af volume=2` in the ffmpeg line is `DownMixAudioBoost`, not a bug.)

So the common case is a **DirectStream**: a remux plus an audio encode. The
GPU is never touched. `transcode.enabled` buys nothing for this content — it
earns its keep only on files that need a real video encode (burned-in
subtitles, bitrate-capped remote clients, codecs the client can't decode).

### Pause/resume stutter, and video freezing while audio keeps playing

One root cause, two symptoms. **Jellyfin does not keep one ffmpeg alive
across a seek.** It kills the process and starts a new one at the new offset,
and each restart re-probes the source with `-analyzeduration 200M -probesize
1G` — over NFS — before emitting a fresh fMP4 init segment. That is seconds
of dead air per restart, and the restarts come in bursts; six in eight
seconds is an ordinary-looking stretch of `/config/log/log_*.log`:

```
18:22:48  ffmpeg ... -start_number 0
18:22:50  Stopping ffmpeg process with q command
18:22:51  ffmpeg ... -ss 00:52:06.292 -start_number 303
18:22:52  ffmpeg ... -ss 00:51:14.157 -start_number 298
18:22:54  ffmpeg ... -ss 00:50:42.876 -start_number 295
```

On desktop that reads as stuttering. On the official iOS app it reads as
audio resuming without video: iPhone Safari has no MSE, so the app (a
WKWebView wrapper around the same web client) hands the `.m3u8` to native
AVPlayer, and AVPlayer handles a mid-stream discontinuity plus a new init
segment far less gracefully than hls.js does — the audio pipeline recovers,
the video decoder stays wedged.

Nothing server-side fixes this properly, because the restart is the design.
What fixes it is **a client that direct-plays the file** and never involves
ffmpeg at all:

| Client | Result |
|---|---|
| [Jellyfin Media Player](https://github.com/jellyfin/jellyfin-media-player) (desktop, mpv) | Direct play — MKV/HEVC/EAC3 as-is, instant seek |
| [Swiftfin](https://github.com/jellyfin/Swiftfin) (iOS) | Direct play **only on the VLCKit player** — see below |
| Browser / official iOS app | Always remuxed; restarts on every seek |

### Subtitles vanishing mid-playback, and missing in picture-in-picture

Also downstream of the remux. Note `-map -0:s` in the ffmpeg line: subtitles
are deliberately **excluded** from the stream and delivered as a separate
fetch, which the web client paints as an HTML overlay on top of the `<video>`
element.

Two consequences follow directly:

1. **They disappear on an ffmpeg restart** and don't come back — the player
   re-initialises and the subtitle track is not always re-attached. Made
   worse by lazy extraction: the first request for an embedded SRT shells out
   to ffmpeg to demux it to `/config/data/subtitles`, which measured **11
   seconds** over NFS here. Only 15 files are cached, so nearly every episode
   pays it.
2. **They can never appear in picture-in-picture.** iOS PiP promotes the
   video layer alone; an HTML overlay is not part of it. This is structural,
   not a setting.

Levers, cheapest first:

- **Extract sidecar `.srt` files** with [`extract-subtitles.sh`](./extract-subtitles.sh).
  There is no server-side setting for this — 10.11 has no "extract subtitles"
  scheduled task, and the per-library extraction options cover chapter images
  and trickplay only (`/config/root/default/*/options.xml`). Sidecars are read
  straight off disk with no ffmpeg in the path, so the 11-second stall and the
  race behind it are gone for every client at once, and unlike
  `/config/data/subtitles` they survive a config PVC rebuild. Audit mode is the
  default; see below for what a real run plans. Does nothing for PiP.
- **Always burn in subtitles when transcoding** (Dashboard → Playback). Makes
  subtitles pixels, so they cannot desync, vanish, or be dropped by PiP — the
  only route to subtitles *in* PiP, and the only option at all for the bitmap
  (PGS/VOBSUB) tracks that cannot become sidecars. The cost is real: video can
  no longer be copied, so every subtitled stream becomes a full VAAPI encode
  on one of the GPU nodes; the preferred
  `zachd-ubuntu-1` is already at ~87% CPU requested. The toggle does
  exist in this build (it is in the 10.11 web bundle), but there is an [open
  report that burn-in regressed in
  10.11](https://github.com/jellyfin/jellyfin-web/issues/7254), so confirm it
  fires before relying on it.
- **Swiftfin on the VLCKit player.** Renders subtitles inside the player, so
  both problems go away and so does the freeze — but it has no PiP at all.
  See below: on iOS this is a genuine either/or, not a straight upgrade.

#### What a sidecar run actually plans

Unfiltered, the library plans **~4,300 sidecars** — REMUX releases here carry
15 to 45 subtitle languages each, and one `.srt` per language is clutter in the
folder and noise in every track picker. So the script defaults to English only,
first track per language. On a 12-file sample that is 9 sidecars instead of 95.

**Budget the run by bytes, not by file count.** ffmpeg has to demux the whole
file to reach the subtitle packets — they are interleaved throughout a
Matroska, not seekable to — so cost tracks file *size*. Measured here: a 1.3GB
episode takes ~32s, a 22GB REMUX takes minutes. Across the 1.8TB library that
is roughly **12 hours of continuous NFS reads**, competing with playback on the
same mount and node the entire time.

So scope it rather than running it whole: `--path /media/tv/<show>` for a series
you are about to watch (FROM's 40 episodes are ~21 minutes), and `--max-gb` to
skip the movie remuxes — a 22-minute read to save an 11-second stall on a film
watched once is a bad trade, while a series you watch eight episodes of back to
back is a good one. Run it when nobody is watching.

Two things the audit surfaces that no setting can fix:

- **Bitmap subtitles.** 62 PGS/VOBSUB streams in those same 12 files. They are
  images, not text — they cannot become `.srt` at any quality. A file whose
  only English subtitle is PGS needs burn-in or nothing.
- **Duplicate unflagged tracks.** Several releases carry two English SRTs with
  neither `forced` nor `hearing_impaired` set — the *From* episodes are the
  case examined above, where track 3 is plainly the SDH variant (849 cues vs
  739) and the file says nothing about it. The script takes the first and
  reports the rest rather than guessing; `--all-tracks` includes them, suffixed
  by stream index.

### Swiftfin: subtitles wildly out of sync

Swiftfin offers two backends — **Swiftfin (VLCKit)** and **Native (AVPlayer)**
— and the choice decides everything here. AVPlayer cannot open MKV, so on the
native player a file that reports `SupportsDirectPlay: true` still gets
remuxed. From a real session (`Swiftfin iOS 1.6`, S01E01):

```
-map 0:0 -map 0:1 -map -0:s -codec:v:0 copy -codec:a:0 copy
-copyts -start_at_zero -f hls
```

Both streams copied — so the *only* reason for the remux is the container —
subtitles stripped (`-map -0:s`) and delivered externally, against a stream
muxed with `-copyts`. That combination is the well-known [subtitle desync on
transcoded/remuxed streams](https://github.com/jellyfin/jellyfin/issues/11825):
rock solid on direct play, drifting the moment the stream goes through the
HLS pipeline, and worse after every seek.

The obvious fix is **Settings → Playback → Swiftfin (VLCKit)**, which the
maintainers recommend anyway: VLCKit opens the MKV directly and reads the
*embedded* subtitle track, so no remux, no sidecar, no `-copyts`, no drift.

But it is not a free upgrade, because the two backends split the features
this library needs down the middle
([players.md](https://github.com/jellyfin/Swiftfin/blob/main/Documentation/players.md)):

| | Picture-in-picture | MKV direct play | SRT subtitles |
|---|---|---|---|
| Swiftfin (VLCKit) | ❌ | ✅ | ✅ |
| Native (AVPlayer) | ✅ | ❌ — always remuxed | ❌ |

The native player supports only CC_DEC, TTML and VTT, and its subtitle *track
selection* is documented as not working at all over HLS. So the desync was
never really a sync bug — SRT is simply not a supported path on that
backend.

That leaves two coherent setups, and no third:

- **VLCKit** — direct play, exact sync, subtitles work, zero server load.
  No picture-in-picture.
- **Native + burned-in subtitles** — PiP works *and* shows subtitles, because
  they are pixels in the video rather than a track AVPlayer has to render.
  Sync becomes structurally impossible to get wrong. The native player is
  already forcing a remux of every file here, so the marginal cost is turning
  that copy into a real VAAPI encode.

If you take the second: because track selection is broken on that backend,
select nothing in the client — set the subtitle language and mode ("Always")
in Dashboard → Users → *user*, so the **server** picks the track and burns it
without the client ever asking. And confirm burn-in actually fires first;
there is an [open report that it regressed in
10.11](https://github.com/jellyfin/jellyfin-web/issues/7254).

This fork in the road is temporary: Swiftfin is [collapsing the two players
into one](https://github.com/jellyfin/Swiftfin/issues/1853), an
`AVMediaPlayerProxy` driving an `AVPlayerLayer`, which should give VLCKit's
subtitle handling and AVPlayer's PiP together. Worth re-testing after that
lands rather than living with burn-in forever.

Worth ruling out while you're here, because these files invite the theory:
the episodes carry **two English SRT tracks** (indices 2 and 3) with
identical titles. They are not different timings — track 3 is simply the SDH
variant (849 cues vs 739, speaker labels added); both open at `00:00:00,613`
and close at `00:47:03,607`. Picking the "wrong" one costs you `[Narrator]`
tags, not sync.

### Remote clients, and why there is no bitrate cap (2026-12-14)

Remote viewers use `https://jellyfin.diemer.codes`. Caddy on the
`egress-sfo3` droplet (`infra/egress-droplet`) terminates TLS and proxies over
Tailscale to the `jellyfin-lan` NodePort (`:30096`, `externalTrafficPolicy:
Cluster`). `jellyfin.zachd.duckdns.org` is tailnet-only. Either way Jellyfin
sees a `10.42.x` source address, never the viewer's.

Dashboard → Networking → LAN networks is `192.168.4.0/24` only. Every client
therefore counts as **remote**, at home too, and `/System/Endpoint` returns
`IsInNetwork: false`. On its own that changes nothing: the global and every
per-user `RemoteClientBitrateLimit` are `0`. What it does do is make a per-user
"Internet streaming bitrate limit" take effect if one is ever set. Every user
must keep remote access allowed, or they are locked out.

**Don't reach for a cap when a remote iPhone "plays, then spins".** On
2026-12-13 `masterncommander` (official iOS app 1.8.0) reported exactly that.
An 8 Mbps cap was set on the theory that 27 Mbps transcodes outran the link.
The cap didn't help, and Caddy's access log (`/var/log/caddy/access.log` on the
droplet, JSON) disproved the theory:

- Each 3 s HLS segment (~650 KB) was delivered in ~0.07 s.
- `/Playback/BitrateTest` measured ~100 Mbps.
- The player went quiet for 10+ s at a time with segments already buffered.
- After a resume (`-ss 00:06:03`, ffmpeg restart) it fetched two segments and
  never asked for another.

That is the AVPlayer wedge from
[Pause/resume stutter](#pauseresume-stutter-and-video-freezing-while-audio-keeps-playing),
not bandwidth. The fix is the client: Swiftfin on the VLCKit player, which
direct-plays. A cap actively works against that, because it forces a
re-encode of any file above it, so it was removed.

To diagnose the next one, read Caddy's log before touching settings. Segment
`duration` near zero with gaps between requests means the client is stalling.
Long durations mean the network or the transcoder is the bottleneck.

The network setting and the user policies live in `/config` on the PVC, not in
this chart.

### Transcode cache growth

`EnableSegmentDeletion` is **off**, which is why `/cache` grows the way
`persistence.cacheSizeLimit` in `values.yaml` describes: with no throttling
and no deletion, ffmpeg races ahead and every finished segment is kept until
the session is reaped. Turning segment deletion on (Dashboard → Playback,
with `SegmentKeepSeconds` at its 720s default) bounds it to a rolling window
and is the lever the values comment is pointing at. The trade-off is that
seeking backwards past that window forces one of the restarts above.

## Upgrading to 12.0

Done 2026-09-11, `10.11.11` → `12.0` (Jellyfin skipped 10.12). Recorded
because this is **one-way**: the schema migrations rewrite `jellyfin.db` in
place, so `helm rollback` is not a recovery path — only a restore of the
`jellyfin-config` PVC from restic is. Take a fresh k8up `Backup` immediately
before, don't rely on the weekly `backup-media` schedule.

The order that worked:

1. One-off k8up `Backup` in `media`, wait for `Completed: Succeeded`.
2. `rm -rf "/config/plugins/Intro Skipper_*"` — upstream wants repo plugins
   gone before migrating.
3. Bump `image.tag` + `appVersion`, run `upgrade.sh`. The migrations ran in
   ~5s on a 6986-item library; total startup was 15s.
4. Fix the settings the migration resets (below), restart.
5. Reinstall Intro Skipper from the 12.0 line, restart.
6. `POST /Library/Refresh` — a full scan is mandatory, it is what restores
   auto-resolved alternate versions the migration drops.

**The migration silently resets hardware transcoding.** `encoding.xml` came
back with `HardwareAccelerationType: none` and `hevc` dropped from
`HardwareDecodingCodecs`; `VaapiDevice` and `EnableHardwareEncoding` were
preserved, so nothing looks wrong and no probe catches it — playback just
quietly falls back to CPU. Diff `encoding.xml` against the pre-upgrade restic
snapshot (`restic dump <snap> /data/jellyfin-config/config/encoding.xml`)
rather than trusting the UI. Restored by hand here.

`system.xml` also flips `EnableLegacyAuthorization` to `false`, which is
upstream's intent, not a bug — but it is what breaks old third-party clients,
along with the removal of the `/emby/*` and `/mediabrowser/*` routes and the
`?api_key=` query parameter. API calls now need
`Authorization: MediaBrowser Token="..."`. That is the knob to flip back if
something on the LAN stops authenticating.

Benign diffs, for the next person reading one: `EncoderPreset` nil → `auto`
(same meaning) and a new `SubtitleExtractionTimeoutMinutes`. The
`WebRootPath was not found: /wwwroot` warning at startup is also benign — the
web UI serves fine.

## Library

`/media/movies` and `/media/tv` on the NAS's existing `media` dataset. The
NFS export was created for this namespace (maproot=root, LAN-only, same shape
as democratic-csi's exports); the SMB `media` share is the same directory, so
anything dropped there from a desktop appears in the library too. First-run
wizard: add `/media/movies` as a Movies library and `/media/tv` as Shows.

### How new media actually shows up

Not through real-time monitoring, even though it's switched on for both
libraries. That's inotify against an NFS mount, and inotify doesn't see
writes from other NFS clients — which is every import, since Sonarr and
Radarr write to `/media` from their own pods.

What works instead:

1. **Sonarr/Radarr → Connect → Emby / Jellyfin** (`Update Library` on),
   pointed at `jellyfin.media.svc.cluster.local:8096` with a Dashboard → API
   Keys key. On import it POSTs the changed folder to
   `/Library/Media/Updated` and that path is rescanned inside a minute
   (`LibraryMonitorDelay`, 60s). This is the path that matters — see
   [`media/arr`](../arr/README.md#the-jellyfin-rescan-is-not-optional).
2. **Scheduled "Scan Media Library"**, set to every 1h (Jellyfin's default is
   12h). Backstop for files dropped straight onto the SMB share, which
   nothing announces. A full scan measures ~10s here, so the interval is
   cheap.

Both live in the config PVC, not in this chart — the API key is a runtime
secret and the task trigger is Jellyfin state, so neither is templated.
Rebuilding the config PVC from scratch means redoing both, and the symptom
if you forget is exactly the one that led here: the library only updates
when you scan by hand.

Metadata, artwork and watch state live in the 30Gi `truenas-iscsi` config
PVC (SQLite — same reasoning as RomM's DB), which k8up backs up by default.
The library itself is not a PVC and is never backed up from here.

## Skip intro / recap / credits

Jellyfin has had a native **Media Segments** API since 10.10 — timed regions
of type `Intro`, `Outro`, `Recap`, `Preview` or `Commercial` that clients turn
into a skip button. The server ships no *provider* for them, so the segments
have to come from a plugin.

[**Intro Skipper**](https://github.com/intro-skipper/intro-skipper) is the
one to use. It chromaprint-fingerprints the audio of every episode in a
series, finds the span they share, and writes it out as a segment — so it
covers recaps and end credits, not just the title sequence. Since 10.10 it no
longer patches the web UI, which is what used to make it break on every
upgrade.

Install (all runtime state, nothing to template). **The plugin repository is
dead** — `https://intro-skipper.org/manifest.json` now 308-redirects to the
GitHub org page, so the Dashboard catalog cannot see the plugin at all. It is
a manual install:

1. Pick the release for the server's line from
   [GitHub releases](https://github.com/intro-skipper/intro-skipper/releases) —
   tags are `<server line>/v<version>`, e.g. `12.0/v12.0.6.0` (targetAbi
   12.2.0.0) for this 12.2 server, `10.11/v1.10.11.x` for the old one. Within
   the 12 line each plugin release targets one server minor; check
   `targetAbi` in the 12 manifest
   (`intro-skipper/manifest@main/12/manifest.json`) before moving the server.
2. Unzip `IntroSkipper.dll` into `/config/plugins/Intro Skipper_<version>/` in
   the config PVC, alongside a `meta.json` carrying the plugin's stable guid
   `c83d86bb-a1e0-4c35-a113-e2101cf4ee6b` and a `targetAbi` the server
   satisfies. Copy the previous version's `meta.json` and edit it; it is the
   only place that guid is written down now.
3. Restart the pod and confirm `Loaded plugin: Intro Skipper <version>` in the
   log — a bad `targetAbi` shows up as silence, not an error.
4. Dashboard → Scheduled Tasks → **Detect and Analyze Media Segments**.
5. Per client, in its playback settings: *ask to skip* vs *auto skip*.

Three things to know before running it:

- **The plugin build is pinned to the server version** — the release line has
  to match the server line, and a mismatched build fails to load or crashes on
  startup. Renovate bumps `image.tag` here unattended, so a Jellyfin bump can
  silently strand the plugin; `renovate.json` labels those PRs
  `needs-plugin-check` for that reason. The ffmpeg requirement
  (jellyfin-ffmpeg 7.1.1-7+) is already satisfied by the official image.
- **The first analysis pass is a genuine CPU load**, on the node that is
  already ~87% CPU-requested and hosting talaria — and this pod has no CPU
  limit, deliberately (see `values.yaml`). Kick it off in an idle window;
  incremental runs afterwards are cheap.
- **Client support is uneven at the edges.** Web, Android, Android TV and iOS
  are fine. webOS auto-skips but [won't render the *ask to skip*
  button](https://github.com/jellyfin/jellyfin-webos/issues/272). Roku and
  Kodi don't auto-skip.

Everything lives in the config PVC, so it survives image bumps but not a PVC
rebuild — same caveat as the arr webhook and the scan interval above.

If the analysis cost is the objection,
[TheIntroDB](https://github.com/TheIntroDB/jellyfin-plugin) is a crowdsourced
provider that fetches known timestamps instead of computing them locally:
near-zero CPU, thinner coverage on obscure titles. The two compose — run both
and let Intro Skipper fill the gaps.

## Deleting media from the UI

The mount is **read-write** (`media.readOnly: false`), so Dashboard → a
title → Delete removes the files for real. Two things gate it, and both are
easy to trip over:

1. **The mount.** Read-only until Aug 2026; if delete fails with a
   permissions error after a chart change, check that *both* the volume and
   the volumeMount dropped `readOnly` — the volume's flag wins on its own.
2. **The user policy.** Jellyfin's "Allow media deletion" is off for every
   user by default (Dashboard → Users → *user* → Allow media deletion, and
   per-library beneath it). Since Jellyfin is deliberately not behind
   Authelia, this checkbox is the only thing standing between a household
   account and the library — grant it to the admin account only.

Deletion is immediate and permanent: no trash, no restore, and `/media` is
not backed up (re-acquirable by definition). It also does **not** tell
Sonarr/Radarr anything — the series/movie stays monitored there and gets
re-downloaded on the next search. To actually be rid of something, delete it
in Sonarr/Radarr instead (or afterwards), which removes the file *and* stops
the automation chasing it.

### GPU containment

Install `infra/gpu-devices` before this chart. Jellyfin requests a render-device
slot, runs as UID 1000 with no Linux capabilities, and cannot gain privileges.
The writable media library remains intentional so authorized UI deletion still
works; device isolation does not make those files read-only.

## Audio and subtitle defaults (2026-12-02)

All four users had "Preferred audio language: English" with "Play default
audio track regardless of language" off, so Jellyfin picked an English **dub**
whenever a foreign film carried one. Every user is now set to:

- Play default audio track regardless of language: **on**
- Subtitle mode: **Smart**, preferred subtitle language English

Applied to all four accounts on 2026-12-03 through `POST /Users/{id}/Configuration`
(the whole configuration object read back, with only those fields changed),
using the API key Jellyseerr already holds in its `settings.json`.

So foreign films play in their original language with English subtitles, and
English films play without subtitles. This depends on files flagging the
original audio as default, which arr's `audio-defaults` CronJob maintains
(media/arr/README.md). These are per-user settings in Jellyfin's database; a new
user starts with Jellyfin's defaults and needs the same two settings.

Exception, at the owner's request (2026-12-06): `zachd` uses subtitle mode
**Always**, so English subtitles come on for English films too, whenever the
file has an English track. Bazarr fetches English sidecars only for
non-English audio, so an English film is subtitled only if the release carries
English subtitles. If those are image-based (PGS), clients that can't draw
them make Jellyfin burn them in, which is a full transcode.
