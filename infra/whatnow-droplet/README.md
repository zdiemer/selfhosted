# Whatnow production droplet

This directory owns the production host configuration. The application repo owns
application code and image builds; its old `deploy/provision.sh`, `cf-firewall.sh`
and manual `.env` instructions are superseded here.

## Tailnet

Operator SSH reaches this host over Tailscale, so the DigitalOcean cloud
firewall (`infra/provider-iac/digitalocean`) has no public port 22. The playbook
installs and starts `tailscaled`; enrollment is a one-time step outside Ansible:

```sh
# A single-use, pre-authorized key tagged tag:whatnow (Tailscale API or admin
# console), delivered on stdin so it never lands on disk or in argv.
ssh root@whatnow 'tailscale up --auth-key=file:/dev/stdin --advertise-tags=tag:whatnow \
  --hostname=whatnow --accept-dns=false' <<< "$AUTH_KEY"
```

`tag:whatnow` is defined in `infra/provider-iac/tailscale/policy.hujson`. Members'
devices reach it; it opens no connection into the tailnet, which the policy's
own tests assert (Tailscale refuses a policy whose tests fail). Tagged devices
do not have expiring node keys. `--accept-dns=false` keeps the droplet's
resolver as it was. The origin firewall also drops container traffic to
`tailscale0`, so the app cannot use the tailnet even if the policy changed.

The `whatnow` SSH alias points at the tailnet address, with `HostKeyAlias
64.227.0.147` so the existing pinned host key still verifies:

```
Host whatnow
  HostName <tailnet IPv4 of whatnow>
  HostKeyAlias 64.227.0.147
  ProxyCommand tailscale nc %h %p   # where the client's tailscaled is userspace
```

If Tailscale on the droplet is down, use DigitalOcean's Recovery Console.
Do not reopen public SSH to get in.

## Apply desired state

Prerequisites: `uv`, Python 3 with PyYAML, 1Password CLI access to the `homelab`
vault, and SSH alias `whatnow` with User opsadmin (see [migration](../droplet-common/README.md)). The shared `op-session.sh` helper
obtains the existing vault session. SSH host-key checking remains enabled.

```sh
infra/whatnow-droplet/apply.sh --check --diff  # drift preview on a managed host
infra/whatnow-droplet/apply.sh                # apply and check site health
```

Ansible Core is pinned by the wrapper. The public Docker signing key is vendored
from `https://download.docker.com/linux/ubuntu/gpg` so key changes are reviewed
and dry runs can compare its content without downloading it. `inventory.yml` selects the host;
`config.yml` pins application and Caddy versions, interfaces and Cloudflare CIDRs.
To release or roll back, change `whatnow_tag`, commit, then apply. Images are pulled
before the runtime environment changes. The application image version is never
read from a mutable `latest` tag or the secret file. Changes to runtime config
recreate containers so bind-mounted Caddy files cannot retain an old inode.

The playbook manages Docker installation (Ubuntu 24.04 amd64), Compose, Caddy,
registry authentication, application environment, bounded logs, cache maintenance,
and the persistent origin firewall. It preserves application data and TLS volumes.
Container health and public HTTPS must pass before an apply succeeds. A second
unchanged apply should report zero changes. Package upgrades and host reboots are
separate maintenance operations.

Artwork maintenance runs every five minutes under a nonblocking lock. It caps
the entire `data/art` tree at 8 GiB and evicts oldest files until the filesystem
also has 3 GiB available. Eviction goes 256 MiB below the cap. A full scan
stats every art file (about 166,000) and read ~650 MB of filesystem metadata,
more than the droplet's whole page cache, so a run scans only when it must:
it records the art total and the filesystem's used bytes after each scan, and
skips while that total plus all filesystem growth since stays under the cap,
the disk reserve holds, and the record (`/var/lib/whatnow-art-evict.json`) is
under a day old. All artwork can be fetched again; databases and other
files outside `data/art` are untouched. The old screenshot-only 6 GiB daily
limit missed growth in headers, covers and achievement images, causing the
2026-10-25 disk-full outage. Run `/opt/whatnowgg/art-evict.sh --full` for an immediate full scan and cleanup.

Alloy probes `https://whatnow.gg/healthz` through Cloudflare and Caddy using a
strict HTTP 200 check (`instance="whatnow"`). The Grafana public-hostname rule
routes failures through `ntfy-primary`. With the shared four-minute probe
interval and five-minute pending period, notification is not instantaneous.

## Secrets

The **1Password `homelab/whatnow-production` item** is the source of truth:

- `app.env`: production dotenv configuration, including the existing session
  secret, password pepper and provider credentials. Do not add `WHATNOW_TAG`.
- `docker.json`: Docker authentication containing only the GHCR pull credential.
  Use a dedicated `read:packages` credential.

Edit these fields in 1Password, then run `apply.sh`. Do not edit the droplet.
The password pepper must be preserved: changing it invalidates existing password
hashes. Session-secret rotation invalidates sessions. Neither is regenerated by
this playbook.

The one-time adoption imported the existing environment and registry credential
without exposing values and verified their vault round trip. `import-existing.py`
is the adoption helper; it refuses to overwrite an existing vault item. It needs
an authenticated `op` session, and captures SSH output in process memory only.

The wrapper fetches secrets into a private tmpfs directory and cleans up on exit.
Ansible stages transfers under `/run` remotely, suppresses secret task output and
diffs, and writes root-owned mode-0600 files on the droplet. Runtime `.env` and
Docker credentials **still exist on the droplet's disk**, and Docker environment
values are visible to root. This is centralized secret management, not protection
against host-root compromise. Whole-disk backups contain those files too. No vault
access credential is installed on the droplet.

## Origin firewall

`whatnow_origin` is an isolated nftables table. Its prerouting hook runs before
Docker DNAT, so both Docker-published ports and host listeners are covered. On
`eth0` and `eth1`, TCP 80/443 admits only Cloudflare IPv4/IPv6 ranges. UDP 443 is
closed; Cloudflare uses TCP to this origin. SSH and other services are unaffected.
UFW admits SSH only on `tailscale0`. The `ssh_firewall` tag installs that rule
before removing the public OpenSSH rules for both address families. Join the
tailnet and test a fresh SSH connection before applying this tag. UFW admits
web traffic on ports 80 and 443. The earlier nftables hook filters Cloudflare sources.
This avoids stale UFW source ranges blocking a future Cloudflare range update.

The table is replaced in one nftables transaction, after syntax validation.
A systemd unit loads it at boot; Docker requires that unit before starting.
Every apply also reconciles runtime rules. No firewall restart is required for
range updates, and the same CIDRs generate Caddy's trusted-proxy configuration.
Review `https://www.cloudflare.com/ips-v4` and `/ips-v6` when updating ranges;
commit changes to `config.yml`, then apply. Failed downloads never empty the live
allowlist because deploy does not fetch its firewall inputs dynamically.

Verify from outside Cloudflare:

```sh
curl --noproxy '*' --connect-timeout 5 --max-time 8 \
  --resolve whatnow.gg:443:64.227.0.147 https://whatnow.gg/healthz
# Must fail to connect/time out; it must not return HTTP 200.
curl -fsS https://whatnow.gg/healthz
# Must succeed through Cloudflare.
```

Keep Cloudflare proxying enabled and TLS in Full (strict) mode. Caddy's existing
HTTP ACME challenge must remain reachable through Cloudflare; do not add an edge
rule that blocks `/.well-known/acme-challenge/`. Restricting source ranges does not
prove a request belongs to your Cloudflare zone: authenticated origin pulls or a
tunnel would be a separate, stronger identity control.
See [the origin identity plan](../../plans/whatnow-origin-identity.md) for the proposed zone-specific
client certificate, required Cloudflare access, staged enforcement and rollback.

## Recovery and scope

For a replacement Ubuntu 24.04 amd64 droplet: install the SSH key, update the SSH
alias/inventory, restore the data and Caddy volumes from backup, verify interface
names, then apply. Preserve the vault item. Point Cloudflare at the replacement
origin. The initial apply needs SSH and Python; an initial `--check` cannot fully
simulate services/directories that do not exist yet.

Droplet creation, DigitalOcean backup scheduling, DNS and Cloudflare account
settings are not managed by this host playbook. The separate
[provider IaC stacks](../provider-iac/README.md) are prepared for import but not
yet deployed. No provider API credentials were
needed for adoption. This does not claim a whole-account Terraform migration.

For recovery from a bad CIDR change, SSH remains available: correct `config.yml`
and apply. Reverting the Git config and applying rolls back managed settings.
Do not flush the entire nftables ruleset. A reboot test should be done in a
maintenance window; normal verification checks unit dependencies and reloads the
firewall without restarting Docker or rebooting the host.

## Container containment and reboot maintenance

The app is capped at 512 MiB RAM, 0.75 CPU and 128 processes; Caddy at 96 MiB,
0.25 CPU and 64 processes. Limits are variables in `config.yml`. Both containers
have read-only roots, bounded tmpfs, dropped capabilities and no-new-privileges;
Caddy retains only NET_BIND_SERVICE. This reserves host headroom and confines an
OOM to its container. It does not make application-level DoS impossible.

The firewall blocks Docker bridges from cloud metadata and host services, and
blocks private/tailnet/link-local destinations through the droplet's physical
interfaces. Same-bridge Caddy/app communication and public Internet access remain.
The host retains metadata access for OS/provider tooling. Every apply checks both
container network namespaces for blocked metadata and host SSH, public HTTPS,
container limits, and Caddy-to-app health. The host private address in the check
must be updated if moving this deployment to a different droplet/VPC.

```sh
# Explicit, disruptive maintenance: reboot, wait for recovery, verify containment,
# and reapply/check desired state. Normal apply never reboots automatically.
infra/whatnow-droplet/apply.sh --reboot
```

### Memory headroom

The 1 GiB host has a dedicated 1 GiB `/swapfile-whatnow`, persisted in fstab,
with swappiness 10. Provisioning preserves an existing swap file and requires
4 GiB free before creating one, leaving the artwork guard's 3 GiB disk reserve.
Application and proxy limits remain 512 MiB and 96 MiB. Swap is an emergency
buffer, not additional application capacity.

Artwork cleanup retains at most 10,000 candidates per scan and has a two-minute
runtime limit (ten-second forced-stop grace). Its nonblocking file lock prevents
overlapping scans. A timeout leaves remaining work for the next five-minute run.
The application admits at most four artwork downloads and one cover conversion,
streams downloads with an 8 MiB cap, and rejects cover decodes above 12 million
pixels. Busy artwork returns retryable HTTP 503 rather than queuing more work.
