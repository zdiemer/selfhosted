# Node RAM and storage upgrades

Status: bought, nothing installed yet: RAM for ubuntu-3 (RAM upgrade 1) and
ubuntu-1 (RAM upgrade 4), ubuntu-1's NVMe (storage upgrade 1) and ubuntu-5's
NVMe (storage upgrade 2). Measured
read-only on 2026-12-26 with DMI tables, `lsblk`, `df`, `kubectl top` and pod
memory requests. Node names omit the `zachd-ubuntu`
prefix; "base" means `zachd-ubuntu` itself.

The goal is to spend only where the cluster will use the extra capacity right
away. RAM helps on a node whose pods have already reserved most of its memory.
That reservation (pod memory requests) decides where new pods can be scheduled,
not current usage. Storage helps where a disk is close to full, or where an
empty slot can give the [distributed storage plan](distributed-node-storage.md)
a raw device without repartitioning a root disk.

## RAM

### Measured

"Reserved" is the sum of running pods' memory requests. "Allocatable" is what
the kubelet offers after its own reservations.

| Node | Machine, CPU | Installed | Slots | Reserved / allocatable | In use |
|---|---|---|---|---:|---:|
| base | HP ProDesk 400 G2 Mini, i3-6100T (4 threads) | 1× 16 GB DDR4-2133 SODIMM | 1 of 2 free | 5.0 / 14.8 GiB | 6.4 GiB |
| 1 | Lenovo ThinkCentre M725s, Ryzen 3 PRO 2200G (4 cores) | 8 + 16 + 16 GB DDR4-2667 DIMM, running at 1866 | 1 of 4 free | 30.0 / 36.9 GiB | 21.4 GiB |
| 2 | Mac mini 2018, i7-8700B (12 threads) | 2× 16 GB DDR4-2667 SODIMM | full | 21.7 / 28.9 GiB | 17.8 GiB |
| 3 | HP EliteDesk 800 G4 DM, i5-8500T (6 cores) | 2× 16 GB DDR4-2400 SODIMM | full | **27.7 / 28.9 GiB** | 25.5 GiB |
| 4 | Minisforum MS-01, i9-13900H (20 threads) | 2× 16 GB DDR5-5600 SODIMM | full | **27.4 / 28.8 GiB** | 19.0 GiB |
| 5 | Minisforum MS-A2, Ryzen 9 9955HX (32 threads) | 32 GB DDR5-5600 + 32 GB DDR5-4800 SODIMM | full | **51.6 / 58.2 GiB** | 46.3 GiB |
| 6 | Getorli GT103, Ryzen 7 6800H | 32 GB LPDDR5, soldered | — | 23.1 / 25.9 GiB | 10.0 GiB |
| laptop | Dell XPS 13 9350 | 8 GB LPDDR3, soldered | — | 0.7 / 6.4 GiB | 1.0 GiB |
| laptop-2 | Dell Latitude E7250 | 1× 8 GB DDR3L | 1 of 2 free, max 16 GB | 4.7 / 6.4 GiB | 1.5 GiB |
| laptop-6 | Dell Latitude 3190 | 8 GB DDR4, the maximum | — | 2.2 / 5.8 GiB | 3.1 GiB |

The DMI "Maximum Capacity" values are often wrong: the Mac mini reports 32 GB
but Apple supports 64 GB, and the MS-A2 reports 256 GB. Treat the figures
below as targets to confirm, not as guarantees.

### Upgrades, in order

1. **ubuntu-3: 2× 32 GB DDR4-2666 SODIMM → 64 GB.** The most urgent. It is 96%
   reserved, and on 2026-12-24 it ran out of memory, the OOM killer took dbus,
   and it lost its DHCP lease. It is also an etcd member and the Talaria
   Postgres primary. HP's official limit is 32 GB, but these Intel 8th-gen
   chips commonly accept 32 GB sticks. Buy from a seller with easy returns.

   **Bought 2026-12-29 on eBay: Samsung 2× 32 GB DDR4-2666 SODIMM,
   M471A4G43MB1-CTD** (PC4-21300, non-ECC, 1.2 V), $352 after tax, not yet
   shipped. It is the exact kit above. Checked against `dmidecode` on 2026-12-29:
   - Today: 2× 16 GB Samsung M471A2K43CB1-CRC (DDR4-2400) in ChannelA/DIMM3
     and ChannelB/DIMM1, both at 2400 MT/s. The i5-8500T is rated for 2666,
     so the new kit should run at **2666 MT/s**, a small speed gain on top of
     the capacity.
   - DMI says "Maximum Capacity: 32 GB". That is the HP figure this upgrade
     already expects to beat. The BIOS is Q21 02.33.00 (2026-02-03), recent
     enough that no update should be needed first. If the node won't boot or
     shows only 32 GB, try one stick alone, then return the kit.
   - Expected after: allocatable from 28.9 to about 60 GiB, and the 27.7 GiB
     reserved drops from 96% to about 46%.
   - This is the etcd member and Talaria Postgres primary: see "Doing the
     work" for the etcd check and the Talaria write outage.
   - The two 16 GB DDR4-2400 sticks it frees are spares. One goes into base
     (upgrade 5); the other stays on the shelf. laptop-6 is not a home for
     them: its 8 GB reports a blank part number and an 8 GB maximum, which
     looks onboard. Confirm with the case open before ruling it out.
2. **ubuntu-4: 2× 48 GB DDR5-5600 SODIMM → 96 GB** (or 2× 32 GB → 64 GB). It is
   95% reserved, yet its 20 threads average about a third busy. It has the most
   CPU per GiB going unused. 96 GB on the MS-01 comes from owner reports, not
   the spec sheet.
3. **ubuntu-5: a matched 2× 48 GB or 2× 64 GB DDR5-5600 kit → 96 or 128 GB.**
   It is 89% reserved, and the planned GPU VMs
   ([PR #217](https://github.com/zdiemer/selfhosted/pull/217)) will run here. The
   current sticks don't match, so both run at 4800 MT/s. A matched kit fixes
   that too. 128 GB comes from owner reports.

   **Upgrades 2 and 3 together: priced 2027-01-02, on hold.** The owner chose
   to wait rather than buy at these prices. DDR5 costs far more than
   everything else in this plan, and SSD prices began falling in December,
   so DRAM may follow. Re-price before buying. Prices are from undated or late
   2026 listings, not live store pages:

   | Kit (DDR5-5600 SODIMM, new) | Lowest found | Typical |
   |---|---:|---:|
   | 2× 32 GB | ~$1,000 (Silicon Power) | $1,050–1,170 |
   | 2× 48 GB | ~$1,164 (Corsair Vengeance CMSX96GX5M2A5600C48, Best Buy) | $1,700–1,900 (Crucial) |
   | 2× 64 GB | ~$1,590 (Crucial CT2K64G56C46S5, Adorama) | $2,300–3,200 |

   At the low end, 96 GB costs about what 64 GB does, so skip the 2× 32 GB kit.

   **One kit can cover both nodes.** Put the new kit in ubuntu-5 and move
   ubuntu-5's current pair into ubuntu-4. `dmidecode` on 2027-01-02:
   - ubuntu-5: Crucial CT32G56C46S5 (5600, 1R) + CT32G48C40S5 (4800, 2R),
     both configured at 4800.
   - ubuntu-4: 2× Crucial CT16G56C46S5 (5600, 1R), configured at **5200**, the
     i9-13900H's limit. The moved pair would run at 4800 there, about 8% less
     bandwidth. That mainly slows Ollama (pinned to ubuntu-4), whose token rate
     follows memory bandwidth. ubuntu-4's 2× 16 GB become spares to sell.

   | Option | Cost | ubuntu-5 | ubuntu-4 |
   |---|---:|---|---|
   | **A. 2× 48 GB for 5, its old pair to 4** (recommended) | ~$1,164 | 96 GB, ~57% reserved | 64 GB, ~46% reserved |
   | B. 2× 64 GB for 5, its old pair to 4 | ~$1,590 | 128 GB, ~42% | 64 GB |
   | C. 2× 48 GB for each | ~$2,330 | 96 GB | 96 GB |
   | D. 2× 64 GB for 5, 2× 48 GB for 4 | ~$2,750 | 128 GB | 96 GB |

   A relieves both nodes for the least. B is worth the extra ~$430 only if
   the GPU VMs need a lot of memory. Compatibility: 96 GB on the MS-01 is
   well reported (ServeTheHome, owners), and its first boot on new RAM can
   take ~4 minutes of memory training. No MS-A2 owner report for 96 or
   128 GB was found, so buy from a store with easy returns, not a marketplace.
   Do both nodes in one window only if the etcd and `win11` constraints
   under "Doing the work" allow it; otherwise ubuntu-5 first, then ubuntu-4.
4. **ubuntu-1: 2× 16 GB DDR4 DIMM, replacing the 8 GB → 4× 16 = 64 GB.** The
   cheapest upgrade. It is 81% reserved. Today the channels are unbalanced (24
   GB and 16 GB). With 4 cores it can't run many more pods, but memory-heavy
   ones benefit.

   **Bought 2026-12-29: one SK hynix 16 GB DDR4-2133 UDIMM, 2Rx8,
   HMA82GU6MFR8N-TF** (ShopGoodwill #288296640, $44.50 bid, $60 with tax and shipping).
   That is one of the two sticks above. Its 2133 MT/s rating costs nothing on
   this machine: `dmidecode -t 17` on 2026-12-29 showed all three current
   sticks (2667-rated Samsung M378A1K43CB2-CTD and 2× G.Skill F4-2666C19-16GIS)
   already configured at 1866 MT/s. That is the Raven Ridge limit for two
   dual-rank DIMMs on one channel, and it stays 1866 with four sticks.
   - Put it in the empty slot, **P0 CHANNEL B / DIMM 0**: 8 + 16 + 16 + 16 =
     56 GB, with channel A at 24 GB and channel B at 32 GB. Allocatable rises
     from 36.9 to about 52 GiB, and the 30.0 GiB reserved drops from 81% to
     about 58%.
   - Later, one more 16 GB DDR4 UDIMM (any speed of 1866 or above, non-ECC)
     replaces the 8 GB Samsung in channel A / DIMM 0 to reach 64 GB.
   - It is a used, untested thrift-store stick. Run the memtest86+ pass under
     "Doing the work" before uncordoning, and return it if it fails.
5. **base: one spare 16 GB DDR4-2400 SODIMM from ubuntu-3 → 2× 16 = 32 GB.**
   Decided 2026-12-29. Free once upgrade 1 is installed, so do it after that,
   not in the same window: base and ubuntu-3 are both etcd members, and only
   one may be down at a time. Checked with `dmidecode` on 2026-12-29:
   - Today: one 16 GB Micron 8ATF2G64HZ-3G2E2 (single-rank) in ChannelA/DIMM3,
     at 2133 MT/s. **ChannelB/DIMM1 is empty**; the spare goes there.
   - The i3-6100T tops out at 2133, so the 2400-rated spare runs at 2133 too.
     Mixing a single-rank and a dual-rank stick across channels is fine.
   - DMI "Maximum Capacity: 32 GB" matches what this reaches, so no limit is
     being pushed. BIOS N23 02.58 (2022-07).
   - Gain: allocatable from 14.8 to about 30 GiB, and dual-channel memory.
     Base isn't short of memory (5.0 GiB reserved), so this is headroom and
     bandwidth, not relief. It costs nothing because the stick is already
     owned.
   - Memtest it in base before uncordoning, like any new stick. It ran
     cleanly in ubuntu-3, but it is being moved and reseated.

Not worth buying:

- **base**: not short of memory, so not worth buying for. It gets a free
  spare from ubuntu-3 instead (upgrade 5).
- **ubuntu-2**: 64 GB works, but it means removing the logic board from the
  node prone to silent lockups.
- **laptop-2**: an 8 GB DDR3L stick is about $10, but the node barely uses what
  it has.
- **ubuntu-6 and laptop**: soldered.
- **laptop-6**: already at its 8 GB maximum. Its open item is replacing the bad
  stick, tracked separately (issue #169).

## Storage

### Measured

| Node | Disks | Root filesystem | Free bays or slots | Pressure |
|---|---|---|---|---|
| base | Micron 1100 256 GB SATA | 38% used, 139 GB free | firmware lists an x4 slot (`Slot2 / X4PCIEXP`) as available, probably the M.2. Check | low |
| 1 | WD Green 120 GB SATA (root) + PNY CS900 250 GB SATA (local-path, 17% used) | **83% used, 19 GB free** | M.2 slot `U3700` available. Firmware calls it x1; confirm the real link width | **high** |
| 2 | Apple 128 GB NVMe, soldered | 76% used, 26 GB free | none. Thunderbolt 3 external only | medium |
| 3 | KIOXIA 512 GB NVMe (root) + GVY 1 TB NVMe (Talaria Postgres, 42% used) | 38% used | both M.2 slots in use | low |
| 4 | Crucial 1 TB NVMe | 44% used, 493 GB free | the MS-01 has three M.2 slots; one is used | low |
| 5 | Kingston 1 TB NVMe | 58% used, 374 GB free | the MS-A2 has three M.2 slots; one is used | medium. VM, vmlab and GPU-VM work lands here |
| 6 | GVY 1 TB NVMe | 46% used | unknown. Check when the case is open | low |
| laptop | Samsung 128 GB M.2 SATA | 32% used | the drive is replaceable | low |
| laptop-2 | Samsung 256 GB mSATA | 76% used, 56 GB free | — | low (lightly scheduled) |
| laptop-6 | KIOXIA 128 GB NVMe | 42% used | — | low |

The MS-01 and MS-A2 slot counts come from their published specs. The other
free-slot claims come from DMI slot tables, which may be wrong. Confirm them
when each case is open.

**NAS (`vault` pool on TrueNAS, 192.168.4.36).** `df` through the SMB share
reports about 138 TiB, with 87 TiB used and 51 TiB free (63%). The media dataset
is 4.9 TiB. Kubernetes holds 12.6 TiB of static claims on it, including 17
restic repositories at a nominal 500 GiB each, plus democratic-csi volumes
(1.5 TiB iSCSI, 0.4 TiB NFS). Claim sizes are not quotas.

**Layout (from the owner, 2026-12-26): one vdev of 8× 28 TB drives in RAIDZ2.**
That is 224 TB raw. Six data disks give about 153 TiB before ZFS overhead, which
fits the ~138 TiB the share reports. Any two drives can fail without data loss.
A 28 TB resilver takes days, and a third failure during one would lose the pool.

**Confirmed from the TrueNAS API, 2026-12-30.** TrueNAS SCALE 25.10.3.1
(Community Edition) on a UGREEN DXP8800 Plus. The pool is 8× Seagate
ST28000NM000C in one RAIDZ2 vdev, which fills **all 8 bays**. The OS boots from
a separate 128 GB NVMe. There are no log, cache, special or spare vdevs, and no
periodic snapshot tasks. ZFS reports 94.0 TiB used and 50.7 TiB available, so
65% of 144.7 TiB. That is higher than the `df` figure above, which sees only the
share's dataset. Drive ages are still unrecorded: 25.10 dropped the SMART API.

At 94 TiB used, the pool reaches 75% at about 108.5 TiB (14.5 TiB from now) and
80% at about 116 TiB (22 TiB from now). No growth rate is recorded yet, and
TrueNAS has no history to read one from: its reporting graphs cover CPU, disks
and ARC but not pool usage, and there are no periodic snapshots. Since
2027-01-01 health-exporter records pool allocation every five minutes (#479),
on the "NAS pool allocated" panel in Cluster Health. Read the rate off that
after a few weeks, then set the date. `sh-nas-pool-filling` fires at 75%
without paging. Losing a disk pages (`sh-nas-pool-degraded`).

### Upgrades, in order

1. **ubuntu-1 root disk.** Cheapest and most urgent. A 120 GB root disk at 83%
   is a few image pulls from the kubelet's disk-pressure eviction. Either
   clone the root onto a 500 GB–1 TB SSD, or put an NVMe in the free M.2 slot
   and move `/var/lib/rancher` (container images, local-path) there. The second
   option leaves the OS untouched.

   **Bought 2026-12-29: Patriot P300 1 TB NVMe** (M.2 2280, PCIe 3.0 x4,
   no DRAM cache), $147 after tax. Going with the second option: the NVMe
   holds `/var/lib/rancher`, and the WD Green stays the OS disk.
   - Lenovo's M725 SFF spec lists the SSD slot as 2280 NVMe, PCIe 3.0 x4, so
     a Gen3 drive loses nothing. The M725s firmware calls slot `U3700` x1.
     After install, check `lspci -vv` (LnkSta) for the real width.
   - No DRAM cache means slower long sustained writes. Fine for images and
     the light Elasticsearch and Traefik local-path volumes here.
   - Install it in the same visit as the RAM (RAM upgrade 4), so ubuntu-1 is
     drained and powered off once. Run the SMART check under "Doing the
     work" before moving data onto it.
2. **ubuntu-5: a second NVMe, about 2 TB, in a free M.2 slot.** For VM and
   scratch disks that don't belong on the NAS, and to keep the root disk out of
   the way of guest writes.

   **Bought 2027-01-02 on Mercari: SanDisk Optimus GX 7100 2 TB** (M.2 2280,
   PCIe 4.0 x4, TLC, no DRAM cache; the SanDisk-branded WD_BLACK SN7100),
   $331.71, listed as new. Retail was about $370 at the time.
   - Chosen over the cheapest 2 TB drives (Kingston NV3, about $280) for better
     sustained writes and endurance, since guest disks write for long
     stretches.
   - Mercari's window to report a problem is a few days after delivery. On
     arrival, connect it right away and check `smartctl -a`: power-on hours and
     data units written should be near zero. Check the serial on SanDisk's
     warranty page. A used drive sold as new goes back.
   - Install it in the same visit as any ubuntu-5 RAM work (RAM upgrade 3) or
     the GPU ([PR #217](https://github.com/zdiemer/selfhosted/pull/217)) if
     those are close, so the node and `win11` go down once.
3. **ubuntu-4 (and ubuntu-5, if the pilot goes ahead): an empty NVMe as a raw
   device for the distributed storage pilot.** That plan found that Rook/Ceph
   needs raw devices, and that getting them from existing ext4 means
   repartitioning root disks. A dedicated drive in an empty slot avoids that.
   It changes that plan's "no new hardware" premise, so it is the owner's
   decision. Nodes 4–6 already hold most of the free space. Base, 1 and 6 also
   seem to have room for one more drive, which would even out a parity layout.
4. **NAS: buy one 28 TB drive now as a cold spare. Expand at 75%.** With 28 TB
   drives and no spare, a failure means days of shipping plus days of resilver,
   all with only one drive's worth of redundancy left. A spare on the shelf
   removes the shipping wait. Plan the expansion at 75% and finish it before
   80%, where ZFS allocation starts to slow down. With every bay full, there
   are two routes:

   | Route | Gain | Needs | Catch |
   |---|---|---|---|
   | **Replace all 8 drives with larger ones** | the size difference × 6 | no bays | Eight resilvers of days each, and no gain until the last one finishes |
   | **Second 8-disk RAIDZ2 vdev** | about +138 TiB | 8 free bays or a disk shelf | The cost of 8 drives. The pool can then never drop the second vdev |

   RAIDZ expansion (adding a 9th disk to the vdev) is **not available**: the
   software supports it, but there is no bay to put the disk in. Replacing
   the drives with larger ones is the only route that needs no new hardware.
   Do it one drive at a time, with the cold spare covering any failure during
   the swap. Offsite backup was declined
   on cost grounds. This plan does not reopen that.
5. **Pi wake relay: drives for its empty 3-bay DAS, as an on-site cold copy of
   the backups.** Today every restic backup lives on the NAS, in the same pool
   as the volumes it protects (`infra/k8up` "What protects what"). Losing the
   pool loses both. A copy on the Pi (`raspberrypi`, `infra/wake-relay`)
   survives that. It is still the same house, so fire or theft is still the
   accepted risk above. This adds no recurring cost.
   - **Size.** The shared repository `vault/k8s/restic` held **1.1 TB** on
     2026-12-30, measured read-only with `du` on `k8up/k8up-restic-repo`.
     The etcd snapshots for #356 add about 0.5 GB per snapshot.
   - **Buy.** 2× 8 TB SATA drives, mirrored, is enough: years of headroom at
     1.1 TB. A third drive (3× 8 TB, single parity, about 16 TB usable) is
     worth it only if more than cluster backups will go there. Prices from
     December 2026 trackers, not live store pages:

     | Drive | Each | ×2 | ×3 |
     |---|---:|---:|---:|
     | Seagate Exos 7E8 8 TB, refurbished | $220–280 | $440–560 | $660–840 |
     | Seagate IronWolf 8 TB, new (Newegg direct) | ~$330 | ~$660 | ~$990 |
     | WD Red Plus 8 TB, new (quieter, 5640 rpm) | ~$375 | ~$750 | ~$1,125 |

     Refurbished Exos is a fair choice for a second copy, with a warranty.
     **SATA models only** (ST8000NM0045, ST8000NM0055). The cheapest
     refurbished listings are often the SAS ST8000NM0095, which will not work
     in a USB DAS.
   - **Before buying, check:** the DAS model presents disks individually, not
     only through a hardware RAID switch, and it powers itself back on after
     AC loss. If it doesn't, the copy pauses until someone presses its button.
   - **Design.** A weekly Pi timer pulls the repository from TrueNAS over a
     read-only NFS mount after the Sunday 06:00 UTC prune. The Pi never writes
     to the NAS. It also pulls the newest etcd snapshots (#356); the token and
     encryption config go to 1Password, not the DAS. The DAS mount is `nofail`,
     and the wake relay must not depend on it: a dead or slow disk must never
     delay a cold start. Copy freshness gets its own check on the status page,
     the way `wake-relay-health` does.

Not worth buying:

- **ubuntu-2**: soldered storage. Keep it lightly loaded and let image garbage
  collection do its job, rather than hanging an external drive off it.
- **Laptops**: low pressure. laptop-2 can be revisited if it gets heavier work.

## Doing the work

Do RAM and disk for a node in **one visit**: one drain, one power-off.

- **One node at a time.** Base, 3 and 5 are the three etcd members. Before
  each one, check that the other two are healthy.
- **ubuntu-3 and ubuntu-5 hold the Talaria Postgres primary and standby** on
  local disks. Coordinate with [the failover plan](talaria-postgres-failover.md).
  Until automatic failover exists, taking ubuntu-3 down stops Talaria writes.
- **ubuntu-5 hosts `win11`.** It can live-migrate only to another AMD node
  (1 or 6), or not at all once the GPU is attached. Stop it first if needed.
- **Drain with `scripts/k3s`.** Local-path pods will not move. List them first:
  BuildKit cache on 4, Steam on 6, vmlab on 5, Authelia on 2, Traefik and
  Elasticsearch on 1.
- **Test new RAM before uncordoning.** Run memtest86+ for at least one full
  pass. laptop-6's bad DRAM went unnoticed for weeks and was only caught by its
  symptoms.
- **Verify after boot:**
  - `dmidecode -t 17` shows the new sizes and the expected speed. ubuntu-5
    should report 5600 MT/s.
  - The node's allocatable memory has risen.
  - New disks show up in `lsblk` with SMART data available.
- Record the new layout in the node's README section under `scripts/k3s/`,
  and update the inventory in the distributed storage plan.

## Open questions for the owner

- NAS drive ages. The growth rate is being recorded since 2027-01-01 (#479).
- Whether new drives may feed the distributed storage pilot (upgrade 3 above).
- Pi DAS (storage upgrade 5): two drives or three, refurbished or new, and
  the DAS model.
- Budget. RAM prices rose sharply in 2026, so check current prices before
  choosing between 48 GB and 64 GB sticks.

Done when the upgraded nodes report their new capacity, pass memtest and
storage checks, and the inventories here and in the distributed storage plan
match the hardware. Then move the per-node facts into `scripts/k3s/README.md`
and delete this file.
