# Red-team engagement — public ingress surface

**Date:** 2026-12-05 (remediation 2026-12-06) · **Author:** Zach Diemer (self-directed) · **Status:** G1/ST1/G3 fixed & deployed; J1 accepted/monitor; external black-box pass pending
**Companion to:** [`audit-2026-10-23.md`](audit-2026-10-23.md) (gray-box baseline). This doc
is the *external, black-box* half: prove which of the baseline's unverified gaps a
real internet attacker can reach and chain.

All targets below are derived from the tracked configs in this repo as of the date
above (DO Terraform, the egress/whatnow Ansible, the cloudflared chart, per-app
`ingress.cloudflareHosts`, `infra/duckdns` mode). Where the live config can drift
from the repo (the Cloudflare dashboard hostname→service map, the DO firewall,
Tailscale grants) it is called out as **verify live**.

---

## Executive summary (as of 2026-12-05)

**Bottom line.** The internet-facing attack surface is far smaller than the ~50 `*.zachd.duckdns.org`
hosts imply — that wildcard is CGNAT/tailnet-only. Real external exposure is **three fronts**: the
**SFO3 droplet** (Jellyfin, Minecraft, coturn), the **whatnow droplet** (Cloudflare-range-locked), and
the **Cloudflare tunnel** (the `diemer.codes` / `talaria.deals` HTTP apps). Across the web apps
assessed, **no unauthenticated internet-reachable critical has been confirmed**: the two live SSRFs
found are both **contained to public IPv4 by egress policy**, and the one genuinely-public unauth
candidate (Jellyfin) is **now verified and largely contained** (J1 — Medium). Everything here is derived from
**source, config and live cluster state — nothing has been exploited**; the external black-box run
(`recon-external.sh` under the ROE) is still pending.

| ID | Host / component | Severity | Status |
|---|---|---|---|
| J1 | **Jellyfin 12.2 — CVE-2026-119549 (SVG gzip-data-URI SSRF, no fix published)** | **Medium** | **ACCEPTED / MONITOR (2026-12-06).** No self-service registration, no signup plugin, `/Users/Public` empty → no anonymous path; trigger needs an admin-created account. No upstream patch. Network-SSRF leg egress-contained; residual *authed* local-file-read + mem-DoS. Action: don't share accounts loosely, bump the pin when a patch ships |
| G1 | gamedex `/api/img`,`/api/manual` SSRF (redirect-follow + DNS-rebind) | Low–Med | **FIXED & DEPLOYED (2026-12-06).** Pin the validated IP + re-vet every redirect hop (`allow_redirects=False`). gamedex#30 → v1.89.6 (rev 644), verified live, pinned selfhosted#118 |
| ST1 | Stirling `/api/v1/convert/url/pdf` SSRF (CVE-2026-71270, no fix published) | Low | **FIXED & DEPLOYED (2026-12-06).** Endpoint removed via `ENDPOINTS_TOREMOVE=url-to-pdf`. selfhosted#119 (rev 11), verified (`/convert/url/pdf` → 403). Still Authelia-gated + egress-contained underneath |
| G2 | gamedex `/api/enrichment` unauth queue abuse | Low | **FIXED & DEPLOYED (2026-12-24).** Reads stay public; only a signed-in session can queue/reprioritise the crawl; ≤500 keys of ≤300 chars per call (422 otherwise). gamedex#136 (closes gamedex#123) → v1.92.19 (rev 668), verified live (anon read 200, 501 keys 422), pinned with this release |
| G3 | smite (smitele-bot-web) live & fully unauth | Low | **FIXED & DEPLOYED (2026-12-06).** `ingress.zachd/public-unauthenticated: "true"` added. smitele-bot#27 (rev 117), verified live, pinned selfhosted#120. "web.enabled drift" was by-design (enablement lives in the op-backed `values.local`) — no change needed |

**Cleared on version/config:** Jellyseerr `seerr v3.5.2` (past CVE-2026-27707), RomM `5.4.1` (CVEs
pre-5.x + behind forward-auth), Stirling CVE-2026-119342 (fixed 2.13.2), gamedex writes (all
`require_admin`), `POST /api/nas` (token-gated, fails shut).

**What's working — defense-in-depth validated:** `application-isolation` egress policies are applied
**uniformly (8/8 games-ns apps)** and single-handedly knock both SSRFs from High to Low by blocking
metadata/tailnet/LAN/cluster; the DuckDNS→tailnet cutover removes ~50 hosts from the internet; coturn
is tightly locked (long-term creds + full private/metadata/tailnet peer denylist); the whatnow origin
accepts only Cloudflare ranges.

**Remediation (closed out 2026-12-06)**
1. **gamedex (G1) — DONE.** `assetcache._fetch` now resolves each hop once, requires every answer
   public, and dials that pinned IP through a per-hop adapter that keeps the real hostname for Host /
   SNI / cert verification; redirects are followed by hand with `allow_redirects=False`, re-vetting
   each `Location` (cap 5). Unit suite in `tools/tests/assetcache_ssrf.py` wired into CI.
   gamedex#30 → v1.89.6, deployed, verified live (legit images proxy; `169.254.169.254`/`10.0.0.1`
   refused), pinned selfhosted#118.
2. **Stirling (ST1) — DONE.** CVE-2026-71270 has no upstream fix; the url→PDF endpoint is removed
   outright via `ENDPOINTS_TOREMOVE=url-to-pdf` (the env var is `…TOREMOVE`, no underscore — verified
   against the running 2.14.3 `settings.yml` `endpoints.toRemove`). selfhosted#119, deployed, verified
   (`POST /api/v1/convert/url/pdf` → 403; sibling converters + health intact). Authelia forward-auth +
   egress containment remain underneath.
3. **smite (G3) — DONE.** `ingress.zachd/public-unauthenticated: "true"` added to the web ingress
   (benign read-only status page). smitele-bot#27, deployed, marker verified live on both hosts,
   pinned selfhosted#120. The "web.enabled repo/prod drift" turned out to be **by design**: web /
   matchData / snapshot are enabled in the op-backed `values.local` (which carries the NAS secrets they
   `required`-gate on), while the tracked `values.yaml`/`.example` correctly default them off — no
   committed-values change needed.
4. **Jellyfin (J1) — ACCEPTED / MONITOR.** No patch exists for CVE-2026-119549 (≤12.4). Confirmed
   there is **no anonymous path**: no self-service registration, no signup plugin, `/Users/Public`
   empty — the exploit needs an admin-provisioned account. Residual is an *authed* local-file-read +
   mem-DoS for an account-holder. Actions: keep account sharing tight, and bump the image pin when
   upstream patches. Optional controlled-canary repro on the external pass.
5. **gamedex rule-4 marker — DONE.** gamedex's own public ingress lacked the
   `ingress.zachd/public-unauthenticated` marker too (deliberately public-read, no forward-auth in
   front). Added it (gamedex#31), deployed as helm revision 645, marker verified live on the Ingress
   object with `games.diemer.codes` still 200; pinned selfhosted#123. Image unchanged (v1.89.6).
6. **Still open:** the external black-box pass
   (G2 was fixed 2026-12-24: gamedex#136, v1.92.19, rev 668). The black-box pass
   (`recon-external.sh` from an off-tailnet VPS) is still pending — it turns the remaining code/config
   hypotheses into confirmed findings, incl. the forward-auth bypass test (**C3**) and the
   direct-origin checks.

---

## 1. The surface, in one paragraph

The home network forwards **no inbound ports** and `*.zachd.duckdns.org` resolves to a
CGNAT Tailscale address (`infra/duckdns` `updater.mode: tailnet`), so the ~50 DuckDNS
hosts are **not internet-routable** and are out of scope for the external phase. Everything
an internet attacker can touch arrives through exactly **three** fronts, all off-prem:

1. **`homelab-sfo3` DigitalOcean droplet — `147.182.206.23` (SFO3).** The only box taking
   raw public packets. Terminates TLS for Jellyfin (Caddy), relays Minecraft (HAProxy),
   runs a TURN server (coturn). **It is also a Tailscale node and the cluster's egress
   exit** → highest-value target (foothold = tailnet pivot).
2. **`whatnow` DigitalOcean droplet — `64.227.0.147`.** Serves the Whatnow app; origin is
   firewalled to **Cloudflare IP ranges only**, so it's reachable only *through* Cloudflare.
3. **Cloudflare Tunnel** (in-cluster `infra/cloudflared`, outbound-only) → cluster **Traefik**.
   Fronts the HTTP apps on `diemer.codes` / `talaria.deals` / `rachelfreeman.art`. CF edge
   terminates TLS and hides the origin IP.

---

## 2. Rules of engagement

**Authorization.** All targets are owned by the operator; this is self-directed testing of
own infrastructure. No third-party systems are in scope (see "must not touch").

**Vantage point — mandatory.** Test from a **true external host** (throwaway VPS / cloud
shell / phone on cellular with tailnet off). **Do NOT test from the `claude-workspace`
pod or any tailnet device** — they sit on the private side and can reach the tailnet-only
DuckDNS wildcard that no external attacker can, which produces a falsely alarming map.

**Must not touch / hard stops:**
- **Never actively probe Minecraft `:25565`.** A single TCP connection wakes the autopaused
  production JVM — a scan is itself a self-inflicted availability hit. Reason about 25565
  from config only. (Repeated from `provider-iac/README.md`.)
- **No DoS / stress / flood / amplification tests** against any target. These are live services
  (friends' Minecraft, a real brokerage view elsewhere on the stack, etc.), and the rate
  meters below will ban your source anyway. Connection-exhaustion limits are already proven
  in config — don't re-demonstrate by exhausting them.
- **TURN tests must target only sinks you control.** Verifying coturn's peer-denylist is fine
  (allocate toward your own tailnet/metadata IPs and confirm refusal). Relaying to arbitrary
  third-party IPs is attacking *others* — out of scope.
- **No destructive or stateful changes:** no credential rotation, no config writes, no
  `helm`/`ansible`/`tofu apply`, no account/DNS/firewall edits during the engagement.
- **Do not attack Cloudflare or DigitalOcean themselves** — stay within your own zones/droplets.
- **Real exploitation of a pivot is gray-box only.** To assess blast radius, SSH into the
  droplet as yourself and enumerate reachable tailnet peers; do **not** chain an actual
  remote exploit into live cluster nodes.

**Expect to get banned, and pre-stage recovery.** Each droplet runs its own CrowdSec +
firewall-bouncer and nftables rate meters; the SFO3 box will ban your scanning source. Before
starting: have a second source IP ready, and a tailnet path to run `cscli decisions delete`
to un-ban yourself. SSH is operator-CIDR-locked at the DO firewall, so don't lock out your
own management path.

**Coordinate timing.** Announce a window; avoid clashing with the trading agent's market
hours and anyone actually playing on the Minecraft server.

---

## 3. Target list

### A. `homelab-sfo3` droplet — `147.182.206.23` (PRIMARY)

Two enforcement layers in front of every service: the **DO cloud firewall** (outermost) and
the **host nftables** `inet egress` table (`policy drop`, with per-source rate meters).

| Public port | Service on box | Backend (over tailnet) | DO firewall src | Host nftables meter |
|---|---|---|---|---|
| TCP 443 | Caddy (`jellyfin.diemer.codes`, real LE cert) | `media_nodes:30096` (Jellyfin NodePort), lb `first`, `fail_duration 30s` | `0.0.0.0/0,::/0` | 240/min burst 120 per src |
| TCP 80 | Caddy (ACME + redirect) | — | `0.0.0.0/0,::/0` | shares the 80/443 meter |
| TCP 25565 | HAProxy TCP passthrough (`minecraft.diemer.codes`) | `minecraft_nodes:25565`, `balance first` | `0.0.0.0/0,::/0` | 30/min burst 20 per src |
| UDP 3478 | coturn STUN/TURN (`turn.diemer.codes`) | relays to public peers only | `0.0.0.0/0,::/0` | (no meter) |
| UDP 49152–49500 | coturn media relay range | — | `0.0.0.0/0,::/0` | (no meter) |
| TCP 22 | SSH | — | **operator CIDRs only** | 10/min burst 5 per src; tailnet always allowed |
| TCP 3129 | squid (egress proxy) | — | **not public** — `iifname tailscale0` only | — |

**Edge controls already in place (what you're testing *through*):**
- HAProxy stick-table: reject at **8 concurrent** / **30-new-per-min** per source IP.
- coturn: `lt-cred-mech` (long-term credential auth required; no anonymous allocations),
  `realm=turn.diemer.codes`, user `cloudgame`, **`denied-peer-ip` covers all RFC1918 +
  `100.64.0.0/10` (tailnet) + `169.254/16` (metadata) + loopback + IPv6 ULA/link-local**,
  `no-multicast-peers`, `max-bps=1000000`, `user-quota=30`, `total-quota=40`, `no-tls`/`no-dtls`.
- Host nftables **output** chain pins each service UID to exactly its backend
  (`caddy→media_nodes:30096`, `haproxy→minecraft_nodes:25565`), drops private4/6 +
  link-local for the service UIDs, and drops all other `tailscale0` egress. **Root is not so
  constrained** — see pivot note.
- Its own CrowdSec + crowdsec-firewall-bouncer (parsers: linux, sshd, caddy, haproxy).

**Priority tests (external):**
- **A1 — Jellyfin pre-auth (TCP 443).** Pinned **`jellyfin/jellyfin:12.2`**, **no forward-auth**
  by design (native apps can't answer an HTML login) — the whole Jellyfin API faces the
  internet behind only Jellyfin's own accounts + Quick Connect. Highest-value public web
  target. **Full CVE list + exact probes in [Appendix 1](#appendix-1--jellyfin-pre-auth-pack).**
- **A2 — Caddy XFF handling.** Caddy sets `X-Forwarded-For {remote_host}` to Jellyfin.
  Verify it **overwrites** (not appends) so a client-supplied XFF can't spoof the client IP
  Jellyfin trusts for "known proxies" / logging.
- **A3 — coturn denylist holds.** With valid creds, allocate toward a tailnet `100.x` and
  `169.254.169.254`; confirm **both refused**. Confirm no anonymous allocation. (Controlled
  sinks only — see ROE.)
- **A4 — SSH/firewall from a non-operator IP.** Confirm `:22` is filtered and only
  `80/443/25565(config-only)/3478/49152-49500` answer. Verify no extra listeners.
- **A5 — DO metadata reachability.** If any SSRF surfaces (A1), confirm `169.254.169.254`
  is unreachable from the Caddy/service UID (nftables says it is — prove it).
- **A6 — tailnet pivot (gray-box).** Audit **P2** flags the Tailscale grant restriction as
  *planned, not applied* ("No live grant change or tag migration has been performed yet").
  From the droplet as yourself, enumerate what tailnet peers/ports are actually reachable vs.
  the intended `media_nodes:30096` + `minecraft_nodes:25565`. **verify live.**

### B. `whatnow` droplet — `64.227.0.147`

| Public port | DO firewall src | Notes |
|---|---|---|
| TCP 80 | **Cloudflare ranges only** | Caddy, origin for Whatnow via CF |
| TCP 443 | **Cloudflare ranges only** | " |
| TCP 22 | operator CIDRs only | |
| ICMP | internet | |

- **B1 — direct-to-origin bypass.** Confirm `64.227.0.147:443` refuses a direct (non-CF)
  request, i.e. the CF-range lock actually holds end-to-end. A working
  direct-origin hit would let an attacker skip the CF WAF. (Audit called direct-origin
  rejection a thing to re-test after firewall changes.)
- **B2 — app surface** behind CF: running tag `v1.0.152` → CVE/dep match, auth posture.

### C. Cloudflare Tunnel HTTP apps (CF edge → Traefik)

Posture resolved from each chart's ingress annotations against `infra/ingress-policy` rule 4:
every published host must carry *either* a forward-auth / basic-auth middleware *or* an explicit
`ingress.zachd/public-unauthenticated: "true"` marker. **verify live** against the tunnel's
dashboard hostname→service map (lives in Cloudflare, not this repo).

**Posture legend:**
- **FWD-AUTH** — Authelia forward-auth at the edge; an unauthenticated request is bounced to the
  Authelia login. Attack surface ≈ Authelia + any middleware bypass.
- **BASIC** — HTTP basic-auth at the edge (a shared password).
- **APP-AUTH** — edge is open (`public-unauthenticated`); the app's own login/bearer is the only
  gate. Attack surface = the app itself, directly.
- **OPEN** — no auth anywhere, by design (static site / read-only content).
- **⚠ GAP** — no edge marker at all (neither a middleware nor `public-unauthenticated`): the
  rule-4 "answer" was never given. Allowed today only because rule 4 is `Warn/Audit`, not `Deny`.
  Behaves as APP-AUTH, but nobody decided — and if the app has no auth of its own, it's OPEN.

| Public host | App (chart) | Edge posture | What the attacker faces |
|---|---|---|---|
| `pdf.diemer.codes` | Stirling-PDF (`docs/stirling-pdf`) | **FWD-AUTH** | Authelia login |
| `romm.diemer.codes` | RomM (`games/romm`) | **FWD-AUTH** (public host split out via `auth.forwardAuth.publicOnly`; tailnet host uses app login) | Authelia login |
| `retro.diemer.codes` | cloud-game (`games/cloud-game`) | **BASIC** (one shared "friends" password) | basic-auth prompt; WebRTC media is a *separate* UDP path to a tailnet ICE IP |
| `auth.diemer.codes` | Authelia (`auth/authelia`) | **OPEN** — it *is* the IdP | the Authelia login surface itself |
| `requests.diemer.codes` | Jellyseerr (`media/jellyseerr`) | **APP-AUTH** | Jellyseerr login |
| `rachelfreeman.art` | rachel-freeman (`web/rachel-freeman`) | **APP-AUTH** (Payload CMS) | public site open; `/admin` = Payload login |
| `talaria.deals` | talaria (`web/talaria-deals`) | **APP-AUTH** (talaria owns its auth) | talaria's own auth |
| `homes.diemer.codes` | apartment-watch (`web/apartment-watch`) | **APP-AUTH** | **deprecated per audit — confirm live/retire first** |
| `games.diemer.codes` | gamedex (`games/gamedex`) | **⚠ GAP → APP-AUTH** | no edge gate, but gamedex has a single-admin session cookie on all writes. **Unauth SSRF in `/api/img`+`/api/manual` → [Appendix 2](#appendix-2--gamedex-unauthenticated-surface).** |
| `smite.diemer.codes` | smitele-bot web (`discord/smitele-bot`) | **GAP (LIVE) — benign** | HTTP 200 via CF, fully unauth, but read-only (JSON snapshots + SPA; no writes/fetch/traversal). Resolved — see G3. |
| `map.diemer.codes` | BlueMap (`minecraft/bluemap-ingress`) | **OPEN** | read-only world map (leaks base coords / layout) |
| `luke.diemer.codes` | luke-birthday (`web/luke-birthday`) | **OPEN** | static site |
| `old.diemer.codes` | old diemer.codes (`web/old-diemer-codes`) | **OPEN** | static site |

**Correction to the scoping pass:** `diemer.codes` / `www` is **NOT currently CF-published** —
`web/diemer-codes` has `cloudflareHosts: []` and serves only `diemer.zachd.duckdns.org` (tailnet).
Its forward-auth annotation is moot externally. The apex joins `cloudflareHosts` only when the
phosphor redesign launches — re-scope then.

**Edge chain:** CF edge (TLS + whatever WAF/rate-limit the CF plan provides) → cluster Traefik
`websecure` entrypoint (`edge-ratelimit` + `crowdsec-bouncer` middlewares) → the per-host
middleware above. On this path `CF-Connecting-IP` is authoritative (CF overwrites it), so the
rate-limit buckets can't be spoofed here.

**Priority tests:**
- **C1 — the two ⚠ GAP hosts (`games.`, `smite.`) — highest interest.** No edge auth was decided.
  Enumerate what each app exposes unauthenticated (gamedex API/admin; smitele-bot web surface).
  Proving exposure here is the concrete argument for flipping ingress-policy rule 4 to `Deny`.
- **C2 — APP-AUTH login strength.** Jellyseerr, talaria, rachel-freeman `/admin`: default creds,
  auth-bypass CVEs, account enumeration, and unauth API endpoints that skip the login page.
- **C3 — FWD-AUTH bypass.** For `pdf.`/`romm.`: can any path reach the backend without the
  Authelia round-trip (path normalization, websocket upgrade, a route the middleware misses)?
  Confirm forward-auth attaches to *every* router of the host, not just `/`.
- **C4 — BASIC (`retro.`):** basic-auth strength, and whether the separate WebRTC UDP worker
  path exposes anything pre-auth.
- **C5 — OPEN hosts:** info-leak only. `map.diemer.codes` reveals Minecraft base coordinates /
  layout — a soft recon win, not a vuln.
- **C6 — direct-origin reachability.** Confirm no leaked origin IP (historic DNS, cert
  transparency, SSRF) lets an attacker bypass CF and hit Traefik directly.
- **C7 — CVE pass** on each app's running version (separate deliverable).

### D. Out of scope for the external phase (tailnet-only)

Reachable only from the tailnet; test in a later **insider/lateral** phase, not externally:
- All `*.zachd.duckdns.org` (~50 hosts) — CGNAT via `duckdns mode: tailnet`.
- Jellyfin (`:30096`) and Minecraft (`:25565`) NodePorts directly on cluster nodes' tailnet IPs.
- squid `:3129` on the SFO3 droplet.
- The `CF-Connecting-IP` / `X-Forwarded-For` spoofing of Traefik's rate-limit & IP trust
  (only reachable by someone already on the tailnet, since the direct Traefik path is CGNAT).

---

## 4. Which baseline gaps this engagement should settle

From `audit-2026-10-23.md`, the externally-relevant unverified items:
- **P1** — DO cloud firewall never verified from outside → **A4, B1**.
- **P2** — egress-droplet Tailscale grant not constrained/applied → **A6** (the big one).
- **C6** — NodePort audiences undocumented; "don't infer exposure from a NodePort" → confirm
  30096/25565 are *not* directly reachable off-tailnet (part of D, cross-checked from A).
- **S1** — dependency/CVE backlog (Jellyfin, apps) → **A1, B2, C3**.

---

## 5. Tooling

- **`recon-external.sh`** (this directory) — the external black-box sweep: DNS, L7 (httpx),
  nmap of the two droplet IPs (25565 excluded, throttled), coturn STUN, testssl, direct-origin
  bypass, and the Jellyfin GET probes below. Run it from the external VPS, not the workspace pod.
  Active phases are gated behind `RECON_CONFIRM=1`.

## 6. Findings log

_(append as the engagement runs: ID · target · severity · repro · evidence · status)_

| ID | Target | Severity | Finding | Status |
|---|---|---|---|---|
| G1 | `games.diemer.codes` `/api/img`, `/api/manual` | **Low–Medium** (contained) | **Unauth SSRF** — redirect-follow + DNS-rebinding past `assetcache.ok_url()`, fetched bytes reflected to caller. **Live egress NetworkPolicy confines it to public IPv4 + RomM/ntfy/own-pods; metadata, tailnet, LAN and the cluster pod/service CIDRs are all blocked** → no internal pivot. Residual = unauth open image/PDF proxy (origin laundering). See [Appendix 2](#appendix-2--gamedex-unauthenticated-surface). | **contained — confirmed vs live policy 2026-12-05**; still fix redirect/rebind for defense-in-depth |
| G2 | `games.diemer.codes` `/api/enrichment` | Low | Unauth `POST` queues enrichment crawl for arbitrary keys (rate-limited) — minor abuse/amplification surface. | fixed (v1.92.19) |
| G3 | `smite.diemer.codes` (smitele-bot-web) | **Low / by-design** | Live & fully unauth, but the app (`src/web/serve.py`, aiohttp) is **read-only**: it serves JSON snapshot files (status/players/stats, written by a separate CronJob off a read-only mount) + the SPA bundle + rendered og/icon PNGs. **No writes, no outbound fetch/SSRF, no DB, path traversal guarded** (`normpath` + `commonpath`), the `{name}` param is an in-memory string match only. Nits: `/healthz` and `/api/meta` disclose internal filesystem paths (cosmetic). | **resolved 2026-12-05 — benign read-only; rule-4 edge gap is real but the data is intended-public** |
| ST1 | `pdf.diemer.codes` Stirling `/api/v1/convert/url/pdf` | **Low** (auth-gated + contained) | CVE-2026-71270 SSRF — no published fix, endpoint enabled in the `-fat` image. But Stirling has no app login (Authelia forward-auth is the only gate) and the live `stirling-pdf-application-egress` confines the pod to public IPv4 (metadata/tailnet/LAN/cluster all blocked). Residual = an *authenticated* open website-to-PDF proxy. | **contained — confirmed vs live policy 2026-12-05**; drop the endpoint (`ENDPOINTS_TO_REMOVE`) + confirm upstream fix |
| J1 | `jellyfin.diemer.codes` CVE-2026-119549 (SVG gzip-data-URI SSRF) | **Medium** | Affects ≤12.4 incl. 12.2, **no published fix** (bypasses the 12.0 SVG-SSRF patch). Plant via `POST /UserImage` (needs a Jellyfin account); render/trigger is unauth (`GET /UserImage`). **Network-SSRF leg contained** to public IPv4 by `jellyfin-application-egress` (metadata/tailnet/LAN/cluster blocked); the **local-file-read** (pod /config secrets + /media) and **memory-exhaustion** legs are NOT egress-gated. | **verified vs live egress 2026-12-05**; confirm no open registration; no upstream patch yet |

---

## Appendix 1 — Jellyfin pre-auth pack

**Target.** `https://jellyfin.diemer.codes` (public) → **Caddy on the SFO3 droplet** → tailnet →
Jellyfin **NodePort `:30096`** on `media_nodes`. (Not via Cloudflare — deliberate, to dodge CF's
free-plan video ToS.) Tailnet-phase equivalents: `jellyfin.zachd.duckdns.org`, `http://<node>:30096`.

**Version.** `jellyfin/jellyfin:12.2` — floating `12.N` tag (the 12.0 line released 2026-09-08;
`renovate.json` holds it `<12.3` so the Intro Skipper plugin build keeps loading). Confirm the
exact build-stamped version live via `/System/Info/Public`.

**Auth model.** **No Authelia forward-auth** (`media/jellyfin/values.yaml` sets this deliberately —
TV/phone/desktop apps speak the API and can't answer an HTML login bounce). Jellyfin's own accounts
+ Quick Connect are the *entire* gate, so every API route is internet-exposed and only per-endpoint
auth protects it. **Blast-radius note:** an SSRF/file-read fires from the **Jellyfin pod on a cluster
node**, so its reach is that pod's cluster/tailnet egress — *not* the droplet's locked-down nftables.
Cross-reference audit **C2** (does the jellyfin namespace have an egress NetworkPolicy?).

**CVEs to validate against 12.2.** 12.2 is a late-2026 release, newer than this analysis could
confirm from memory — **verify every row against the official advisories**
([jellyfin/jellyfin GHSA](https://github.com/jellyfin/jellyfin/security/advisories)) before relying on it.

| CVE / advisory | Class | Auth | Affected range | Status vs 12.2 |
|---|---|---|---|---|
| [CVE-2026-119549](https://app.opencve.io/cve/CVE-2026-119549) | **SSRF** — SvgSecurityValidator bypass: gzip-compressed SVG in a non-SVG image data URI, uploaded via `POST /UserImage`, rendered via `GET /UserImage` | **triggerable UNAUTH** | through **12.4** | **likely AFFECTED, no fixed version found — treat as live** (CVSS 7.1) |
| [CVE-2026-35033](https://www.sentinelone.com/vulnerability-database/cve-2026-35033/) | **Arbitrary file read** via ffmpeg argument injection | **UNAUTH** | unclear in sources | **VERIFY** — if it applies, pre-auth file read = critical |
| [CVE-2026-126499](https://panop.io/threat-heartbeat/CVE-2026-126499/) / GHSA-6828-77c9-hqjm | Path traversal, unauth library endpoints | unauth | **before 12.0** | should be **FIXED** in 12.2 — confirm not regressed |
| base-image (libexpat / curl / libpcre2) | OS libs in the container image | n/a | image-dependent | low; not Jellyfin flaws |

**Safe recon probes (GET, no exploitation).** Run from the external VPS (also wired into
`recon-external.sh` phase `jellyfin`):

```bash
BASE=https://jellyfin.diemer.codes
curl -sS  $BASE/System/Info/Public | jq .   # version, server name, OS, startup state (unauth by design)
curl -sS  $BASE/System/Ping                 # liveness
curl -sS  $BASE/Users/Public | jq .         # USER ENUMERATION if enabled — finding if it lists users
curl -sS  $BASE/QuickConnect/Enabled        # Quick Connect on? (an auth vector)
curl -sS  $BASE/Branding/Configuration      # unauth login-page message/branding
curl -si  $BASE/System/Info                 # MUST be 401 — data here unauth = finding
curl -si  $BASE/System/Logs                 # MUST be 401
curl -si  $BASE/Items                        # MUST be 401 without a token
```

Expected: `/System/Info/Public`, `/Users/Public`, `/QuickConnect/Enabled`, `/Branding/*` answer
unauth (by design); `/System/Info`, `/System/Logs`, `/Items` must be `401`. Anything in the second
group that returns data unauthenticated is a finding. `publishedServerUrl` is a *tailnet* URL
(`jellyfin.zachd.duckdns.org`) — note whether autodiscovery responses leak it to external clients.

**X-Forwarded-For overwrite (doc test A2).**

```bash
curl -si $BASE/System/Info/Public -H 'X-Forwarded-For: 1.2.3.4'
```

Caddy is configured `header_up X-Forwarded-For {remote_host}`. Confirm Jellyfin logs *your* real IP,
not `1.2.3.4` (i.e. Caddy overwrites rather than appends) — otherwise a client can spoof the source
IP Jellyfin trusts for its "known proxies" / rate logic. Verify in Dashboard → Activity in a
credentialed phase.

**Exploit phase — opt-in, controlled sinks only (ROE).**
- **CVE-2026-119549 (SSRF):** confirm `POST /UserImage` accepts the crafted gzip-SVG data URI
  **unauthenticated**, then that `GET /UserImage` fetches a **canary you control**
  (interactsh / Burp Collaborator / your own listener). A canary hit proves the unauth SSRF.
  **Do NOT point it at `100.64.0.0/10` (tailnet) or `169.254.169.254` (metadata)** — that's an
  actual intrusion into live infra; assess that internal reach **gray-box** instead (from the pod).
- **CVE-2026-35033 (file read):** only if it validates against 12.2, and only against a benign,
  world-readable path to demonstrate — never read secrets.

### Verification (2026-12-05)

**CVE-2026-119549 applies to 12.2, and there is no fix.** It affects Jellyfin **through 12.4** — the gzip-compressed-SVG-in-a-data-URI trick bypasses the SVG-SSRF fix that shipped in 12.0 ([GHSA-cf3c-8m59-2vhx](https://github.com/jellyfin/jellyfin/security/advisories/GHSA-cf3c-8m59-2vhx) was that earlier, pre-12.0 issue) — and **no patched version is published**, so upgrading is not an option yet. CVSS 7.1. Mechanism: plant a crafted profile image via `POST /UserImage` (**requires a Jellyfin account** — that endpoint authenticates), then the payload fires on the **unauthenticated** `GET /UserImage` render. Three impact legs: (a) network SSRF to internal URLs, (b) local image-file read, (c) memory exhaustion.

**Egress scoped (live).** `jellyfin-application-egress` (media ns) is the same contained shape as gamedex/Stirling — DNS, its own pods, the squid egress-proxy, and `0.0.0.0/0` **except** the nine private ranges (`10/8`, `100.64/10` tailnet, `169.254/16` metadata, RFC1918, loopback, multicast, reserved); no IPv6. **This contains leg (a):** the network SSRF can reach only public IPv4 — metadata, tailnet, LAN/NAS and the cluster pod/service CIDRs are all blocked. **It does NOT contain (b) or (c):** a local-file-read hits the pod's own filesystem — the **/config PVC** (Jellyfin's SQLite user DB, API tokens, server secrets) and the **/media NFS mount** — and memory-exhaustion DoSes the pod; neither is network egress. (The inbound jellyfin:8096 rules on the arr/jellyseerr policies don't widen jellyfin's own egress.)

**Net severity: Medium.** The alarming "unauth SSRF into metadata/tailnet" scenario is **contained** by egress. What remains is (1) an *authenticated* (any-account) read of Jellyfin's own config/secrets and media via the file-read leg, and (2) a memory-exhaustion DoS — on a version with **no available patch**. Real-world reachability hinges on who can obtain a Jellyfin account.

**Do next:**
- **Confirm Jellyfin has no open registration** (Dashboard → Users / "Allow new user sign-up"; `GET /Users/Public` from the external VPS). If sign-up is off, the attack needs an existing account → a malicious/compromised-user risk, not anonymous-internet.
- **No upstream fix** → watch the [jellyfin advisories](https://github.com/jellyfin/jellyfin/security/advisories) and 12.x release notes; this is the one finding you can't close by upgrading today.
- Run the controlled-canary repro (exploit-phase above) on the external pass to confirm the unauth render leg end-to-end.

---

## Appendix 2 — gamedex unauthenticated surface

**Host.** `games.diemer.codes` → CF tunnel → Traefik → `games/gamedex` (`registry.zachd.duckdns.org/zdiemer/gamedex`, FastAPI/uvicorn `:8080`). **No edge auth** — this is intended (see mitigating context), and as of 2026-12-06 it is *declared*: the ingress now carries `ingress.zachd/public-unauthenticated: "true"` (gamedex#31), so what was a silent rule-4 policy gap is now an explicit, audited exposure.

**Mitigating context.** gamedex *does* authenticate at the app layer: a single-admin **session cookie** (`gamedex_session`), seeded once from `ADMIN_INITIAL_PASSWORD`, enforced by a `require_admin` dependency. Every state-changing route (`POST/PUT/PATCH/DELETE` on games, edits, prefs, platforms, translations, `shelf/cover`, `enrichment/override`, `refresh`) is `require_admin`. So the missing edge gate does **not** expose the admin/write surface — the app closes it. The unauthenticated reads that remain are mostly **intended-public** (it's a public game collection): `/api/data`, `/api/catalogue`, `/api/games/meta`, the daily games (`dexle`/`hilo`/`picross`). `GET /api/nas` and `/api/romm` deliberately withhold file paths from anonymous callers; `POST /api/nas` is **`X-Nas-Token`-gated and fails shut** if the token is unset. Good data-minimization overall — which is what makes the one real finding stand out.

### G1 — Unauthenticated SSRF in `GET /api/img` and `GET /api/manual` (High, pending egress scope)

Both endpoints take a caller-supplied URL `u` and hand it to `assetcache` (`src/assetcache.py`), which serves it from the PVC cache or fetches it. There **is** an SSRF guard — and it's bypassable two ways:

- **`ok_url(url)` (lines 98–121)** parses the URL, requires `http(s)`, resolves the hostname with `getaddrinfo`, and rejects any resolved IP that is private / loopback / link-local / multicast / reserved / unspecified. Solid as far as it goes.
- **`_fetch(url)` (lines 166+)** then calls `requests.get(url, timeout=…, stream=True, headers=…)` — **with `allow_redirects` left at its default `True`, and performing its own DNS resolution independent of the one `ok_url` just validated.**

Two bypasses follow:
1. **Redirect follow (easy).** `ok_url` only checks the *initial* host. Point `u` at an attacker-controlled public URL that returns `302 Location: http://169.254.169.254/…` (or an in-cluster Service, or a tailnet `100.x`). `requests` follows it; the redirect target is never re-validated.
2. **DNS rebinding (TOCTOU).** `ok_url`'s `getaddrinfo` and `requests`' own lookup are two separate resolutions. A hostname with a ~0 s TTL that answers public on the first lookup and private on the second passes the check and is fetched internally.

**Not blind:** on a cache miss `_served_from_cache` returns the fetched bytes to the caller (served as `image/jpeg` / `application/pdf` regardless of real content-type), so the SSRF **reflects the response body**. An attacker can read what an internal endpoint returns, not just poke it.

**Repro (controlled — ROE):**
```bash
# 1. On your VPS, serve a redirector to a CANARY YOU CONTROL (not tailnet/metadata):
#    GET /redir  ->  302 Location: https://<your-interactsh-or-listener>/hit
# 2. Trigger the server-side fetch:
curl -s "https://games.diemer.codes/api/img?u=http://<your-vps>/redir"
# 3. Confirm the hit landed on your canary == unauth server-side fetch following the redirect.
```
Proving *internal* reach (metadata / in-cluster / tailnet) is actual intrusion into live infra — assess that **gray-box** (from inside the pod), don't fire it from outside.

**Blast radius — resolved against the live cluster (2026-12-05).** The fetch runs from the gamedex pod (`games` ns), whose effective egress is the union of two live `Egress` NetworkPolicies — `gamedex-application-egress` (from `infra/application-isolation`) + `gamedex-ntfy-egress`. The actual rules on the cluster:

- **`0.0.0.0/0` except** `0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10` (tailnet), `127.0.0.0/8, 169.254.0.0/16` (metadata), `172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4, 240.0.0.0/4` — i.e. **public IPv4 only**, and **no IPv6 egress rule at all**;
- kube-dns (`:53`), its own gamedex pods, the egress-proxy squid (`infra`, `:3128/3131`), **RomM** (`games`, `:8080`), **ntfy** (`infra`, `:8080`).

So the SSRF **cannot** reach cloud metadata, the tailnet, the LAN/NAS, or arbitrary in-cluster Services — the cluster pod/service CIDRs (`10.42/16`, `10.43/16`) sit inside the excepted `10/8`, and NetworkPolicy is enforced by kube-router. The network layer is the backstop the app-layer guard isn't.

**Residual impact → Low–Medium:** an unauthenticated **open image/PDF proxy to any public IPv4** (origin-laundering behind the egress IP, amplification, and reaching public services that IP-allowlist that address), with response reflection; plus GET-only reach — via a redirect — to RomM and ntfy on the cluster network, both of which keep their own app controls. **Not an internal-pivot SSRF.** Still worth fixing the redirect-follow + rebinding (defense-in-depth — the egress allowlist shouldn't be the *only* thing between this and metadata).

This doubles as a **validation of `application-isolation`**: a genuine app-layer SSRF is knocked from High to Low purely by the egress allowlist — its design intent, and it matches the chart README's post-deploy check (*"Gamedex … cannot reach … metadata"*).

**One-line fix (for the remediation phase, not the test):** `allow_redirects=False` (or re-run `ok_url` on every hop), and pin the validated IP into the connection (resolve once, connect to that IP with the original `Host`) to close the rebinding window.

### G2 — `POST /api/enrichment` unauth (Low)

Queues enrichment work for caller-supplied keys and returns light metadata. Unauthenticated, but bounded by gamedex's shared `RateLimiter` and limited to known keys — a minor abuse/amplification surface (unauth can nudge the external-API crawl), not a direct compromise.

**Fixed 2026-12-24 (gamedex#136, v1.92.19, helm rev 668).** The read stays public (the public app renders from it), but `enricher.request()` — the front-of-queue move and the retry of parked keys — now runs only for a signed-in session. A call is capped at 500 keys of ≤300 characters (422 otherwise). Signed out, unresolved games wait for the background backfill. The client chunks larger sets and polls pending keys on one backed-off timer. Verified live: anonymous read 200, 501 keys 422; covered in CI by `tools/tests/enrichment_access.py`.

### Non-findings worth recording

- `POST /api/nas` — bearer-token (`X-Nas-Token`) gated, fails shut when unset. Not a gap.
- `/api/data`, `/api/catalogue`, daily games — intended-public collection data.
- **Login brute-force:** `POST /api/login` has no app-level rate-limit/lockout visible (gamedex's `RateLimiter` is for crawls, not auth). The edge CrowdSec bouncer is the only throttle. **Verify** a CrowdSec scenario actually covers repeated 401s here, and that `ADMIN_INITIAL_PASSWORD` was set to something strong (a weak seed + no lockout = credential-stuffing the single admin).

### smite.diemer.codes (G3) — LIVE, re-scoped 2026-12-05

First pass read the repo default `web.enabled: false` (and the `{{- if and .Values.web.enabled … }}` gate) and expected the host to be unserved. **The live cluster says otherwise:** two `smitele-bot-web` pods are Running in `discord`, an Ingress serves `smite.zachd.duckdns.org,smite.diemer.codes`, and `https://smite.diemer.codes/` returns **HTTP 200** through Cloudflare. So `web.enabled` is overridden on the cluster (values.local or a differing deployed value) and this is a **real, live, unauthenticated public web surface** — the rule-4 GAP stands.

**Dig completed 2026-12-05** against `src/web/serve.py` (aiohttp). Full route map — **every route is unauthenticated, and that's the whole design**: the process has no Hi-Rez/tracker client, no credentials in its environment, and no outbound socket; its only data source is JSON snapshot files on a **read-only** mount that a separate CronJob writes.

| Route | Returns | Notes |
|---|---|---|
| `GET /healthz` | `{ready, dist}` | discloses the dist path (cosmetic) |
| `GET /api/status` · `/api/stats` · `/api/players` | snapshot JSON + `stale_seconds` | intended-public Smite stats |
| `GET /api/players/{name}` | one roster entry | `name` is `.lower()`-matched against the in-memory list — **no path/DB/query sink**; 404 on miss |
| `GET /api/meta` | version + **`snapshot_dir`** + ages | discloses the SMB mount path (cosmetic) |
| `GET /og.png`, `/icon-*.png` | rendered PNG from snapshot data | local render (`og.py`), no fetch |
| `* /api/{tail:.*}` | 404 JSON | unknown `/api` never falls through to the SPA shell |
| `GET /`, `/{path:.*}` | SPA asset or shell | **traversal guarded**: `os.path.normpath` then `commonpath([candidate, static_root]) == static_root` + `isfile` |

**Verdict — Low / by-design.** The rule-4 edge-auth gap is real, but the actual exposure is benign: no writes, no fetch/SSRF, no injection sink, path traversal explicitly rejected, no secrets in the process. The only observations are two **cosmetic path disclosures** (`/healthz` → dist dir, `/api/meta` → snapshot dir) — tighten if you care, not a vuln. Unlike gamedex, there is no fetch primitive here to turn into an SSRF.

Two things still worth doing, both outside this host's code: (1) if you want the surface gone regardless, add the `public-unauthenticated` marker (to satisfy rule 4 honestly) **or** forward-auth — right now it's an *undeclared* public host; (2) the repo/live drift itself (chart default `web.enabled: false`, prod has it on) is a **provenance** issue worth reconciling, cf. audit **C5/S3**.

---

## Appendix 3 — CVE pass: Jellyseerr, RomM, Stirling-PDF, Talaria

Versions pinned from the repo on 2026-12-05. All four are recent enough that affected/patched
ranges should be **confirmed on the official advisory/NVD page** before relied on; CVE rows
below come from third-party aggregators that sometimes disagree on ranges. The practical
takeaway is in the **verdict** column — read alongside each host's edge posture in §3-C.

### Jellyseerr — `ghcr.io/seerr-team/seerr:v3.5.2` · `requests.diemer.codes` · edge = APP-AUTH (open at edge)

This is the **Seerr** fork. Because the host is open at the edge, any *unauthenticated* Seerr
flaw is directly internet-reachable — so this is the one to watch for new advisories.

| CVE / advisory | Class | Affected | vs v3.5.2 |
|---|---|---|---|
| [CVE-2026-27707](https://nvd.nist.gov/vuln/detail/CVE-2026-27707) / [GHSA-rc4w-7m3r-c2f7](https://github.com/seerr-team/seerr/security/advisories/GHSA-rc4w-7m3r-c2f7) | **Unauth account registration** via `POST /api/v1/auth/jellyfin` on Plex-configured instances (`mediaServerType=PLEX`, `jellyfin.ip=""`, `newPlexLogin=true`) | 2.0.0 → <**3.1.0** | **PAST FIX** (3.5.2 > 3.1.0) — not vulnerable |
| [GHSA-f7xw-jcqr-57hp](https://github.com/seerr-team/seerr/security/advisories/GHSA-f7xw-jcqr-57hp) | BOLA in user-profile endpoint leaks 3rd-party notification creds (chained with above) | <3.1.0 | **PAST FIX** |

**Verdict:** v3.5.2 clears both known issues. Residual = it's still an open-at-edge login (brute-force / cred-stuffing, throttled only by CF + CrowdSec) on a **fast-moving fork** — subscribe to the [seerr-team advisories](https://github.com/seerr-team/seerr/security) and watch for anything post-3.1.0. Confirm no newer unauth CVE exists for the 3.5.x line.

### RomM — `rommapp/romm:5.4.1` · `romm.diemer.codes` · edge = FWD-AUTH (Authelia)

| CVE / advisory | Class | Affected | vs 5.4.1 |
|---|---|---|---|
| [CVE-2025-53908](https://nvd.nist.gov/vuln/detail/CVE-2025-53908) / [GHSA-fx9g-xw4j-jwc3](https://github.com/rommapp/romm/security/advisories/GHSA-fx9g-xw4j-jwc3) | **Authenticated** path traversal `/api/raw` (reads stored passwords/user data) | <3.10.3 & <4.0.0-beta.3 | **PAST FIX** |
| [CVE-2025-54071](https://app.opencve.io/cve/CVE-2025-54071) | **Authenticated** arbitrary file write `/api/saves` (RCE risk) | ≤4.0.0-beta.3 | **PAST FIX** |

**Verdict:** 5.4.1 is well past both (pre-5.x, ~500 days old), **and** both require authentication while the public host sits behind **Authelia forward-auth** — double-gated externally. Low concern. Confirm nothing newer on the [rommapp advisories](https://github.com/rommapp/romm/security/advisories) for the 5.x line.

### Stirling-PDF — `stirlingtools/stirling-pdf:2.14.3-fat` · `pdf.diemer.codes` · edge = FWD-AUTH (Authelia)

**Deploy facts (from the chart, confirmed 2026-12-05):** the **`-fat`** image ships the full conversion stack, so the URL/HTML/SVG converters are present; **no `ENDPOINTS_TO_REMOVE`/endpoint-disable env is set**, so none are turned off; and Stirling's own login is **disabled** (`SECURITY_ENABLELOGIN` off) — **Authelia forward-auth is the only gate**.

| CVE / advisory | Class | Affected | vs 2.14.3 |
|---|---|---|---|
| [CVE-2026-27625](https://github.com/Stirling-Tools/Stirling-PDF/security/advisories/GHSA-wccq-mg6x-2w22) | Zip-Slip path traversal `/convert/markdown/pdf` (authed) | <2.5.2 | PAST FIX |
| [CVE-2026-119342](https://github.com/Stirling-Tools/Stirling-PDF/security/advisories/GHSA-pr4g-9qp2-g8j8) | SVG→PDF local-file read via a root-relative URL that slips past `SvgSanitizer.isExternalUrl` (`/convert/svg/pdf`, Batik), CVSS 5.3 | **2.13.1, fixed 2.13.2** | **PAST FIX — not vulnerable** |
| [CVE-2026-71270](https://nvd.nist.gov/vuln/detail/CVE-2026-71270) | **SSRF** in `/api/v1/convert/url/pdf` (`ConvertWebsiteToPDF.java` never got the SSRF guard its sibling converters have), CVSS 8.6 | **not specified; no fixed version published, no GHSA** | **⚠ POTENTIALLY LIVE — endpoint enabled here** |
| [CVE-2025-55150](https://www.sentinelone.com/vulnerability-database/cve-2025-55150/) | older SSRF | <1.1.0 | PAST FIX |

**Verdict.** CVE-2026-119342 is **cleared** — fixed in 2.13.2, this runs 2.14.3. **CVE-2026-71270 is the live concern:** no fixed version is published and the vulnerable `/api/v1/convert/url/pdf` endpoint is enabled in this `-fat` deploy, so treat 2.14.3 as affected until the GH advisories say a fix shipped. **The external mitigation that holds:** Stirling has no app login, so the endpoint sits entirely behind **Authelia forward-auth** — not reachable by an anonymous internet user. Real exposure is therefore (a) **any authorized Authelia user can trigger the SSRF** (authenticated / insider SSRF), and (b) it turns unauth **iff** forward-auth is bypassable (test **C3**). If triggered, the fetch fires from the stirling pod in `docs` — **scope the docs-namespace egress policy the way §G1 did for gamedex** to bound its reach (metadata / tailnet / cluster). Cheap hardening regardless: set `ENDPOINTS_TO_REMOVE` for the website-to-PDF endpoint (a PDF tool rarely needs server-side URL fetching), and confirm against the [Stirling-Tools advisories](https://github.com/Stirling-Tools/Stirling-PDF/security/advisories) whether 2.14.3 already carries the fix.

**Egress scoped against the live cluster (2026-12-05).** `stirling-pdf-application-egress` gives the pod the same shape as gamedex — DNS, its own pods, the squid egress-proxy (`:3128/3131`), and `0.0.0.0/0` **except** `10.0.0.0/8`, `100.64.0.0/10` (tailnet), `169.254.0.0/16` (metadata), `127/8`, `172.16/12`, `192.168/16`, `224/4`, `240/4`; **no IPv6**, and (unlike gamedex) **no app-dependency rule at all**. So even if CVE-2026-71270 is triggered, the SSRF is **confined to public IPv4** — metadata, tailnet, LAN/NAS and the cluster pod/service CIDRs (`10.42/16`, `10.43/16` ⊂ `10/8`) are all blocked. **Final severity: Low** — reachable externally only by an authenticated Authelia user (or via a forward-auth bypass, test C3), and network-contained to public IPv4 with no internal pivot. Upstream's CVSS 8.6 assumes an unauth, unrestricted deployment with internal reach; the forward-auth gate and this egress allowlist both knock it down here. (Another `application-isolation` validation, same as §G1.)

### Talaria — submodule `0937a91`, deployed as a **mutable tag** · `talaria.deals` · edge = APP-AUTH

Bespoke app — no product CVEs; a "CVE pass" here means the **dependency** scan, already done in
[`audit-2026-10-23.md`](audit-2026-10-23.md) §S1: Next.js **16.3.8** (critical advisories, upstream rec 16.4.2 — the
image-optimization RCE was *not* confirmed given Sharp 0.35.5/Alpine, and the `use cache` RCE
prerequisite wasn't present), a protobufjs critical lockfile match, and Pillow (Python). **The
deployed image is a mutable tag, so the live dependency versions are not pinned by the submodule
sha** — re-run the dep scan against the *running image* (or the lockfile at the live sha), and pin
an immutable artifact (audit **C5/S3**). Talaria is the most dependency-heavy surface here and the
only one on mutable tags, so it's where provenance matters most.

---

## Appendix 4 — Games-namespace egress consistency (2026-12-05)

Scoped the three remaining apps. **External reachability first:** only **cloud-game**
(`retro.diemer.codes`, BASIC-auth edge) is internet-facing; **smt-imagine** (`smt.zachd.duckdns.org`)
and **ra2** are **tailnet-only** (no `cloudflareHosts`), so their egress matters for lateral/insider
movement, not an external attacker.

All three carry the identical `application-isolation` shape — DNS, own pods, the squid egress-proxy
(`:3128/3131`), and `0.0.0.0/0` **except** the nine private ranges (`10/8`, `100.64/10` tailnet,
`169.254/16` metadata, RFC1918, loopback, multicast, reserved); no IPv6; and **no extra dependency
rules**. So a compromise of any of them is **contained to public IPv4** — no metadata / tailnet /
LAN / cluster pivot, same as gamedex (§G1) and Stirling (§ST1).

**Namespace-wide check:** all 8 `*-application-egress` policies in `games` (cloud-game, ffxiv-1x,
gamedex, ra2, romm, romm-webstation, ror2-server, smt-imagine) carry the private-range except list —
**no outlier** with a missing or looser block. The baseline is applied uniformly, so the
SSRF-containment proven for gamedex holds for every edge- and tailnet-exposed app in the namespace.

_Side-note (not egress), checked & corrected 2026-12-05:_ an earlier draft guessed cloud-game was
"effectively tailnet-gated" because its worker advertises a **tailnet** ICE host candidate
(`iceIpMap: 100.84.179.82`). That was **wrong**. `webrtc.iceServers` hands **both ends** a TURN relay —
`turn:147.182.206.23:3478`, i.e. **coturn on the SFO3 droplet** — ranked last. On-tailnet players take
the direct host candidate; **off-tailnet players relay media through coturn**, whose public address is
routable. coturn's `denied-peer-ip` (RFC1918/tailnet) doesn't break this: the relay is anchored on
coturn's own public transport address, not a tailnet peer, and the worker reaches coturn via the
games-ns public-IPv4 egress. So `retro.diemer.codes` is **legitimately public and playable off-tailnet**
— its public exposure is justified, not stray surface.
