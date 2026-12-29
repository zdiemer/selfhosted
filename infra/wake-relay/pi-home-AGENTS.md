# This machine: raspberrypi, the cluster's wake relay

Installed by `selfhosted/infra/wake-relay/install.sh`, which publishes this file
as `~/CLAUDE.md` and `~/AGENTS.md`. Edit it there, not here.

This Raspberry Pi 5 (LAN 192.168.4.20, tailnet `raspberrypi`) sits on the home
LAN and boots by itself whenever power returns. Its only job is to bring the
homelab k3s cluster back after a power loss. When it is being used, the cluster
is probably down, and so are the owner's usual agents (they run inside it).

## What you can do here

```
wake-cluster              # status of every node: up / boot.. / DOWN, AMT power state
wake-cluster wake [node]  # send Wake-on-LAN (and AMT power-on for u-3/u-4) to down nodes
wake-cluster log          # what the 3-minute timer (wake-relay.timer) has already done
wake-cluster power u-4 reset   # AMT hard reset: ONLY for a node that is hung (DOWN, AMT says "on")
wake-cluster hold NODE 24 / unhold NODE
```

Short names: `truenas`, `u` (zachd-ubuntu), `u-1` … `u-6`, `lap`, `lap-2`, `lap-6`.

## Order of a cold start

TrueNAS (storage) first, then the etcd members (u, u-3, u-5), then workers. The
timer already wakes everything every 3 minutes. Your work is reading the
status, waiting, and telling the owner which nodes stay DOWN. Those need a
button press, or someone at home.

The full runbook is `docs/cold-start.md` in the selfhosted repo
(github.com/zdiemer/selfhosted). It covers IP changes, Traefik, CrowdSec bans
and the steps after the nodes are up. This Pi has no kubeconfig and no
cluster credentials, by design.

## Do not

- power-cycle or reset a node that is up or booting
- send AMT `off`/`cycle`/`reset` without the owner asking for that node
- edit `/etc/wake-relay/*` by hand. Re-run the installer from the repo.
- print `/etc/wake-relay/amt.json` (AMT admin passwords)
