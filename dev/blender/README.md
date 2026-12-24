# blender — headless Blender jobs for agents

An agent in the workspace pod has 4 cores. ubuntu-5 has 32. `blender-run`
lets the agent use them. It uploads a scene or script, runs `blender -b` as a
Kubernetes Job on a big node, streams the log, and fetches the renders back:

```sh
blender-run scene.blend -- scene.blend -o //out/f_#### -F PNG -f 1
blender-run --cpu 24 shot/ -- shot/main.blend -o //out/ -a
blender-run build.py          # shortcut for -- --factory-startup --python build.py
blender-run selftest          # Cycles + EEVEE render and network check, ~1 min
```

`blender-run` is on PATH in the claude-workspace image (v50+). It works from
anywhere with `kubectl` and `python3`, so the laptop can run `dev/blender/blender-run` too.

## How a job runs

```
caller ──tar over kubectl exec──▶ blender-files pod ──▶ NFS  /work/<id>/
                                                            ▲
caller ──kubectl create Job──▶ blender-<id> pod (ubuntu-5/4) ┘  mounted at /job
caller ◀──tar over kubectl exec── out/ + blender.log
```

- **Inputs** land in `/job` under their basenames, and Blender runs with `/job`
  as its working directory. A directory input keeps its layout, so relative
  texture paths inside a project folder still resolve.
- **Outputs**: every file the job created or modified, fetched to `--out` at
  its path relative to `/job`. `//out/` is relative to the `.blend`, so
  `proj/main.blend -o //out/` comes back as `proj/out/`. `--out` defaults to
  `$WORKSPACE_SCRATCH/blender/<id>` so frames never land on `$HOME`.
  `blender.log` is fetched alongside. Inputs are not sent back unless the job
  rewrote them. The cut-off is a `.uploaded` marker touched after the upload.
- **Command line**: `blender -b -t <cpu> --python-exit-code 3 <your args>`.
  `-t` matches the CPU request, because Blender otherwise starts a thread per
  host core. `--python-exit-code` makes a Python traceback fail the job. Blender
  would otherwise exit 0, and an agent would trust a render that never happened.
- **Exit status** of `blender-run` is Blender's. 124 means it hit `--timeout`
  (default 2h, and partial `out/` is still fetched), and 125 means
  `blender-run` itself failed.
- **Ctrl-C** detaches and leaves the job running. Use `--detach` to do that on
  purpose, then `blender-run logs <id> -f` and `blender-run fetch <id>`.
  `blender-run ls` lists jobs and `blender-run rm <id>` deletes one.
- **Display**: each job starts Xvfb, because EEVEE and Workbench need a GL
  context. On these GPU-less nodes that is Mesa llvmpipe, which is fine for
  previews and slow for anything big. Use Cycles for final frames.
  Pass `--no-xvfb` for Cycles-only jobs if you like. Xvfb is cheap either way.

Defaults (cores, memory, timeout, node preference, image) come from the
`blender-run-config` ConfigMap this chart renders from `values.yaml` `jobs:`.
Bumping Blender is `build.sh` + `upgrade.sh` here, with no new CLI.

## What it can and cannot do

- **No network.** One NetworkPolicy covers every pod in the namespace: no
  ingress, and egress only to an unanswered TEST-NET address. A script cannot
  `pip install` or fetch an HDRI. Download such things in the workspace and
  pass them as inputs. `kubectl exec` and `logs` go through the kubelet, which
  NetworkPolicy does not see, so the CLI is unaffected. `selftest` probes the
  internet and the API server from inside a job.
- **No credentials.** There is no service-account token, no secrets, a read-only
  root filesystem, uid 1000 and `restricted` PSA (infra/pod-security/policy.json).
- **Quota** for the whole namespace: 40 CPU, 80 GiB, 12 pods and 1 GPU, all as
  requests. Jobs carry no CPU limit. A job over quota fails at `kubectl create`
  with the quota named, rather than sitting Pending.
- **Never on node0 or the laptops**, by name, since only laptop-2 carries the
  `device-type=laptop` label. ubuntu-5 is preferred, then ubuntu-4.
- **Retention**: the janitor deletes job directories with nothing modified in 7
  days. Job objects go after 1 day, and the log survives in the directory.
- Blender 5.2 LTS, from the official tarball (sha256-pinned in
  `image/Dockerfile`). It bundles Python 3 with numpy, but no pip packages.

## Deploy

```sh
./build.sh       # only when image/ changed; bump image.tag + appVersion first
./upgrade.sh     # helm upgrade, then `blender-run selftest`
```

The workspace needs no redeploy for chart or image changes. It needs one only
when `blender-run` itself changes, because the CLI is baked into its image by
`dev/claude-workspace/build.sh`.

## GPU (planned: the RTX 3050 in ubuntu-5)

`blender-run --gpu` is already wired. It requests `nvidia.com/gpu: 1`, sets
`runtimeClassName: nvidia` (k3s ships that RuntimeClass) and passes
`-- --cycles-device OPTIX`. Until a node advertises `nvidia.com/gpu`, it refuses
up front instead of leaving a Job Pending. Making it real is node work, and it
collides with PR #217.

**The conflict.** #217 binds the card to `vfio-pci` at boot so KubeVirt can pass
it to `dev/win11`. A container can only use the card when the host's NVIDIA
driver owns it. One PCI function has one driver at a time, so the card serves
VMs or Blender, never both at once.

**Plan: a switchable card, VM mode by default.** #217 stays as it is: `vfio-pci`
claims the card at boot. A node script flips it at runtime:

1. **Host driver.** Install the headless open kernel module branch that
   `ubuntu-drivers devices` recommends for GA107. Use the `-server-open`
   headless package plus `nvidia-utils`, not the desktop metapackage, so the
   host never starts a display stack. Keep the nouveau blacklist. `vfio-pci`'s
   `ids=` option still wins at boot, so installing the driver changes nothing
   until a switch.
2. **Container runtime.** Install `nvidia-container-toolkit` from NVIDIA's apt
   repo, then restart k3s-agent. k3s detects `nvidia-container-runtime` on start
   and adds the `nvidia` handler to its containerd config. The RuntimeClass
   already exists cluster-wide.
3. **Device plugin.** Add a new `infra/nvidia-device-plugin` chart wrapping
   NVIDIA's `nvidia-device-plugin` Helm chart, with:
   - `nodeSelector` set to node5
   - `runtimeClassName: nvidia`
   - `failOnInitError: false`, so it idles rather than crash-loops while the
     card is in VM mode

   Leave time-slicing off at first: 6 GB is not much to share, and two jobs
   sharing the card get no memory isolation.
4. **The switch.** `scripts/k3s/node-configs/zachd-ubuntu-5/gpu-mode` runs as
   `gpu-mode vm|container|status`:
   - It refuses while a pod or VM is using the card.
   - It rebinds only the VGA function through `driver_override` +
     `unbind` + `drivers_probe`. The HDMI-audio function stays on `vfio-pci`
     in both modes.
   - It restarts the device plugin pod and node5's `virt-handler`, so each
     re-reads what it owns.
   - Each mode makes the other's resource go to 0: `nvidia.com/gpu` in VM mode,
     `nvidia.com/GA107_GEFORCE_RTX_3050_6GB` in container mode. A job for the
     wrong mode then fails fast at `blender-run --gpu`, or sits visibly Pending
     for win11.
5. **Verify.** `blender-run selftest --gpu` must list `OPTIX: NVIDIA GeForce RTX
   3050` under `cycles_devices` and render Cycles.

What to expect from it:

- A 3050 6 GB on OptiX should run Cycles several times faster than node5's CPUs
  on typical scenes, depending heavily on the scene. It has
  **6 GB of VRAM**, and a scene that does not fit fails with an out-of-memory
  error rather than falling back to the CPU.
- EEVEE would still render on llvmpipe under Xvfb. GPU-accelerated EEVEE in a
  headless container needs EGL on the NVIDIA driver, which is a separate piece
  of work and not planned.
- If VM use of the card turns out to be rare, flip the default: drop the
  `ids=` line from `vfio-pci.conf` so the NVIDIA driver claims the card at boot.
  `gpu-mode vm` is then the exception.

ubuntu-4's Iris Xe is no help for Cycles, whose oneAPI backend needs Arc-class
Xe-HPG. It could speed up EEVEE through `/dev/dri` with an Intel GPU device
plugin, but that is not worth doing before the 3050.
