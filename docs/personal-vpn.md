# Personal VPN: browsing through home

Two cluster nodes, **zachd-ubuntu-4** and **zachd-ubuntu-6**, are Tailscale exit
nodes. A phone or laptop that picks one sends all its traffic through the house
and comes out of the home connection. That is useful on public or flight Wi-Fi,
for sites that expect a home IP, and for LAN-only devices such as the NAS web UI.
Both nodes also advertise the home LAN (`192.168.4.0/22`) as a subnet route, so
LAN addresses work even without an exit node selected.

Nothing new runs for this. It's the Tailscale client you already have. The node
side is `exit_node` in each node's
[`ansible/inventory/host_vars`](../ansible/inventory/host_vars/) file, applied by
[infra/node-configuration](../infra/node-configuration/README.md#tailscale-exit-nodes),
and the auto-approval is in the
[tailnet policy](../infra/provider-iac/tailscale/policy.hujson).

## Using it

| Device | Turn it on |
|---|---|
| iPhone / iPad | Tailscale app → **Exit Node** → pick `zachd-ubuntu-4` (or **Recommended/Auto** if offered). |
| Android | Tailscale app → **Exit Node** → pick `zachd-ubuntu-4`. For LAN addresses, Settings → **Use Tailscale subnets** on. |
| macOS | Menu-bar Tailscale icon → **Exit Node** → `zachd-ubuntu-4`. Settings → **Use Tailscale subnets** for LAN addresses. |
| Windows | Tray icon → **Exit nodes** → `zachd-ubuntu-4`. **Use Tailscale subnets** in the same menu. |
| Linux | `sudo tailscale set --exit-node=zachd-ubuntu-4`. Add `--accept-routes` for LAN addresses, on a laptop away from home only (see below). |

Turn it off the same way: **Exit Node → None**, or `tailscale set --exit-node=` on
Linux.

- **Allow LAN access**, the toggle beside the exit node, is about the network
  you're *on* (a hotel printer or a Chromecast on the same Wi-Fi), not the home
  LAN. Leave it off on untrusted Wi-Fi.
- **DNS** already resolves through home: the tailnet's global nameservers are
  the cluster's AdGuard ([infra/adguard](../infra/adguard/README.md)), with
  or without an exit node, so ad blocking follows you.
- **Auto-connect.** The iOS app can turn itself on for untrusted Wi-Fi under
  Settings → **VPN On Demand**. It reconnects with the last exit node.

## Checking it works

1. On cellular, open an IP checker (any "what is my IP" page, or
   `curl https://ifconfig.me`): it should show the home public IP, not the
   carrier's.
2. Open `https://192.168.4.36` (the NAS, which isn't on the tailnet). It
   loads through the subnet route.

## When something is off

- **One exit node is down.** Pick the other. A node rebooting, being unplugged
  or upgraded drops your traffic until you do. The LAN subnet route fails over
  between the two by itself.
- **Slow.** Home *upload* speed is the ceiling for everything you do through
  it, and video calls from home compete with it.
- **A site blocks you or loops on captchas.** It dislikes the home IP or a
  VPN in general. Switch the exit node off for that site.
- **The exit node isn't in the list.** It stopped advertising. Run
  `ansible/check.sh --limit zachd-ubuntu-4` and look for `Tailscale advertises
  exactly the inventory's routes`; `ansible/apply.sh zachd-ubuntu-4` puts the
  advertisement back. In the admin console, the node's **Edit
  route settings** should show *Exit node* and `192.168.4.0/22` approved. The
  policy's `autoApprovers` approves them, so a manual approval there means
  the policy changed.

## Rules for the cluster side

- Don't run `--accept-routes` on a cluster node or any machine that lives on
  the home LAN. Tailscale's routing table is consulted before the main one on
  Linux, so that machine would send its own LAN traffic in a loop through the
  tailnet.
- To move the exit elsewhere, move `exit_node` between the two nodes' host_vars
  files and run `ansible/apply.sh` on
  both the old and the new node. The old one is withdrawn, and the new one is
  approved by policy. Prefer a wired, always-on node outside the control plane.
