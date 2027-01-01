# win11 — a Windows desktop as a Kubernetes object

A general-purpose Windows 11 VM: UEFI + SecureBoot + a persistent vTPM, root
disk as a raw zvol on the NAS, RDP exposed as a Service. Nothing in the chart
is tied to a particular use — `dev/guacamole` puts it in a browser, or point a
native RDP client at it.

Requires `dev/kubevirt`.

## The one part that isn't declarative

Microsoft publishes no stable, unauthenticated Windows 11 ISO URL, so the
installer image is **uploaded once by hand**. Everything after that — the disk,
the firmware, the TPM, the VM — is declared in this chart.

Because of that the VM ships **stopped** (`runStrategy: Halted`). A fresh VM
with a blank disk and no ISO boots to a UEFI shell and sits there.

## Install

```bash
./upgrade.sh                                    # creates the VM (stopped) + DataVolumes
```

The `virtio` DataVolume imports itself from upstream. The `installer` one is
created empty in CDI's `upload` state and waits — `upgrade.sh` says so if it is
still waiting.

**1. Push the ISO** (needs `virtctl`, and the cluster reachable):

`cdi-uploadproxy` is a ClusterIP with no Ingress, and CDI does not publish an
external address for it — `kubectl get cdi cdi -o jsonpath='{.status.uploadProxyURL}'`
is empty. So virtctl has nothing to discover and the proxy URL has to be given
explicitly, over a port-forward:

```bash
kubectl port-forward -n cdi svc/cdi-uploadproxy 18443:443 &

virtctl image-upload dv win11-installer \
  --namespace dev \
  --no-create \
  --uploadproxy-url=https://127.0.0.1:18443 \
  --insecure \
  --image-path ~/Downloads/Win11_25H2_English_x64_v2.iso
```

`--no-create` because the DataVolume already exists — `upgrade.sh` made it, and
it is sitting in `UploadReady` waiting. `--size` belongs to the create path and
is not needed here.

Any Windows 11 x64 ISO works. Check which editions yours carries and make
`unattend.imageName` match one exactly, or Setup stops with "no images are
available":

```bash
7z l Win11.iso sources/install.wim     # or: wiminfo sources/install.wim
```

**2. Start it — and press a key in the first ~30 seconds.**

```bash
virtctl start win11 -n dev
virtctl vnc   win11 -n dev             # to press the key, then to watch
```

The one keystroke this chart cannot declare away. Microsoft's ISO boots through
a UEFI loader that prints **"Press any key to boot from CD or DVD"** and waits
about five seconds. The root disk is blank on a first install, so when that
prompt times out UEFI finds nothing bootable, prints `BdsDxe: No bootable
option or device was found`, and parks at the firmware menu — where it will sit
forever, looking like a hung VM rather than one waiting on a keypress.

Headless, `virtctl vnc --proxy-only --port 15900` exposes RFB on localhost and
any VNC client can send the key. Do not try to *time* the keypress off the
`vnc/screenshot` subresource — it lags the live framebuffer badly (observed
reporting 1280x800 while the RFB socket reported 640x480), so it will tell you
the prompt is up only after the window has closed. Send Enter every ~150ms from
the moment the VM starts instead; keystrokes before the loader are harmless.

Once Windows is on the disk this stops mattering: the disk boots first, and
with the installer detached (step 3) there is no CD to prompt from at all.

`unattend.enabled` (on by default) hands Setup an `autounattend.xml` on a CD
that KubeVirt builds from a Secret. It partitions the disk, loads the virtio
storage driver, installs the edition named above, creates the local account,
skips OOBE, switches Remote Desktop on, and installs the virtio guest tools at
first logon. Nobody has to be watching.

Turn `unattend.enabled` off to install by hand instead — in which case Setup's
disk picker will be **empty** (no virtio driver), and you click *Load driver*
and point it at `viostor\w11\amd64` on the virtio CD.

**3. Detach the installer** so every boot stops offering the DVD:

```yaml
# values.local.yaml
disks:
  installer:
    attached: false
vm:
  runStrategy: Always
```

```bash
./upgrade.sh && virtctl restart win11 -n dev
```

## Turn on RDP in the guest

The unattended install already does this (`unattend.enableRdp`, on by default),
so this section is only for a hand-built guest — or to check the setting.
Nothing can RDP in until Windows allows it: the Service will have endpoints and
the connection will still be refused. In an elevated PowerShell:

```powershell
Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0
Enable-NetFirewallRule -DisplayGroup 'Remote Desktop'
```

## The answer file

`templates/sysprep.yaml` renders `autounattend.xml` into a Secret, which
KubeVirt turns into a CD-ROM (`sysprep` volume source). Windows Setup finds it
by scanning removable media. A Secret rather than a ConfigMap because the local
account password is in it, and Windows Setup only accepts that as plaintext.

Three passes do three jobs:

| pass | what it fixes |
|---|---|
| `windowsPE` | loads the virtio storage driver — **without this Setup's disk list is empty** — then wipes and GPT-partitions the disk and picks the edition |
| `specialize` | names the machine, enables Remote Desktop, opens the firewall group |
| `oobeSystem` | skips the out-of-box screens, creates the local account, installs the virtio guest tools (the NIC) |

Every value interpolated into that XML goes through a `win11.xml` escaping
helper. That is not cosmetic: a password containing `&` or `<` produces a
malformed answer file, and Setup does not report that as an error — it ignores
the file and silently drops to the interactive installer, so an unattended
build becomes a machine waiting for a human.

The virtio CD's drive letter is not knowable in WinPE, so the driver path lists
`D:` through `G:` and the guest-tools command loops the same letters.

## Why the settings are what they are

**Windows 11 hard requirements.** The installer refuses with a bare "This PC
can't run Windows 11" unless it gets all three: UEFI (`bootloader.efi`),
SecureBoot (`efi.secureBoot` **plus** `features.smm` — SMM is what makes
SecureBoot legal), and a TPM 2.0 (`devices.tpm`). The vTPM is `persistent: true`
so Windows keeps its keys instead of re-provisioning them every boot; that needs
`vmStateStorageClass` set in `dev/kubevirt`, and `upgrade.sh` refuses to run if
it isn't.

**`machine: q35`.** The default i440fx has no PCIe and no SMM, so SecureBoot
cannot work on it.

**Boot order: disk first, CD second.** UEFI tries the empty disk, finds no
bootloader and falls through to the ISO — so the install boots from CD, and
every boot after Windows is written goes straight to disk with no "press any
key" prompt.

**`volumeMode: Block` + `ReadWriteMany`.** Block hands the zvol straight to
QEMU instead of putting a disk file on a filesystem. RWX is what makes live
migration possible — verified on this cluster: democratic-csi binds an
RWX+Block claim on `truenas-iscsi`. Drop to RWO and the VM still runs fine, it
just stops instead of moving when a node is drained.

**The root disk is a plain PVC, not a DataVolume.** The obvious shape — a
`dataVolumeTemplate` with a `blank` source — fails on this cluster: CDI's
importer runs unprivileged and cannot open a raw block device from
democratic-csi's iSCSI driver (`blockdev: cannot open /dev/cdi-block-volume:
Permission denied`). Filesystem-mode imports are unaffected, which is why only
this one broke. The import was pointless anyway — a `blank` source spends a pass
zeroing 128Gi that a fresh sparse zvol already reads as zeros, and Windows Setup
formats it regardless. The side effect is that **deleting the VM no longer
deletes its disk**, which for a pet VM is the safer default;
`helm.sh/resource-policy: keep` makes it explicit.

**`cpu.model: host-model`, not `host-passthrough`.** Passthrough is faster and
is the only way to expose nested virtualization, but it pins the guest to one
CPU. This cluster is mixed Intel *and* AMD, and no setting migrates a guest
across that boundary — `host-model` at least keeps migration working within a
vendor. To run Hyper-V or WSL2 *inside* the guest, add the `vmx`/`svm` feature
(see `values.yaml`), accepting that it confines the VM to that vendor's nodes.

**A USB tablet.** Absolute pointer positioning. Without it the browser console
uses a relative mouse and the guest pointer drifts away from yours — the most
common "the web console is unusable" complaint.

**Hyper-V enlightenments.** Windows detects it is a guest and stops doing the
things that are expensive under virtualization. Several percent of a core on an
idle desktop.

**`terminationGracePeriodSeconds: 300`.** The pod default of 30s is far too
short; Windows would still be shutting down when the kubelet SIGKILLs it, and
the next boot runs a repair.

## Provisioning the guest

`provision` is the chart's escape hatch for "and then run this once inside
Windows" — the things the answer file has no element for.

The delivery path is the interesting part, because it needs nothing new.
KubeVirt builds the sysprep CD out of **every key** in the Secret
`templates/sysprep.yaml` renders, not just `autounattend.xml`: it validates
that one of `autounattend.xml`/`unattend.xml` is present and then hands the
whole mounted directory to the ISO builder (`getFilesLayout` in
`kubevirt/pkg/config`). So a second key becomes a second file on the CD Windows
already has — no extra volume, no web server, nothing to fetch.

```yaml
provision:
  enabled: true
  scriptFile: provision/actions-runner.ps1   # a real .ps1 in this chart
  env:
    SOME_SETTING: value                      # -> $Env:SOME_SETTING at the top
```

`script:` takes an inline string instead, and wins if both are set. Values in
`env` are rendered as PowerShell string literals through the `win11.ps1`
helper, for the same reason `win11.xml` exists: an unescaped apostrophe in a
password ends the literal and the rest of the value runs as code.

**The script must be pure ASCII, and the chart enforces it.** A Windows 11
guest has Windows PowerShell 5.1 and no `pwsh`, and 5.1 decodes a `.ps1` with
no BOM using the ANSI codepage rather than UTF-8. One em dash inside a string
literal arrives as three mojibake bytes ending in `"`, which closes the literal
early; the parse then collapses several lines later with `Unexpected token`,
pointing nowhere near the actual character. `helm template` fails on any
non-ASCII byte in the assembled file -- header, `env` values and script body
alike -- because the alternative is discovering it in a guest at first boot.

**Ordering is load-bearing.** The script runs as `FirstLogonCommands` *Order 2*,
after the virtio guest tools. Those tools install the NIC, so anything that
touches the network can only work second. The script's own first step should
still wait for DHCP — `actions-runner.ps1` does.

**Nothing is secret from the guest.** `provision.env` lands in the sysprep
Secret and from there on a CD that any session on this VM can read, exactly
like `unattend.password`. That is fine for a scoped PAT on a VM you control.

### It does not re-run on `helm upgrade`

`FirstLogonCommands` fire once, on a guest that has just been installed.
Changing the script and upgrading updates the Secret, but the CD image is only
rebuilt when the VMI starts and nothing re-invokes it. For a guest that already
exists — including the one running right now:

```bash
./upgrade.sh
virtctl restart win11 -n dev          # rebuilds the CD from the new Secret
```

then in an elevated PowerShell in the guest:

```powershell
# the CD's letter is not fixed, so find it the way the answer file does
$s = 68..90 | ForEach-Object { [char]$_ + ':\provision.ps1' } |
     Where-Object { Test-Path $_ } | Select-Object -First 1
powershell -NoProfile -ExecutionPolicy Bypass -File $s
```

**Not `& $s`.** A client Windows 11 defaults to an execution policy of
`Restricted`, which refuses every script — `& $s` fails with
`PSSecurityException / UnauthorizedAccess` and reads like a permissions problem
with the CD rather than a policy one. The first-logon path never hits this
because it passes `-ExecutionPolicy Bypass` itself; a hand-run has to say so
too. Same reason the child process is spawned rather than dot-sourcing: it
inherits the elevation of the prompt you started from, and `config.cmd
--runasservice` needs it.

A first-logon run leaves its transcript at `C:\Windows\Temp\provision.log`.
Check it there when a guest comes up looking healthy and did not do the thing —
an unattended failure is otherwise completely silent.

## A Windows Actions runner

`provision/actions-runner.ps1` ships with the chart and registers this VM as a
self-hosted GitHub Actions runner. Turn it on with the `provision` block in
`values.local.yaml` (`values.local.yaml.example` has the whole thing), then
`runs-on: win11` in the workflow.

**One agent per repo.** A runner registers against exactly one scope, and a
personal account has no org scope, so there is no way to make a single agent
serve several repos. `GITHUB_REPO` therefore takes a list
(`"romnas,zodemu"`) and the script installs one agent per entry — its own
directory under `C:\actions-runner\<repo>` and its own service, since
`config.cmd` names the service `actions.runner.<owner>-<repo>.<name>`. They
share the machine and every toolchain on it, and all of them answer to
`runs-on: win11`.

**Why this is a VM and not a pod.** `infra/actions-runner` runs GitHub's Linux
runner as pods — ephemeral, scale-to-zero, no state between jobs — and that is
strictly the better model. It cannot do Windows. A Windows runner pod needs a
Windows node and all ten nodes here are Linux, and a KubeVirt VM is not
something a runner scale set can schedule. So the Windows runner is the
ordinary agent installed in the guest, registered as a service.

**What that costs, and the rule it implies.** This runner is *not* ephemeral.
The work directory, the environment, and whatever a job leaves behind all
persist into the next job. That is tolerable for a private repo running its own
code. **Never point a public repo at it** — a pull request from a fork is
untrusted code, and here it would run on a persistent box inside the cluster.
Same rule `infra/actions-runner`'s `values.yaml` argues at length, with less
margin for error because nothing gets torn down afterwards. A repo's visibility can
change after it is listed (vxp went public), so `actions-runner.ps1` checks each
repo anonymously and skips any that answers as public.

What the script does, and why each part is there:

| step | why |
|---|---|
| wait for `api.github.com` | it runs seconds after the NIC appeared; DHCP has usually not finished, and every step after this is a web request |
| install Git for Windows | **not optional** — `actions/checkout` silently falls back to a REST tarball without git, losing history, tags and submodules. `windows-latest` preinstalls it and workflows assume it |
| download the runner | version resolved at run time, not pinned: GitHub refuses a runner more than a few releases behind at registration |
| mint a registration token | `config.cmd` wants a registration token, not a PAT, and it expires in an hour — which is why the PAT has to be readable from inside the guest at all. Minted per repo |
| `config.cmd --runasservice` | headless, survives reboot. `--replace` so a rebuilt guest reclaims its name instead of piling up offline runners |
| Defender exclusion on `_work` | real-time scanning of a build tree is the largest single tax on Windows CI |
| install the toolchains | `PROVISION_TOOLCHAINS`, below — a persistent box should own its compilers rather than download them per job |

Re-running it is safe: a configured runner (`C:\actions-runner\<repo>\.runner`
exists, and the repo still knows about it) is left alone and only the service
state is reconciled. `RUNNER_RECONFIGURE=1` forces re-registration.

For an explicitly configured local service account, provisioning disables
password expiry on that account. Its saved Windows service credential otherwise
stops working when the password ages out (Service Control Manager event 7038),
leaving jobs queued while the VM itself remains healthy. This applies to the
actual service account on existing installs too; domain and built-in service
accounts are excluded. The password itself and machine-wide policy are unchanged.

### Toolchains

`windows-latest` ships with a compiler for everything; this guest ships with
nothing. Installing one inside a job would mean paying a multi-GB download on
every run — and for VS Build Tools, more time than a job should take — so the
toolchains belong to the machine. `PROVISION_TOOLCHAINS` is a comma-separated
opt-in:

| value | what it installs | who needs it |
|---|---|---|
| `msvc` | VS Build Tools, C++ workload: `link.exe` and the Windows SDK | anything native; `rustc` finds it by itself through `vswhere`, so no step has to source vcvars |
| `rust` | `rustup` + stable-msvc, with `CARGO_HOME`/`RUSTUP_HOME` under `C:\rust` (machine-wide, because the service account is not the account that installed it) | zodemu's release build |
| `dotnet` | the .NET 8 SDK in `C:\Program Files\dotnet` | nothing now (was vxp's CI; vxp is public, so it is off the runner list) |

### Two things to set before it will work

- The fine-grained PAT needs **every repo in `GITHUB_REPO`** in its "Only select
  repositories" list, with Administration: Read and write. A PAT that cannot see
  a repo fails at the registration-token call, which reads like a bad token.
- `vm.runStrategy: Always`, so a CI host comes back after a node failure
  instead of staying down. The chart ships `Halted` for the install.

Registration failures land in the transcript at `C:\Windows\Temp\provision.log`.
Once it is up, the runner appears under the repo's Settings → Actions →
Runners, and `Get-Service actions.runner.*` in the guest is the local check.

### Changing it on a guest that already exists

The script runs automatically only at first logon, and the sysprep CD is rebuilt
from the Secret when the VM *starts*. So a change to the script or to
`provision.env` reaches a running guest in three steps:

```bash
./upgrade.sh                          # new Secret
virtctl restart win11 -n dev          # rebuilds the CD from it
```

then, in the guest (RDP, or `virtctl vnc win11 -n dev`), run the copy on the CD —
it carries the interpolated `provision.env`, including the PAT, so nothing has to
be retyped:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\provision.ps1
```

(`D:` is usually the sysprep CD; `Get-Volume | ? DriveType -eq CD-ROM` if not.)
Everything already in place is skipped, so the cost of a re-run is the parts that
changed.

**Adding one repo needs no restart.** The CD's script starts with the
`$Env:…` lines from `provision.env`, so a copy with only `GITHUB_REPO`
rewritten registers just the new agent and leaves the others alone. The PAT
never leaves the guest, because the copy is made inside it. Add the repo to
`GITHUB_REPO` in the vault and to the PAT first, then `./upgrade.sh`, so a
rebuilt guest gets it too. Then:

```powershell
# win ps --detach -f this.ps1 ; win wait <pid>     (runs as SYSTEM)
$src = 68..90 | % { [char]$_ + ':\provision.ps1' } | ? { Test-Path $_ } | Select -First 1
$tmp = 'C:\Windows\Temp\provision-one.ps1'
try {
  (Get-Content $src) | % { if ($_ -like '$Env:GITHUB_REPO = *') { "`$Env:GITHUB_REPO = 'NewRepo'" } else { $_ } } |
    Set-Content $tmp -Encoding UTF8
  & $tmp
} finally { Remove-Item $tmp -Force -ErrorAction SilentlyContinue }   # it holds the PAT
```

HolyG was added this way on 2026-12-30.

### The guest is not `windows-latest`

Differences that have already cost debugging time, beyond the toolchains
above:

- **No `pwsh`.** Windows 11 ships Windows PowerShell 5.1 only, so a step with
  `shell: pwsh` is a hard failure, and an action that unpacks through
  `@actions/tool-cache` can fail on 5.1's `Expand-Archive` (romnas hit this with
  `setup-just`). Use `shell: powershell` and keep the script 5.1-compatible.
- **Non-ASCII in a step script arrives as mojibake.** The runner writes each
  `run:` block to a `.ps1` without a BOM, and 5.1 reads that in the ANSI code
  page, so a UTF-8 literal such as `"café 日本語"` reaches the program as
  `"cafÃ© æ—¥æœ¬èªž"` (the guest's ANSI code page is Windows-1252). Hosted `pwsh`
  defaults to UTF-8, so a workflow moved off `windows-latest` gets wrong data
  rather than an error, and only a test that checks the text will notice.
  HolyG's Unicode argv test did. Keep step scripts ASCII and build the string from
  code points, `"caf$([char]0xE9) $([char]0x65E5)$([char]0x672C)$([char]0x8A9E)"`,
  or put the text in a checked-in file the program reads.
- **No Python.** The hosted image has one on `PATH`; this guest does not.
  `astral-sh/setup-uv` works under 5.1, so use
  `uv run --no-project --python 3.12 --with <pkg> python script.py` for a
  one-off script (HolyG) or `uv run` in a uv project (romnas).
- **No `gh`.** The hosted image preinstalls the GitHub CLI; this guest does not.
  A JS action (`softprops/action-gh-release`) needs only the node the runner
  brings with it, which is how zodemu publishes its release.

## GPU passthrough

`gpu.enabled: true` hands node5's RTX 3050 6 GB to the guest over VFIO. Do the
host side first ([scripts/k3s/README.md](../../scripts/k3s/README.md#node5-gpu-passthrough)).
Until node5 advertises `nvidia.com/GA107_GEFORCE_RTX_3050_6GB`, the VM stays
Pending.

What it costs:

- **Pinned to node5.** It no longer live-migrates. The eviction strategy flips
  to `LiveMigrateIfPossible`, so a node5 drain shuts Windows down cleanly
  instead of hanging. This VM is also the `win11` Actions runner, and those
  jobs now wait whenever node5 is down.
- **One VM at a time.** Any other VM, Windows or Linux, can only have the card
  while this one is stopped.

Inside the guest, once it boots with the card:

1. Install the GeForce driver. Device Manager shows the card as a second display
   adapter, next to the emulated one the VNC console uses.
2. A dummy HDMI or DP plug on the card gives Windows a monitor to render to.
   Without one, D3D12 swapchains have no output to present to.
3. For a real desktop on the GPU, install Sunshine in the guest and connect with
   Moonlight. RDP works too, but it only uses the GPU if this policy is set:
   *Computer Configuration → Administrative Templates → Windows Components →
   Remote Desktop Services → Remote Desktop Session Host → Remote Session
   Environment → Use hardware graphics adapters for all Remote Desktop Services
   sessions*.

None of this is in `provision.ps1` yet. It needs the card in hand to test.

## Backups

VM disks are excluded from k8up (`k8up.io/backup: "false"` on every PVC this
chart creates) — restic cannot walk a raw block device. Use
`VirtualMachineSnapshot` instead; see `dev/kubevirt/README.md` §Backups.

## Day-to-day

From an agent, use `win` instead (below). From a laptop with virtctl:

```bash
virtctl start|stop|restart win11 -n dev
virtctl vnc win11 -n dev            # QEMU console — works pre-boot, and during install
virtctl console win11 -n dev        # serial
kubectl get vmi -n dev              # which node is it on
kubectl -n dev get vm win11 -o jsonpath='{.status.restartRequired}'
```

`helm upgrade` never restarts a running guest — KubeVirt applies spec changes on
the *next* boot. `upgrade.sh` tells you when the running VM has drifted from the
declared one.

## Driving it from an agent: `win`

The workspace has no `virtctl` and no network path to RDP, SSH or WinRM. It
doesn't need one. [`win`](win) (on `$PATH` in the workspace since v53) talks to
the VM through its virt-launcher pod with `kubectl exec` only:

```bash
win info                                   # state, node, logged-in users, screen size, who holds input
win ps 'Get-Service sshd; $PSVersionTable.PSVersion'      # PowerShell as SYSTEM
win ps -f setup.ps1                         # a script file (or `win ps -` for stdin)
win ps --user 'Get-Clipboard'               # as the logged-in user, inside their desktop session
win exec cmd.exe /c ver                     # any program, no PowerShell
win ps --detach 'long-job.ps1' ; win wait <pid>
win push ./dist dist ; win pull C:\agent\out.log .      # files or whole directories
win open notepad.exe C:\agent\notes.txt     # start a GUI program on the desktop

win screenshot                               # PNG path on stdout: open it to look
win click 640 400 [--right|--double] ; win scroll 3 --at 640 400 ; win drag 10 10 200 200
win type 'Get-ChildItem $env:TEMP | Select-Object -First 3' --enter
win type --paste 'any text, unicode included'
win key win+r ; win key ctrl+shift+esc ; win key alt+f4
win start | stop | restart
```

Prefer `win ps` to typing into a console. It returns stdout, stderr and the
exit code, and it never touches the screen someone else may be looking at.

### How each part works

| | mechanism |
|---|---|
| `ps`, `exec` | QEMU guest agent `guest-exec`, which runs as **SYSTEM** in session 0, invisible. The script is wrapped so output is UTF-8, progress noise is off, the working directory is `C:\agent`, errors read `win : message`, and the exit code is real. Polling happens inside the launcher pod, because each `kubectl exec` costs 1–2 s. |
| `ps --user`, `open`, `type --paste` | a one-off scheduled task for the console user (`-LogonType Interactive`), so the program runs on their desktop with their profile and clipboard. Finished `win-cli-*` tasks are cleaned up on the next call. |
| `push`, `pull` | `guest-file-open/write/read`, in 64 KB chunks, plus `tar.exe` in the guest for directories. Relative guest paths land under `C:\agent`. |
| `screenshot` | `virsh screenshot` streamed to stdout: the live framebuffer. The KubeVirt `vnc/screenshot` subresource lags (see Install, step 2). |
| `click`, `type`, `key` | QMP `input-send-event` on the USB tablet (absolute coordinates) and the PS/2 keyboard. Coordinates are screen pixels as in the screenshot. `type` holds Shift for shifted characters on a US layout. `virsh send-key` without Shift is what once typed `$` as `4` and `(` as `9`. |
| `start`, `stop`, `restart` | the KubeVirt subresource API, so no `virtctl`. |

### Sharing the VM

There is one VM and one desktop, and several sessions may want it.

- **Keyboard and mouse take a lease.** Each input command takes the
  `dev/win11-input` Lease for 10 minutes, renewed with every input, and refuses
  while another session holds it. The holder is `$CLAUDE_CODE_SESSION_ID`
  (override with `WIN_HOLDER`). `win info` shows who holds it, `win unlock`
  releases it, and `--force` takes it over. The lease is cooperative: a session
  sending keys some other way (VNC, raw `virsh`) bypasses it. Two sessions
  typing at once interleave their keystrokes. That happened on 2026-12-25 and
  turned one session's PowerShell line into a Bing search.
- **Guest-agent commands queue behind each other.** libvirt runs one agent
  command per VM at a time. A slow one (a large chunk while the guest is
  CPU-bound) makes everyone else's `win ps` fail with "cannot acquire state
  change lock". `win` keeps every call short, with 64 KB chunks and a 30 s
  timeout per call, so others get a turn between chunks. Even so, don't push
  big files while someone is benchmarking or gaming in the guest.
- **Killing `win` mid-transfer doesn't cancel the agent command libvirt is
  already running.** The lock clears when that call's timeout (30 s) runs out.

### Limits

- Pushes run at about 0.3 MB/s and pulls at about 2.5 MB/s on an idle guest
  (measured with 5 MB). For anything over ~50 MB,
  serve it from a pod over HTTP and download it in the guest with
  `win ps 'Invoke-WebRequest http://<pod-ip>:8080/file -OutFile ...'` (pod IPs
  are reachable from the VM).
- `guest-exec` output arrives only when the command ends, capped at 16 MB. For
  a long job, write to a log file and `win pull` it.
- `type` knows the US layout only. `--paste` covers anything else.
