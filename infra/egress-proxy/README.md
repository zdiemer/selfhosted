# egress-proxy

The cluster's single **egress** choke point — the counterpart to what `infra/traefik` is for ingress. A CONNECT-only forward proxy that services opt into, so outbound traffic becomes attributable, measurable, and movable off the home address.

```
opted-in pod ──http──▶ egress-proxy.infra.svc:3128 ──┬─ lane: direct ──▶ the house
   (authenticates as itself)                          └─ lane: vps ─────▶ a VPS exit
```

## Why

Three problems, one shape:

1. **Everything left from the house.** `games/gamedex` talks to ~50 hosts, `finance/money` scrapes Zillow and Redfin, `web/apartment-watch` scraped Craigslist and Zumper until it was deprecated, and `discord/smitele-bot` pulls ~118 GB/month through a Cloudflare-fronted tracker.gg — all from the address the household browses from. smitele-bot has already been refused with `Retry-After: 3600`, which [its own docs](../../discord/smitele-bot/docs/proxy-setup.md) correctly read as a ban on the address rather than a rate limit.
2. **Proxying was being reinvented per service.** smitele-bot has a careful egress abstraction; talaria has an unrelated one with three provider backends; `finance/money` has a third and cruder one. None share anything, and two were unconfigured in-cluster.
3. **NetworkPolicy cannot express a hostname.** k3s does enforce NetworkPolicy (kube-router's controller, embedded in the agent) but only at L3/L4. Six charts here hand-roll the same `0.0.0.0/0 except RFC1918` block, each with a comment apologising that hostnames aren't matchable.

## The design spine: `lane: direct` means "measured, but unchanged"

A service opts in for attribution and byte accounting **with no change to where its traffic exits**, and moves to a different exit later as a one-word change. Measuring and changing address are separate decisions, which is what makes this safe to roll out one service at a time.

## It is a blind tunnel, and must stay one

There is no `ssl_bump` and no TLS interception in the rendered config, and adding any would break the two most important clients *silently*:

- **smitele-bot** impersonates Firefox with `curl_cffi` and mints its Cloudflare clearance cookie in Camoufox. The cookie is bound to the TLS fingerprint that minted it.
- **talaria** pins JA3/JA4 through httpcloak, and its TODOs explicitly warn against proxies acting as HTTP/2-to-HTTP/1 gateways.

A CONNECT tunnel is opaque TCP: the client's handshake and its ALPN-negotiated h2 reach the origin untouched, and squid never parses a byte of either. Both concerns are satisfied by construction. `upgrade.sh` asserts this against the rendered config rather than trusting it.

`via off` and `forwarded_for delete` are set for a related reason — the defaults append `Via:` and `X-Forwarded-For: <pod IP>`, announcing the request as proxied and leaking internal addressing. Squid warns `HTTP requires the use of Via` on every parse; that warning is expected.

## Lanes, and whether an exit rotates

A lane is a named exit. Clients name a lane, never a host, so moving a service
is a one-word change here and needs no change in the service's own chart.

- **`direct`** — the house. Not a no-op: authenticated, attributed and logged.
- **`vps`** — a single sticky exit. See [`vps/`](vps/) for the box itself.
- **`residential`** — round-robin over N peers, for per-IP rate limits.
- **`ipv6`** — the house's native IPv6, through a CONNECT relay on one node's
  host network (`templates/ipv6-relay.yaml`, `files/ipv6-relay.py`), because
  pods are IPv4-only. It dials AAAA records only, so a site without IPv6 gets a
  502 rather than the house's IPv4 address. It listens on that node's cni0
  address, which squid's pods reach over flannel and the LAN cannot route to.
  Only sites that publish AAAA records can use it (of talaria's sources, only
  Vinted), and a site that rate-limits per /64 counts it as one address.
- **`ipv6b`, …** — further listeners of the same relay, each dialling from its
  own address in the node's /64 (`ipv6Relay.listeners[].suffix`, e.g. `::a1`).
  The relay's init container adds those addresses to the interface with
  `NET_ADMIN`, deprecated (preferred lifetime 0): bindable, never chosen for the
  node's own traffic. They are left in place when the pod goes away; remove
  one with `ip -6 addr del <address>/64 dev <interface>` on the node.

**One VPS is one address — a second address, not a rotating one.** That is the
requirement rather than a limitation for the service this was built for:
smitele-bot's clearance cookie is bound to the exit, and a rotating pool fails
within minutes. Rotation, when a service actually wants it, comes from extra IPs
on one box (`tcp_outgoing_address`), several boxes in a `roundRobin: true` lane,
or a provider pool — all covered in [`vps/README.md`](vps/README.md). It is
chosen per lane, per service, precisely because turning it on globally would
break smitele-bot.

### Every lane listens on its own port, and that is load-bearing

The obvious design is one port for everything, with squid choosing the exit per
client (`userhash`) or per request (`round-robin`). **That is wrong here**, and
wrong in a way that looks fine until it costs a day of crawling.

smitele-bot keys its Cloudflare clearance state on `egress.identity()`, which
strips credentials and reduces the URL to `scheme://host:port`:

```
http://bot:hunter2@gate.example.net:8080  ->  http://gate.example.net:8080
```

If every worker points at one port and squid quietly spreads them across exits,
they all share **one** clearance bucket while sitting behind **different**
addresses. A cookie minted through exit A is replayed from exit B, refused, and
re-minted — twelve solves burned, four-hour breaker armed. Squid's peer
selection is invisible to the application, so the application cannot defend
against it.

A port per lane puts the exit in the URL, so `identity()` differs per lane and
each exit gets its own clearance bucket. Clients are additionally restricted to
their own lane's port, so a worker pointed at the wrong one gets a 403 rather
than a silent crawl from an unexpected address.

Verified functionally, not just by parse: two lanes over two exits routed
deterministically by port on every request, and a cross-lane request returned
`403`. `userhash` was tried first and could not be shown to pin reliably — but
even if it had, it would not have fixed the identity collision, which is the
part that actually matters.

### Scaling to many exits

A single address caps out at a few hundred requests an hour before tracker.gg
issues a long `Retry-After`. Throughput comes from N sticky exits used in
parallel, never from rotating faster. The 12-solves-a-day budget is **per
egress**, so it scales with the lanes rather than being divided among them.

```yaml
lanes:
  vps1: { kind: parent, enabled: true, port: 3132, tls: true, caCert: "…", peers: [...] }
  vps2: { kind: parent, enabled: true, port: 3133, tls: true, caCert: "…", peers: [...] }
clients:
  - { name: smitele-collector-1, namespace: discord, lane: vps1 }
  - { name: smitele-collector-2, namespace: discord, lane: vps2 }
```

Each shard gets its own URL, its own identity, its own clearance bucket, and is
sticky by construction because its lane has exactly one peer.

The cluster side of this is done. **The throughput unlock is app-side**: the
collector has to run N shards in parallel, each with a distinct
`EGRESS_PROXY_URL`. Until that exists, extra lanes and extra VPSes buy nothing.

## Fail closed

Squid's default when a peer is unreachable is to go **DIRECT** — which would silently drop a service back onto the home address, the exact failure the lane exists to prevent, with no error and no log line that looks wrong. Every client routed to a peer therefore also gets `never_direct`, and `upgrade.sh` fails the deploy if any client is peered without it.

Each peer also gets a closing `cache_peer_access <peer> deny all` *after* the per-client allows, since peer selection is otherwise allow-by-default once a peer exists.

## Auth is attribution

Every client has a credential whose username is its chart name. The NetworkPolicy is the security boundary; the credential exists so each log line carries a durable service name instead of an ephemeral pod IP:

```
ts=1786121128.911 svc=smitele-bot lane=direct src=10.42.2.204 method=CONNECT \
  url=api.ipify.org:443 status=200 bytes_in=3581 bytes_out=1032 \
  peer=TCP_TUNNEL:HIER_DIRECT dst=104.26.13.205 duration=149
```

Passwords are generated by `upgrade.sh` into `values.local.yaml` and hashed into a Secret with `openssl passwd -apr1`, reusing the existing salt so an unchanged credential produces a byte-identical Secret. They are a **map keyed by client name**, never part of the `clients` list — Helm merges maps by key but replaces lists wholesale, so a password added to a list would silently drop every other client.

## Opting a chart in

```yaml
egress:
  proxy:
    enabled: true
    lane: direct
    mode: env        # env | explicit
  allowedHosts: []
```

The release renders `Secret/egress-proxy-client` into the client's namespace (`url`, plus split `host`/`port`/`username`/`password` for consumers like Playwright that reject inline credentials). Pods must also carry `egress.zachd/proxied: "true"` — the NetworkPolicy selects on that label, so a pod without it cannot reach the listener at all. Charts stamp it from their own `egress.proxy.enabled`, so the allowlist cannot drift out of sync with reality.

**`mode` is not a style choice.** `discord/smitele-bot` must use `explicit`: it sets `trust_env=False` deliberately, because `curl_cffi` reads `HTTPS_PROXY` on its own and Camoufox does not, so an environment-set proxy would send the crawl through one address while the clearance cookie was minted at another — 403 on every request, twelve solves burned, four-hour breaker armed.

`NO_PROXY` in `env` mode is a chart constant, not a per-service value. It must always cover `.svc`, `.cluster.local`, `10.42.0.0/16`, `10.43.0.0/16` and `192.168.4.0/24`, or in-cluster calls (`money` → `gamedex.games.svc`, and `apartment-watch` → `sms-relay.infra.svc` while it ran) route through squid and break.

### Reference implementation

`web/apartment-watch` is the worked example — chart side in `templates/_helpers.tpl` (`egressEnv` / `egressLabels`, the snippet to copy) and application side in `src/egress.py`. That chart is deprecated and no longer deployed, but it is kept in the tree and the wiring is still the pattern to copy; it is the only browser-tier client this proxy has had.

It is worth reading before wiring anything else, because it shows the failure the contract exists to prevent. That one run makes external requests through three clients that disagree about proxies:

| Client | Honours `HTTP_PROXY`? |
|---|---|
| `httpx` (cheap tier) | yes |
| `urllib` (liveness sweep) | yes |
| Camoufox (browser tier) | **no** |

So `mode: env` there would have routed the cheap tier and the liveness sweep through the proxy while the browser tier — the one that actually faces PerimeterX and Akamai — kept leaving direct. Not a broken run; a *split* one, which for an anti-bot target is worse than either address on its own. It would also have caught `notify.py`'s post to `sms-relay` inside the cluster, which `NO_PROXY` can exclude right up until someone fat-fingers the list.

`src/egress.py` is the fix: one module, `EGRESS_PROXY_URL`, and each client asked in its own dialect (a URL for httpx, a credential-split dict for Playwright, an opener for urllib). Anything that doesn't use it is direct by construction rather than by omission.

### smitele-bot — recipe, not yet applied

Deferred deliberately: it is a submodule with in-flight changes, and bumping the pointer mid-edit would be a mess. It also has an existing, well-reasoned `credentials.egressProxy` that should stay as the manual override.

```yaml
# values.yaml
egress:
  proxy:
    enabled: true
    lane: direct     # measured, unchanged; move to vps once one exists
    mode: explicit   # MANDATORY — see below
```

```gotemplate
{{/* templates/_helpers.tpl — extend the existing define */}}
{{- define "smitele-bot.egressEnv" -}}
{{- if .Values.credentials.egressProxy }}
- name: SMITELE_EGRESS_PROXY
  valueFrom:
    secretKeyRef: { name: {{ include "smitele-bot.fullname" . }}, key: egressProxy, optional: true }
{{- else if .Values.egress.proxy.enabled }}
- name: SMITELE_EGRESS_PROXY
  valueFrom:
    secretKeyRef: { name: egress-proxy-client, key: url, optional: true }
{{- end }}
{{- end -}}
```

Then widen the two call-site gates (`deployment.yaml`, `smite2-collector-cronjob.yaml`) from `.Values.credentials.egressProxy` to `(or .Values.credentials.egressProxy .Values.egress.proxy.enabled)`, and stamp `egress.zachd/proxied: "true"` on both pod templates.

**`mode: explicit` is mandatory there, and this is the sharpest instance of the rule.** `tracker_client.new_session()` sets `trust_env=False` on purpose: `curl_cffi` reads `HTTPS_PROXY` on its own and Camoufox does not, so an environment-set proxy sends the crawl through one address while the clearance cookie was minted at another — 403 on every request, twelve solves burned, four-hour breaker armed.

Two things to check rather than assume once applied:

- `egress.identity()` becomes `http://egress-proxy.infra.svc.cluster.local:3128` for **both** the bot and the collector, so they share one clearance bucket — which its own `docs/proxy-setup.md` names as the recommended posture, since it halves solve consumption.
- `observed_ip()` and the `EgressChanged` guard still work. Validate with the tool that already exists: `collect.py --check-egress`, which must report the same address at resolve, mint and request.

## What must never be proxied

| Service | Why |
|---|---|
| `infra/duckdns` | Sends an empty `ip=` so DuckDNS records the **source** address. Proxying it repoints `zachd.duckdns.org` at the proxy and takes down every ingress in the cluster. |
| `infra/cloudflared`, `web/kelsey-green` | QUIC over UDP 7844. HTTP CONNECT does not carry UDP. |
| `infra/sms-relay` | Send path is a LAN address; its netpol allows RFC1918 deliberately. |
| `minecraft` | Latency-sensitive, and its inbound LoadBalancer is on the home IP anyway. |
| `dev/claude-workspace` Tailscale | Needs raw UDP to NAT-random peer ports. |
| `infra/buildkit` | Bursty multi-GB registry pulls would dominate the exit's bandwidth for no reputation benefit. |
| `discord/vocard` | YouTube blocks datacenter ASNs harder than residential ones — proxying makes playback worse. |
| `infra/alloy` | DaemonSet telemetry from every node; volume without benefit. |

## Talaria (a different repo)

**Current:** the `talaria` client has `lanes: [direct, ipv6]`. Talaria's
`src/scraper/http/egress.py` reads the client Secret's `urls` and spreads each
source listed in its chart's `egress.sources` over those lanes, paced per lane.
Its pods carry `egress.zachd/proxied: "true"` when that list is non-empty.

The original notes:

Talaria's chart lives at `/home/zachd/Code/talaria/helm/talaria`. Its `RotatingProxyManager` already reads a comma-separated `PROXY_LIST` with optional `?country=XX` and handles round-robin, geo preference and failure backoff — so a **one-element list pointing at this proxy is a valid config with zero code change**. Add it to `templates/_scraper-worker.tpl`'s env block.

Its rotating need is genuinely different from smitele-bot's sticky one, and the `residential` lane models that with `roundRobin: true` over N peers, which fits a Webshare-style endpoint list. **BrightData cannot be expressed as a peer**: its rotation encodes country and session in the *username*, per request, and a `cache_peer` carries one fixed `login=`. That one stays app-side.

## Deploy

```sh
./upgrade.sh
```

It generates missing client passwords, builds the htpasswd Secret, asserts the config invariants (blind tunnel, terminal deny, every peered client fails closed, every peer closed off), parses the rendered config with the real squid binary in a throwaway pod, applies, and then proves a request actually gets out and that an unauthenticated one is refused.

## Verify

```sh
kubectl -n infra logs deploy/egress-proxy --since=10m | grep '^ts='
```

A denied CONNECT is a transport failure, not an HTTP status — curl reports `CONNECT tunnel failed, response 407` and exits 56, and `%{http_code}` is `000` because no end-to-end response was received. Don't read that `000` as the proxy being broken.

## Known gaps

- **A brand-new pod's first request can be refused.** kube-router has to resolve the pod's labels into an ipset before the NetworkPolicy admits it. Measured here at well under two seconds — the request at t=0s fails, the one at t=2s succeeds — but a client that makes exactly one request in its first second would see it. Long-running crawls are unaffected; a single-shot CronJob should retry.
- **Squid's own DNS lookups are attributed to the proxy.** While an `infra/coredns-config` audit window is open, a proxied client's destination appears twice: once from the client, once from squid. Reach stays correct, counts double.
- **No metrics exporter.** Deliberate, for now: `squid-exporter` would add a third-party image for counters the access log already implies, and per-destination bytes have to live in the log anyway — a per-destination *label* is a cardinality bomb against Grafana Cloud's 10k-series free tier, by the same argument `infra/alloy` makes about `RequestPath`.
- **Health probes read `/proc/net/tcp` rather than connecting.** Squid logs every connection that opens and closes without a request as an aborted transaction, ~17k lines/day across two pods, and none of squid's access_log ACLs suppress them — the ACL is evaluated in a context with no HTTP request, so `method NONE` warns and logs anyway, and `src` does not take either. Not generating the transaction is the only thing that works. If those lines reappear, something really is dropping connections to the listener.
- **`allowedHosts` is empty for every client.** Fill it from a real measurement (`scripts/egress-audit.sh`), not from a guess. An allowlist written from imagination breaks the service at the worst moment and teaches everyone to widen it back to empty.
- **A browser-tier client's allowlist is not going to be a short list.** The first proxied apartment-watch run made **145 requests to 70 distinct hosts** for four listing sites. Six of those were the sites themselves; the rest was ad-tech the pages pull in — criteo, rubicon, adnxs, id5-sync, clarity.ms and so on. Anything driving a real browser has this shape, so an allowlist for one is either long, or regularly broken, or it has to be paired with blocking those requests in the browser instead. `apartment-watch` excluded uBlock Origin from Camoufox deliberately (startup cost, and its cache is on a read-only filesystem); revisiting that would probably be a precondition for allowlisting any browser-tier client, not a separate optimisation. Non-browser clients — smitele-bot, `finance/money`'s API calls — do not have this problem.

### Internal destination isolation

Squid denies private, tailnet, loopback, link-local and multicast destinations
before any client allow rule. NetworkPolicy also excludes those IPv4 ranges;
`networkPolicy.privateParents` grants only the reviewed parent transport
(`100.121.204.109:3129`). That transport exception does not authorize clients to
CONNECT to tailnet destinations. No IPv6 egress is granted.
