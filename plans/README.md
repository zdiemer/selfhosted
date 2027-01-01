# plans

Designs for work that isn't done yet, one Markdown file per plan.

Everything else in this repo documents something that *runs* — a chart, its
values, the reasoning behind its current shape. This folder is the other half:
changes that are decided but not deployed, usually because they're blocked on
hardware, on a purchase, or on a maintenance window. Each plan has a tracking
issue, linked at the end of its status, with one sub-issue per step. The issues
say what's next; the plan says why.

A plan earns a file here when the reasoning behind it is worth more than the
diff that eventually implements it — the constraints that were measured, the
approaches that were ruled out and why, the order the steps have to happen in.
That context is expensive to rebuild and easy to lose between the conversation
that produced it and the evening months later when there's time to do the work.

When a plan is executed, the durable parts move into the READMEs of whatever it
touched and the file is deleted. A plan left here after its work has shipped is
a stale plan, and will be read as a live one.

| Plan | What it covers | Status |
|---|---|---|
| [`network-segmentation.md`](network-segmentation.md) | Splitting the flat `192.168.4.0/22` home LAN into cluster / trusted / untrusted VLANs, with the NAS dual-homed by direct IP on two of them and the SMS relay handset moved to wired isolation. Requires replacing the eero's routing and the unmanaged switch. | Not started — blocked on hardware. #191 |
| [`automated-cluster-agent.md`](automated-cluster-agent.md) | Bounded cluster repairs, independent verification, automatic tested merges/deployments, and escalation policy. | Planned — implementation not started. #192 |
| [`provider-iac-adoption.md`](provider-iac-adoption.md) | Complete live adoption of DigitalOcean, Cloudflare DNS, and Tailscale resources with the prepared OpenTofu tooling. | Steps 1–4 done 2026-12-28: all four stacks adopted and converged. Left: a state restore check, tagging egress, a drift check. #175 |
| [`whatnow-origin-identity.md`](whatnow-origin-identity.md) | Add zone-specific authenticated origin pulls for Whatnow, with a dedicated tunnel as an alternative. | Planned — blocked on Cloudflare SSL API access. #182 |
| [`laundry-completion.md`](laundry-completion.md) | Commission sensors, calibrate real appliance cycles and verify received notifications. | Sensor wired, firmware builds — blocked on soldering the header, then flash. #193 |
| [`keepass-completion.md`](keepass-completion.md) | Finish vault/client adoption, conflict testing and recovery validation. | Services deployed — owner workflow unfinished. #194 |
| [`steam-moonlight-completion.md`](steam-moonlight-completion.md) | Complete Steam login, Moonlight pairing and real game/input/persistence validation. | Infrastructure deployed — real client session unverified. #195 |
| [`legacy-mmo-completion.md`](legacy-mmo-completion.md) | Finish FFXIV 1.0 and SMT IMAGINE client testing and set up both games through the private `romnas` repo. | Testing unfinished — Romnas setup pending. #196 |
| [`ios-device-gateway.md`](ios-device-gateway.md) | Dedicated iOS device for iMessage gateway and low-latency browser gaming, with app/file management and battery monitoring. | Design agreed — hardware selection and same-device feasibility tests first. #453 |
| [`mac-mini-ci.md`](mac-mini-ci.md) | Used 16 GB Apple Silicon Mini for private macOS CI, development VM, Rosetta compatibility tests and tailnet browser access. | Planned — hardware purchase and access/VM validation pending. #452 |
| [`agent-host-daemon.md`](agent-host-daemon.md) | Sandboxed daemon on nodes, the workspace pod, Mac and Windows that lets Claude/Codex sessions run commands and read context, with a read-only tier that needs no approval and named actions that the owner approves out of band. Also covers messaging and resource claims between sessions, and a Chrome/Firefox extension that drives the owner's real browser in an agent window. | Design agreed 2026-12-24 — phase-0 spikes next; no installs or ACL changes. #449 |
| [`talaria-postgres-failover.md`](talaria-postgres-failover.md) | Automatic failover for Talaria's 376 GB PostgreSQL using CloudNativePG, with the Kubernetes API as witness. Covers the migration from the hand-built primary/standby StatefulSets on ubuntu-3/ubuntu-5, the local-storage choice (tested), fencing caveats by operator version, and failover drills. | Design agreed 2026-12-24. OOM fix rolled out; operator 1.31.0 installed; static local PVs approved and tested. Migration switched to logical replication (musl→glibc collation). #450 |
| [`distributed-node-storage.md`](distributed-node-storage.md) | Unequal node-disk inventory, parity storage shortlist and migration feasibility gates; preserve NAS. | Inventoried — two-host protection; full redundancy may wait for repair; provider and sizing pending. #197 |
| [`node-hardware-upgrades.md`](node-hardware-upgrades.md) | RAM for the four nodes whose memory is nearly all reserved (3, 4, 5, 1), a new root disk for ubuntu-1, extra NVMe on the MS-01/MS-A2, a NAS cold spare and expansion trigger, and drives for the Pi's empty DAS as an on-site copy of the restic backups. Measured slot and usage inventory for every node. | Planned 2026-12-26. Bought 2026-12-29, none installed: ubuntu-3 RAM, ubuntu-1 RAM and NVMe; NAS is 8×28 TB RAIDZ2 at 65% with all 8 bays full, cold spare recommended. #451 |
| [`secrets-scoping.md`](secrets-scoping.md) | Service-scoped secrets: per-service and tier 1Password vaults, an in-cluster Connect server, the External Secrets Operator with one SecretStore per namespace, charts with no secrets in Helm values, and the agent workspace on its own credentials instead of the owner's password. | Design agreed 2027-01-01. Step 1 (owner: Connect availability, vault layout) next. #630 |
| [`gitops-cd.md`](gitops-cd.md) | Build on PR, push immutable `<sha>` images on merge, approve by merging a bump PR in selfhosted, Argo CD syncs. Imperative infra charts stay manual-sync until their pre-flight becomes hooks. Pilot: money. | Design agreed 2027-01-01. Needs the secrets plan for any chart with secrets. #631 |

## Other open work

- [Droplet recovery rehearsal](../infra/droplet-recovery/README.md): procedure
  prepared, actual provider-backup restore and clean-host rebuild untested.
  Explicitly deferred by the owner; do not silently reactivate it.
- Laptop-6 stability: the node is back on its normal kernel,
  `6.17.0-29-generic`, and schedulable. The `6.17.0-22-generic` observation
  run is over. The cause is confirmed bad RAM (one faulty DRAM column,
  fenced off with `memmap` for now), not the kernel, and the next step is issue #169 (laptop-6: run memtest86+ and decide
  whether it stays a worker). BIOS remains unchanged.
- zodemu's release job on the win11 runner: the guest was reprovisioned
  (#176) and its runners are online, but no release has run there yet. The
  next release proves it, or run `release.yml` by hand against an existing
  tag; don't cut a tag just to test. Setup is in `dev/win11/README.md`.

Offsite cluster backups were explicitly declined on cost grounds; they are not
an unfinished implementation to restart. Application feature backlogs in sibling
repositories remain in those repositories rather than being duplicated here.
