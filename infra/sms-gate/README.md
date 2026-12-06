# sms-gate

A private [SMSGate](https://docs.sms-gate.app/getting-started/private-server/)
server, in the `infra` namespace. The SMS Gateway app on the handset registers
here in its **Cloud server** mode, and [`infra/sms-relay`](../sms-relay/) sends
through it instead of calling the phone directly.

## Why this exists

sms-relay used to talk to the phone in the app's **Local server** mode: an HTTP
listener on the handset at a LAN address. Android's Doze and app-standby are
built to stop exactly that — a background app holding a socket open on a
sleeping phone — and on a cheap handset no battery setting reliably stops them.
Over the 30 days before this chart, 23 of 32 texts failed with
`gateway unreachable`.

In Cloud server mode the phone holds nothing open. A send is queued **here**;
the server asks for a high-priority FCM push, which Android delivers through
Doze by design; the woken app fetches the message from this server, sends it,
and reports its state back. A sleeping phone delays a text by seconds instead of
failing it.

```
sms-relay ──3rdparty API (in-cluster)──▶ sms-gate ──"wake device X"──▶ api.sms-gate.app ──FCM──▶ phone
                                             ▲                                                  │
                                             └──── device API, via Cloudflare tunnel ◀──────────┘
                                                   (fetch queued message, report state)
```

### What leaves the house

The server has no Firebase project of its own, so the **wake-up** is relayed by
the public SMSGate server (`gateway.upstreamUrl`). What crosses is the device's
push token and a wake-up — not the message body or the recipient. Bodies stay in
this server's database and are fetched by the phone directly. After processing,
the worker replaces stored bodies and numbers with hashes.

## Reachability: the Cloudflare tunnel, not DuckDNS

The phone must reach this server from wherever it is. `*.zachd.duckdns.org`
resolves to tailnet addresses, and Tailscale on this handset is as unreliable as
the LAN listener was. So the device API is published on
`sms-gate.diemer.codes` through the shared tunnel (`infra/cloudflared`), and
**only** the device API:

| Path | Where it is reachable | Who calls it |
|---|---|---|
| `/api/mobile/v1/*` | public, via the tunnel | the Android app |
| `/api/3rdparty/v1/*` | **in-cluster only** (Service `sms-gate:3000`) | sms-relay |
| `/health/*` | in-cluster only | kubelet |

The public route is gated by the server itself — a new device needs the private
token, every other call a per-device token — and rate-limited per client IP. See
`templates/ingress.yaml`.

### Cloudflare (manual, once)

The hostname → origin map lives on the tunnel in the dashboard, not in git.
Zero Trust → Networks → Tunnels → the diemer.codes tunnel → **Public
Hostnames** → add:

- Hostname: `sms-gate.diemer.codes`
- Service: `https://traefik.kube-system.svc.cluster.local:443`
- Additional settings → TLS → **No TLS Verify: on**

`./upgrade.sh` probes the public host afterwards and expects a **401** from the
server. Anything else means the phone cannot get here.

## Deploy

```bash
eval "$(~/Code/selfhosted/scripts/op-session.sh ensure)"
./upgrade.sh
```

Secrets are in `op://homelab/infra-sms-gate/values.local.yaml`; the shape is in
`values.local.yaml.example`. Three generated values: the registration token and
two database passwords.

## Pointing the phone at it

The app's UI only offers "Local server" and "Cloud server". A private server is
the Cloud server switch with a different URL:

1. **Settings → Cloud Server**
   - **API URL:** `https://sms-gate.diemer.codes/api/mobile/v1` — the
     `/api/mobile/v1` suffix is required.
   - **Private Token:** `gateway.privateToken` from the vault
     (`secrets show infra/sms-gate` for the path; `op read` it).
2. **Home →** turn **Local server off**, **Cloud server on**, **Start service**.
   Choose **Sign Up**. The app shows the generated **username and password** —
   these are the API credentials sms-relay needs.
3. Battery: unrestricted / not optimized for the SMS Gateway app. Push wake-ups
   work without it, but it shortens the time to send after a wake.

Changing servers resets the app's credentials; re-registering issues new ones.

## Wiring sms-relay

sms-relay's provider stays `android_gateway`; its API flavour and URL change.
In sms-relay's vault item (`secrets edit sms-relay`):

```yaml
provider:
  gatewayApi: server
  gatewayUrl: http://sms-gate.infra.svc.cluster.local:3000/api/3rdparty/v1
secrets:
  gatewayUser: <username from step 2>
  gatewayPassword: <password from step 2>
```

then `./upgrade.sh` in `~/Code/sms-relay`. See that repo's README.

Verify end to end with a real send through sms-relay, and
`GET /api/health/gateway` there — in server mode it reports ok when this server
answers and has at least one registered device.

## Operating it

- **List devices / message state** (the send API is internal):
  `kubectl -n infra port-forward svc/sms-gate 3000:3000`, then
  `curl -u USER:PASS localhost:3000/api/3rdparty/v1/devices`.
- **Single replica.** Cache and pub/sub are in-memory; a second replica would
  need Redis for both.
- **Database.** MariaDB on a 2Gi `truenas-iscsi` volume, included in the weekly
  `infra` k8up backup. Losing it costs a phone re-registration and new
  sms-relay credentials — not messages; sms-relay is the system of record.
- **Upgrades.** Migrations run from the image's entrypoint on server start, so
  an image bump (Renovate) is the whole upgrade.
