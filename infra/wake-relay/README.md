# wake-relay: bring the cluster back after a power loss

After a full outage every node is off, so nothing inside the cluster can wake
anything, and the workspace (Signal, Happy) is down with it. wake-relay runs on
a box that boots by itself when power returns: the Raspberry Pi 5
`raspberrypi` (LAN 192.168.4.20, tailnet 100.114.147.87, Debian 13), on
Ethernet next to the switch. Pull-the-plug test on 2026-12-29: it answered
on the LAN 36 s after losing power (about 10 s of that unplugged), took
Tailscale SSH at 54 s, and finished its first wake round 66 s after power-on.
It has no RTC battery, so its clock is wrong until NTP syncs. Neither WoL nor AMT
digest auth cares. Security updates are installed by `unattended-upgrades`. A Pi has no power button and always boots on
power. It reaches the nodes two ways:

- **Wake-on-LAN** to every wired node. The OS side is armed by
  `infra/node-configuration/apply.py --wake-on-lan`. Firmware must keep the NIC
  powered in S5 (#330).
- **Intel AMT** power-on for zachd-ubuntu-3 (AMT 12, HTTP 16992) and
  zachd-ubuntu-4 (AMT 16, TLS-only 16993). Both run in Client Control Mode,
  activated from the OS with Intel's `rpc-go` (`rpc activate --local --ccm`),
  with power policy `SCHEME 1` ("ON in S0, ME Wake in S3, S4-5"), so AMT stays
  alive while the host is off. The admin passwords are in 1Password `homelab/infra-amt-<node>`.

A systemd timer runs `wake-cluster auto` every 3 minutes. It only acts on a
node that answers neither its probe port nor ping. It never power-cycles a
running machine, and it asks AMT to power on only a machine that AMT reports
as off (at most every 10 minutes per node). When you power a node off on
purpose, `wake-cluster hold <node> [hours]` keeps the timer away from it.

## From the phone

The phone needs the Tailscale app connected and an SSH client (Termius or
Blink). The Pi runs Tailscale SSH (`tailscale set --ssh`). Under the tailnet
policy's `check` action, a new session prints a login.tailscale.com link about
every 12 hours. Open it, approve, and the session continues.

```
ssh zachd@raspberrypi      # or root@; Termius: host raspberrypi, no key needed
wake-cluster              # status: up / boot.. / DOWN, plus AMT power state
wake-cluster wake         # wake everything that is down, now
wake-cluster wake u-5     # just one node (short names: u, u-1 … lap-2, truenas)
wake-cluster power u-4 reset   # AMT hard reset of a hung node (explicit only)
wake-cluster log          # what the timer has done
```

An iOS Shortcuts **Run Script Over SSH** one-tap button cannot complete the
`check` browser step. It needs an `accept` SSH rule for this device in
`infra/provider-iac/tailscale/policy.hujson` first. That rule is not in place.

## Install / update

```bash
eval "$(~/Code/selfhosted/scripts/op-session.sh ensure)"
RELAY_USER=zachd infra/wake-relay/install.sh root@raspberrypi   # over tailscale ssh
```

The installer copies the code to `/opt/wake-relay` and the inventory to
`/etc/wake-relay/nodes.json`. It writes `/etc/wake-relay/amt.json` (root,
0600) from the vault over ssh stdin, links `/usr/local/bin/wake-cluster`, and
grants the `wake-relay` group passwordless sudo for exactly that command. It
then enables `wake-relay.timer`. Node IPs and MACs live in `nodes.json`.
Change them there and re-run the installer.

## What still needs a person

| Node | Self-starts after AC loss | Remote wake |
|---|---|---|
| zachd-ubuntu-1 | yes (BIOS "After Power Loss = Power On", set from Linux via `thinklmi`) | WoL, tested 2026-12-29: woke from poweroff 159 s after the packet; packets from the Pi verified arriving |
| zachd-ubuntu-3 | needs BIOS visit (`hp-bioscfg` writes are refused) | WoL + AMT |
| zachd-ubuntu-4 | needs BIOS visit (AMI) | WoL + AMT |
| zachd-ubuntu, -5, -6 | needs BIOS visit | WoL only |
| zachd-ubuntu-2 (Mac mini) | probably (plug test decides) | WoL |
| laptop-2 | Wake on AC (BIOS) | WoL |
| laptop, laptop-6 | Wake on AC (BIOS) | none (USB-C NIC / Wi-Fi) |
| TrueNAS | needs BIOS visit | WoL (unverified) |

If WoL and AMT both fail for a node, only its button or a switched outlet
(#334) helps.

Probes: etcd members are checked on 6443, workers on 443 (the Traefik svclb on
every node), and TrueNAS on 443. `infra/host-containment` keeps kubelet
10250 cluster-only, so the relay cannot use it.

## Health on the status page

`wake-relay-health.service` serves `GET http://192.168.4.20:8091/healthz` and
nothing else. It runs as a DynamicUser with no secrets. It returns 200 when the
last wake round wrote `/var/lib/wake-relay/heartbeat.json` within 10 minutes,
or during the first 5 minutes after boot, and 503 otherwise. The JSON body
names any node the relay sees down. infra/cluster-status probes it once a
minute as the **Wake relay** check. The health check reads a heartbeat file
rather than asking systemd, because the Pi's sandboxed services cannot reach
the system D-Bus.
