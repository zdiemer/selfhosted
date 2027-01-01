# Cold start after a full power loss

Use this when every node, the NAS and the network went down together and are
coming back. Nothing is lost; the cluster has to come back up on its own, and
several things don't. For lost data or a rebuilt node, use
[disaster-recovery.md](disaster-recovery.md).

The checks below are ordered so that each one removes a cause of the symptoms
in the next. Every item is something that actually failed on 2026-12-03 (see
the incident record at the end).

## 0. Before it happens

- **DHCP reservations for every node.** Node IPs come from the router's DHCP.
  After a power loss the router can hand out different leases, and every later
  step goes wrong when that happens. **In place since 2027-01-01 (#168):** the
  eero (Settings → Network settings → Reservations & port forwarding) reserves
  all ten nodes, TrueNAS (.36), the wake-relay Pi (.20) and the SMS handset
  (.24), each at its current address. The IPs and MACs are the ones in
  `infra/wake-relay/nodes.json`. A new node needs a reservation before it
  joins, at the address it will keep.
- **BIOS: restore on AC power loss = Power On.** Otherwise a node waits for a
  button press. The laptops run without batteries on purpose (fire risk), so
  they have no ride-through and their firmware usually lacks that setting:
  enable "Power on with AC attach" / "Wake on AC" instead. A laptop can also
  lose its boot entry ("no boot device") and need the console.
- **Wake-on-LAN as the fallback.** The OS side is armed on every wired node
  (`infra/node-configuration/apply.py --wake-on-lan`). It only helps after a
  power loss if the firmware keeps the NIC powered in S5 and something on the
  LAN is up to send the packet. zachd-ubuntu-laptop (USB-C Ethernet) and
  laptop-6 (Wi-Fi only) cannot wake this way.
- **The sender is the Raspberry Pi `raspberrypi`** (192.168.4.20), running
  [infra/wake-relay](../infra/wake-relay/README.md). It boots by itself on
  power (plug-pull tested 2026-12-29: first wake round 66 s after power-on), and every 3 minutes it sends WoL to every down node and an AMT
  power-on to zachd-ubuntu-3/-4 if AMT reports them off. From the phone
  (Tailscale app + Termius): `ssh zachd@raspberrypi`, then `wake-cluster` for
  status and `wake-cluster wake` to force a round.
- **State on 2026-12-29** (#330): zachd-ubuntu-1 is set to power on after AC
  loss (set from Linux through `thinklmi`), and WoL woke it from poweroff.
  zachd-ubuntu-3/-4 have AMT. The HP `hp-bioscfg` interface refuses every
  write, and -4/-5/-6 are AMI with no OS interface, so they and TrueNAS still
  need a console visit for AC restore. TrueNAS's NIC shows `Wake-on: g`. The
  first outage will show which nodes the Pi actually wakes. Check
  `wake-cluster log` on the Pi afterwards and record it here.
- **UPS with orderly shutdown** (planned): the router, switch, NAS and the
  battery-less laptops on battery outlets, NUT clients on every node, the NAS
  last, and the UPS cutting its output after shutdown so returning mains
  power-cycles the machines and "restore on AC" boots them.

- **Only one control-plane node came back?** The cluster has no etcd quorum
  and nothing schedules. Get a second one up first (Pi `wake-cluster`, AMT on
  -3). Reset only as a last resort, following
  [etcd-single-survivor.md](etcd-single-survivor.md).

## 1. Power-on order

1. Router and switch. Wait until DHCP answers; nodes that boot first may not
   get their address.
2. TrueNAS. Storage and the registry's blobs live there.
3. Control-plane nodes (`kubectl get nodes` shows `control-plane,etcd`).
   etcd needs two of three.
4. Workers, then laptops.

## 2. Nodes

```sh
kubectl get nodes -o wide
tailscale status | grep zachd-ubuntu
```

**NotReady but answering on Tailscale.** Compare the node's real address with
its InternalIP:

```sh
tailscale ssh root@<node> 'ip -4 -br addr; systemctl is-active k3s k3s-agent'
```

- Control-plane node on the wrong IP: k3s exits with
  `listen tcp <old-ip>:2380: bind: cannot assign requested address` (etcd is
  pinned to its address). Restore the reservation and reboot, or as a
  temporary fix add the old address beside the new one, which is lost on
  reboot:
  `ip addr add <old-ip>/22 dev <iface> && systemctl restart k3s`.
- Agents re-register on a new IP by themselves, but then see step 3.

**NotReady and not answering anywhere** (no ARP, offline on Tailscale): it
is off, at a BIOS prompt, or crashed. Attach a display.

## 3. Any node changed IP: reapply the node firewall

`infra/host-containment` allows VXLAN (8472) and kubelet (10250) only from an
nftables `@nodes` set of node IPs. A node on a new address shows Ready but has
no pod network. Its pods can't reach DNS, the registry or each other, and
image pulls fail with `lookup ...: Try again` or time out.

```sh
python3 infra/host-containment/apply.py --apply --node <each other node>
python3 infra/host-containment/apply.py --apply --node zachd-ubuntu --via-kubernetes
```

The bulk `--apply` stops at zachd-ubuntu (Tailscale SSH to itself fails), so
run it per node.

## 4. Platform singletons

Pods on an unreachable node are evicted after 5 minutes by default. The
registry, `authelia-redis` and the democratic-csi controllers fail over after
30-60s (#110). A replacement that needs an RWO volume still waits for the
volume to detach from the dead node, which can take minutes unless the old node
comes back.

| If this is down | You see |
|---|---|
| `infra/registry` | ImagePullBackOff on every first-party image (`registry.zachd.duckdns.org/...`) on rescheduled pods |
| `auth/authelia-redis` | Authelia CrashLoopBackOff (`redis connection error`); every gated site down |
| democratic-csi controllers | Pods stuck `ContainerCreating` with attach errors |

When the registry is Ready, delete pods sitting in pull backoff instead of
waiting out the up-to-5-minute retry:

```sh
kubectl get pods -A --no-headers | awk '$4 ~ /ImagePullBackOff|ErrImagePull/ {print $1, $2}' \
  | while read ns p; do kubectl -n $ns delete pod $p --wait=false; done
```

## 5. Ingress: probe every Traefik replica

Traefik downloads its CrowdSec bouncer plugin at startup. A replica that boots
before the internet is reachable comes up without it and returns **404 for
every host**, so one request in three fails cluster-wide. Some apps then spin
forever, and CrowdSec may ban you (step 6).

```sh
for ip in $(kubectl -n kube-system get pods -l app.kubernetes.io/name=traefik -o jsonpath='{.items[*].status.podIP}'); do
  printf '%s ' $ip; curl -sk -o /dev/null -w '%{http_code}\n' --resolve games.zachd.duckdns.org:8443:$ip https://games.zachd.duckdns.org:8443/
done
```

Delete any replica that disagrees. Its logs show
`invalid middleware "kube-system-crowdsec-bouncer@kubernetescrd"`.

## 6. CrowdSec banned you

The broken replica's 404s look like `http-probing`. A ban covers every host
behind Traefik, so it looks like several unrelated sites failing at once
(a 403 on Talaria, gamedex loading forever).

```sh
kubectl -n crowdsec exec deploy/crowdsec-lapi -- cscli decisions list
kubectl -n crowdsec exec deploy/crowdsec-lapi -- cscli decisions delete --ip <your-ip>
```

The home IPv6 prefix is whitelisted through a parser kept in the vault (see
`infra/crowdsec/values.yaml`). A home IPv4 address is not.

## 7. Device plugins and GPUs

- `UnexpectedAdmissionError` pods were admitted before a device plugin
  registered. Their replacements succeed; delete the leftovers.
- Steam's `devic.es/steam-display` finds the GPU by `/dev/dri/by-path`
  because the DRM card number changes between boots (#111). If Steam is Pending
  with `Insufficient devic.es/steam-display`, check that
  `kubectl get node zachd-ubuntu-6 -o jsonpath='{.status.allocatable}'` shows
  it, and look at `/dev/dri` on the node.

## 8. Things that just take time

- Postgres after an unclean shutdown replays WAL before it accepts connections
  (Talaria ~10 minutes; bitmagnet too). Dependents crashloop until then. Don't
  restart the database.
- Pods with long grace periods (Talaria workers: 30 minutes) sit in
  `Terminating` on a node that came back.

## 9. Application state left behind

- `smitele-bot-s2collector` uses an O_EXCL lock file with no staleness check.
  A run killed mid-flight leaves `/matchdata/smite2/prime-collector.lock`, and
  every later run fails with `FileExistsError`. When no collector is running,
  delete it from a pod that mounts the volume read-write (the bot and web pods
  mount it read-only).
- SMS relay: `/api/health/gateway` 503 means the Android handset's gateway app
  stopped serving. See [sms-gateway-recovery.md](sms-gateway-recovery.md).

## 10. Clean up and confirm

Failed Jobs from the outage keep the status page red after the CronJob
recovers. Delete them once a newer run has succeeded.

```sh
kubectl get nodes
kubectl get pods -A | grep -vE 'Running|Completed'
kubectl get deploy,sts -A | awk '{split($3,a,"/"); if (a[1]!=a[2]) print}'
kubectl get ds -A
kubectl get pvc -A | grep -v Bound
```

Then the status page (`status.zachd.duckdns.org`).

## Incident record: 2026-12-03

Power was lost around 17:38 UTC with nobody home. Every node went down
uncleanly. The owner powered machines back on from about 01:40 UTC.

| Failure | Cause | Fix |
|---|---|---|
| zachd-ubuntu-5 NotReady, k3s crashlooping | Router handed it a new IP; etcd is pinned to the old one | Old IP re-added by hand; DHCP reservations needed |
| Authelia down; registry, storage controllers, Talaria Redis unavailable | All four were scheduled on zachd-ubuntu-5 | Eviction; 30-60s failover tolerations (#110) |
| Registry slow to start on a new node | Recursive `fsGroup` chown over every blob | `fsGroupChangePolicy: OnRootMismatch` (#110) |
| whatnowgg could not be pulled | Hand-made `ghcr-pull` secret held a dead PAT; nodes had the image cached | Pull secret rendered from the vault, checked before deploy (whatnowgg #41) |
| laptop-2 Ready but no DNS or image pulls | New IP not in the node firewall's `@nodes` set; also host DNS ran through AdGuard over the pod network | host-containment reapplied; nodes resolve upstream directly (#112) |
| ~1 in 3 requests 404 on every host | One Traefik replica started without its CrowdSec plugin | Replica deleted |
| Talaria 403, gamedex loading forever | CrowdSec banned the owner's home IP after those 404s | Ban removed; home prefix whitelisted |
| Steam and Sunshine Pending | GPU became `card0` instead of `card1` | Device plugin uses `/dev/dri/by-path` (#111) |
| s2collector failing | Stale lock file from the killed run | Lock removed by hand |
| SMS relay degraded | Gateway app on the handset not serving | Restart the app (owner) |
| laptop-2 would not boot | BIOS lost its boot entry | Owner, at the console |

Still open:
- UPS and NUT
- Vendor the Traefik plugin instead of downloading it at startup
- A staleness check for the s2collector lock
- Failover tolerations for `talaria-redis`
