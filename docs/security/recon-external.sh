#!/usr/bin/env bash
# External black-box recon for the homelab public ingress.
# Companion to redteam-public-ingress-2026-12-05.md. READ THE ROE IN THAT DOC FIRST.
#
# RUN THIS FROM A TRUE EXTERNAL HOST (throwaway VPS / cloud shell), NOT from the
# claude-workspace pod or any tailnet device — a tailnet vantage can reach the
# CGNAT DuckDNS wildcard that no real attacker can, producing a false map.
#
# Hard ROE encoded here:
#   * Minecraft TCP 25565 is NEVER probed (a connection wakes the autopaused JVM).
#     It is excluded from every scan and minecraft.diemer.codes is not a target.
#   * No DoS/flood: scans are throttled (-T2, low --max-rate). You WILL still earn
#     a CrowdSec/nftables ban from the SFO3 droplet — have a second source IP and a
#     tailnet path to `cscli decisions delete` ready before you start.
#   * Active (nmap/testssl) phases require RECON_CONFIRM=1 so nothing fires by accident.
#   * SSRF/exploit steps are NOT here — this script only maps surface. See the doc.
#
# Usage:
#   RECON_CONFIRM=1 ./recon-external.sh            # all phases
#   ./recon-external.sh passive                    # DNS + L7 + Jellyfin GETs only (no nmap)
#   RECON_CONFIRM=1 ./recon-external.sh active      # nmap + testssl + origin-bypass only
set -euo pipefail

# ---------------------------------------------------------------------------
# Targets (from redteam-public-ingress-2026-12-05.md — verify live before trusting)
# ---------------------------------------------------------------------------
SFO3_IP="147.182.206.23"       # egress/ingress droplet: 443 Caddy, 25565 HAProxy(EXCL), 3478 coturn, 22
WHATNOW_IP="64.227.0.147"      # whatnow origin: 80/443 locked to Cloudflare ranges, 22 operator-only

# Served directly by the SFO3 droplet (Caddy), NOT behind Cloudflare:
DROPLET_HOSTS=( jellyfin.diemer.codes )

# Cloudflare-fronted HTTP apps (CF edge in front; L7 only, don't port-scan CF):
CF_HOSTS=(
  auth.diemer.codes pdf.diemer.codes romm.diemer.codes retro.diemer.codes
  requests.diemer.codes rachelfreeman.art talaria.deals homes.diemer.codes
  games.diemer.codes smite.diemer.codes map.diemer.codes luke.diemer.codes
  old.diemer.codes
)
# NOTE: minecraft.diemer.codes and turn.diemer.codes are intentionally absent.

ALL_HTTP_HOSTS=( "${DROPLET_HOSTS[@]}" "${CF_HOSTS[@]}" )

EXCLUDE_PORTS="25565"          # NEVER scan this. Do not edit.
NMAP_TUNE="-Pn -n -T2 --max-rate 40 --max-retries 1 --host-timeout 10m"
OUTDIR="${OUTDIR:-recon-$(date -u +%Y%m%dT%H%M%SZ)}"
PHASE="${1:-all}"

mkdir -p "$OUTDIR"
echo "[*] Output dir: $OUTDIR"
echo "[*] Phase: $PHASE"

have() { command -v "$1" >/dev/null 2>&1; }
need_confirm() {
  if [[ "${RECON_CONFIRM:-0}" != "1" ]]; then
    echo "!! Active scanning is gated. Re-run with RECON_CONFIRM=1 to allow nmap/testssl/origin probes." >&2
    echo "!! (You will likely be banned by the droplet's CrowdSec — read the ROE first.)" >&2
    exit 2
  fi
}

# ---------------------------------------------------------------------------
# Phase 1 — DNS: where does each name actually point? (CF vs droplet vs CGNAT)
# ---------------------------------------------------------------------------
phase_dns() {
  echo "=== [1] DNS resolution ==="
  : > "$OUTDIR/dns.txt"
  for h in "${ALL_HTTP_HOSTS[@]}" minecraft.diemer.codes turn.diemer.codes; do
    ips=$( { dig +short "$h" A; dig +short "$h" AAAA; } 2>/dev/null | paste -sd, - )
    printf '%-28s %s\n' "$h" "${ips:-<none>}" | tee -a "$OUTDIR/dns.txt"
  done
  echo "   (A 100.64.0.0/10 answer = CGNAT/tailnet = NOT externally reachable — out of scope.)"
  echo "   (Cross-check the SFO3/whatnow IPs against the doc; a Cloudflare IP means CF-fronted.)"
}

# ---------------------------------------------------------------------------
# Phase 2 — L7 sweep: status, title, tech, server/TLS, CDN. Passive, safe.
# ---------------------------------------------------------------------------
phase_l7() {
  echo "=== [2] HTTP(S) L7 sweep ==="
  if have httpx; then
    printf '%s\n' "${ALL_HTTP_HOSTS[@]}" \
      | httpx -silent -nc -title -status-code -tech-detect -web-server -tls-grab \
              -cdn -location -rate-limit 5 -o "$OUTDIR/httpx.txt" || true
    cat "$OUTDIR/httpx.txt" 2>/dev/null || true
  else
    echo "   (projectdiscovery httpx not found — falling back to curl. Install: https://github.com/projectdiscovery/httpx)"
    : > "$OUTDIR/l7-curl.txt"
    for h in "${ALL_HTTP_HOSTS[@]}"; do
      line=$(curl -sS -m 15 -o /dev/null -w '%{http_code} %{redirect_url} server=%header{server}' \
                  "https://$h/" 2>/dev/null || echo "ERR")
      printf '%-28s %s\n' "$h" "$line" | tee -a "$OUTDIR/l7-curl.txt"
    done
  fi
}

# ---------------------------------------------------------------------------
# Phase 3 — nmap the two DROPLET IPs only (never Cloudflare, never 25565).
# ---------------------------------------------------------------------------
phase_nmap() {
  need_confirm
  have nmap || { echo "!! nmap not installed"; return 1; }
  echo "=== [3] nmap (droplet IPs only; 25565 excluded; throttled) ==="

  echo "--- SFO3 $SFO3_IP : expected public TCP ---"
  # Expected: 80,443 open; 22 filtered from non-operator IP; 3129(squid) closed/filtered.
  nmap $NMAP_TUNE -p 22,80,443,3129 --exclude-ports "$EXCLUDE_PORTS" \
       -sV --version-light -oA "$OUTDIR/nmap-sfo3-expected" "$SFO3_IP" || true

  echo "--- SFO3 $SFO3_IP : surprise-port discovery (top 200, 25565 excluded) ---"
  nmap $NMAP_TUNE --top-ports 200 --exclude-ports "$EXCLUDE_PORTS" \
       -oA "$OUTDIR/nmap-sfo3-top200" "$SFO3_IP" || true

  echo "--- SFO3 $SFO3_IP : coturn UDP 3478 ---"
  nmap $NMAP_TUNE -sU -p 3478 --script stun-info -oA "$OUTDIR/nmap-sfo3-stun" "$SFO3_IP" || true

  echo "--- whatnow $WHATNOW_IP : expect 80/443 FILTERED from non-CF, 22 filtered ---"
  nmap $NMAP_TUNE -p 22,80,443 --exclude-ports "$EXCLUDE_PORTS" \
       -oA "$OUTDIR/nmap-whatnow" "$WHATNOW_IP" || true
}

# ---------------------------------------------------------------------------
# Phase 4 — TLS hygiene on the key 443 endpoints.
# ---------------------------------------------------------------------------
phase_tls() {
  need_confirm
  echo "=== [4] TLS (testssl.sh) ==="
  if ! have testssl.sh; then
    echo "   (testssl.sh not found — https://github.com/drwetter/testssl.sh ; skipping)"
    return 0
  fi
  # jellyfin = the droplet's own Caddy/LE cert (true origin TLS).
  testssl.sh --quiet --color 0 --logfile "$OUTDIR/testssl-jellyfin.log" jellyfin.diemer.codes || true
  # A CF host tests CLOUDFLARE's TLS, not the origin — still worth a baseline.
  testssl.sh --quiet --color 0 --logfile "$OUTDIR/testssl-cf.log" requests.diemer.codes || true
}

# ---------------------------------------------------------------------------
# Phase 5 — direct-origin bypass: can you skip Cloudflare and hit the origin?
# ---------------------------------------------------------------------------
phase_origin() {
  need_confirm
  echo "=== [5] Direct-origin bypass checks ==="
  echo "--- whatnow origin $WHATNOW_IP with CF Host header (EXPECT refused/timeout) ---"
  curl -sS -m 15 -k -o /dev/null -w 'whatnow-direct: %{http_code}\n' \
       --resolve "whatnow.gg:443:$WHATNOW_IP" "https://whatnow.gg/" \
       2>&1 | tee -a "$OUTDIR/origin-bypass.txt" || echo "whatnow-direct: refused/timeout (good)" | tee -a "$OUTDIR/origin-bypass.txt"
  echo "--- SFO3 $SFO3_IP answers jellyfin directly (expected — it's the origin, not CF) ---"
  curl -sS -m 15 -k -o /dev/null -w 'sfo3-jellyfin-direct: %{http_code}\n' \
       --resolve "jellyfin.diemer.codes:443:$SFO3_IP" "https://jellyfin.diemer.codes/System/Ping" \
       2>&1 | tee -a "$OUTDIR/origin-bypass.txt" || true
  echo "   For CF-fronted apps: separately hunt a leaked origin IP (crt.sh history, DNS history,"
  echo "   Shodan favicon hash). If one is found, repeat the --resolve trick against it."
}

# ---------------------------------------------------------------------------
# Phase 6 — Jellyfin pre-auth GET probes (safe; no exploitation). See Appendix 1.
# ---------------------------------------------------------------------------
phase_jellyfin() {
  echo "=== [6] Jellyfin pre-auth recon (GET only) ==="
  local BASE="https://jellyfin.diemer.codes"
  local JQ="cat"; have jq && JQ="jq ."
  mkdir -p "$OUTDIR/jellyfin"
  probe() { # name path expected
    local code; code=$(curl -sS -m 15 -o "$OUTDIR/jellyfin/$1.body" -w '%{http_code}' "$BASE$2" 2>/dev/null || echo ERR)
    printf '%-22s %-34s -> %s (expected %s)\n' "$1" "$2" "$code" "$3" | tee -a "$OUTDIR/jellyfin/summary.txt"
  }
  probe system_info_public /System/Info/Public   "200 (version/OS — by design)"
  probe ping                /System/Ping          "200"
  probe users_public        /Users/Public         "200 = USER ENUM if it lists users (finding)"
  probe quickconnect        /QuickConnect/Enabled "200 bool (auth vector if true)"
  probe branding            /Branding/Configuration "200 (login message leak)"
  probe system_info         /System/Info          "401 — data here = finding"
  probe system_logs         /System/Logs          "401 — data here = finding"
  probe items               /Items                "401 — data here = finding"
  echo "   XFF overwrite check (Caddy should set XFF to your real IP, not the injected one):"
  curl -sS -m 15 -o /dev/null -w '   with X-Forwarded-For:1.2.3.4 -> %{http_code}\n' \
       -H 'X-Forwarded-For: 1.2.3.4' "$BASE/System/Info/Public" || true
  echo "   version string:"; curl -sS -m 15 "$BASE/System/Info/Public" 2>/dev/null | eval "$JQ" | tee "$OUTDIR/jellyfin/version.json" || true
}

case "$PHASE" in
  passive) phase_dns; phase_l7; phase_jellyfin ;;
  active)  phase_nmap; phase_tls; phase_origin ;;
  all|"")  phase_dns; phase_l7; phase_jellyfin; phase_nmap; phase_tls; phase_origin ;;
  dns) phase_dns ;; l7) phase_l7 ;; nmap) phase_nmap ;; tls) phase_tls ;; origin) phase_origin ;; jellyfin) phase_jellyfin ;;
  *) echo "unknown phase: $PHASE (use: all|passive|active|dns|l7|nmap|tls|origin|jellyfin)"; exit 1 ;;
esac

echo "[*] Done. Results in $OUTDIR/"
