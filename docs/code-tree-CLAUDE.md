# Working in ~/Code

Source of truth: `selfhosted/docs/code-tree-CLAUDE.md` under the shared code
root (`~/Code` on the host, `/home/node/code` in the workspace). Publish it as
both `CLAUDE.md` and `AGENTS.md` at that root so Claude and other coding agents
inherit the same conventions across sibling repositories. Edit this tracked
source, then refresh the shared copies; do not let them diverge. The workspace
init container refreshes both copies from this checkout when it is present.

It exists because the repos under `~/Code` are siblings that share one
deployment convention, and an agent that only sees `~/Code/gamedex` cannot infer
that convention from anything inside it.

## Secrets live in 1Password. `values.local.yaml` is not a file you write.

Every repo here that deploys to the homelab tracks a `values.local.tpl.yaml`
containing **nothing but `op://` references** — no values. `./upgrade.sh`
resolves that template at deploy time and hands helm the result on a pipe or a
tmpfs file that is removed on exit. There is no plaintext copy between deploys,
which is the entire point: secrets used to sit on ext4 next to each chart.

So, in any repo in this tree:

- Do **not** create, edit, or commit a `values.local.yaml`.
- Do **not** paste a resolved secret into `values.yaml` or a chart template.
- Do **not** invent an `op://` path. `secrets show <chart>` prints the real key
  paths with the values elided.

`.example` files are the human-readable record of shape and provenance — a
template of references cannot carry that. Read those, not the vault, to learn
what a chart expects.

## `./upgrade.sh` died at `op inject` — that is a missing session

The error is `FAIL: op inject failed. Signed in?`. It means there is no
1Password session in the environment. It does **not** mean a file is missing,
and the fix is never to reconstruct one by hand.

```bash
eval "$(~/Code/selfhosted/scripts/op-session.sh ensure)"
./upgrade.sh
```

`ensure` prints an eval-able `export OP_SESSION_…` line, reusing the cached
token when it is still valid and otherwise signing in unattended through a pty
using `~/.config/selfhosted/op-password`. The token is cached in tmpfs
(`$XDG_RUNTIME_DIR`), so this is once per login, not once per command. Prefer it
over interactive `op signin`, which cannot run in a hook, a timer, or an agent.

If `ensure` itself fails, `~/Code/selfhosted/scripts/op-session.sh status` says
whether the problem is a dead session or a missing password file. Stop there and
report it — do not route around it.

## The `secrets` CLI

`secrets` is on `$PATH` (bundled from `selfhosted/scripts/secrets.sh`). Vault
work needs no checkout of anything:

```
secrets status [path...]     per-chart: in-sync / drift / not-materialized
secrets show <chart>         key paths only, values elided
secrets edit <chart>         open the vault's copy in $EDITOR on tmpfs
secrets check                assert every reference still resolves, non-empty
```

`edit` and `new` take `--from-stdin`, which is how a non-interactive agent
should write a secret. `new` and `verify` are the two verbs that do need the
selfhosted checkout, and they say so.

If `secrets` warns that it was built from different sources than
`scripts/secrets.sh`, the copy on PATH is a stale bundle:
`~/Code/selfhosted/scripts/build-secrets-cli.sh --install`. The git hooks in
selfhosted now do this automatically, so seeing that warning means the hooks are
not enabled (`git config core.hooksPath .githooks`).

## Work in `~/Code/<repo>`, never in the submodule checkout

`gamedex`, `money`, `sms-relay`, `smitele-bot`, `whatnowgg`, `talaria`,
`diemer-codes`, `DMGSS` and `old-diemer-codes/site` exist **twice**: as a standalone
clone here, and as a submodule inside `~/Code/selfhosted`. The submodule pins
record *what the cluster is running*.

Do the work in `~/Code/<repo>`, push it, and only then bump the pointer in
selfhosted. A commit made inside a submodule worktree is pinned to a sha that
exists on no remote, and selfhosted's `pre-commit` hook rejects it.

## Bulk goes in `$WORKSPACE_SCRATCH`, not `$HOME`

In the workspace pod, `$WORKSPACE_SCRATCH` (`/home/node/scratch`) is a separate
100 GiB volume for anything disposable: throwaway clones and worktrees, build
and test output, browser downloads, fixture captures. If it fills, only the job
writing to it fails. If `$HOME` fills, every Happy session in the pod dies with
it, which is what happened on 2026-11-29.

- Put parallel test checkouts in `git worktree add "$WORKSPACE_SCRATCH/<repo>-<topic>"`,
  not inside the repo (`node_modules/.something/`) and not beside it in `~/code`.
- A pod you create that needs those files must mount the
  `claude-workspace-scratch` claim as well as `-home`.
- Nothing in scratch is backed up, and the workspace janitor deletes entries
  idle for 24 hours. Commit and push anything you want to keep. A linked
  worktree's commits are safe there, because they live in the main repo.

The janitor (`dev/agent-workspace/janitor/`) also cleans up `$HOME`. It deletes
linked worktrees that are clean and idle (48 hours when nested inside a repo,
14 days when they sit directly in `~/code`), and git-ignored `dist/`, `build/`,
`test-results/` and similar folders idle for 24 hours. Above 85% full it waits
only 6 hours. It never deletes anything with uncommitted or untracked changes,
unpushed commits in a standalone clone, or commits that no branch contains. A
file you don't want swept must not be git-ignored build output in an idle tree.

## Python: `uv` for repo dependencies, system Python for one-off scripts

The workspace's `python3` ships `requests`, `numpy`, `pillow`, `jinja2` and
`yaml`, enough for a throwaway script. A repo's own dependencies (`fastapi`,
`sqlalchemy`, `playwright`, …) are not in the image and must not be installed
globally: use `uv sync` / `uv run …` inside the repo. There is no `pip` on
`PATH` by design. For a one-off package, `uv run --with <pkg> script.py`.
`uv`, `ruff` and `shellcheck` are in the image, and `~/.local/bin` is on
`PATH` for anything you `uv tool install`.

## Blender: `blender-run`, not a local `blender`

The workspace pod has no Blender and 4 cores. `blender-run` (on `$PATH`) runs
headless Blender as a Job on the cluster's big nodes and fetches `out/` back to
`$WORKSPACE_SCRATCH/blender/<id>`:

```bash
blender-run scene.blend -- scene.blend -o //out/f_#### -f 1
blender-run build.py            # a bpy script; --cpu/--mem/--timeout/--detach
```

Inputs land in the job's working directory by basename. Job pods have no
network, so download assets first and pass them in. `--gpu` refuses until the
ubuntu-5 RTX 3050 is set up for containers. Details are in
`selfhosted/dev/blender/README.md`.

## Look at what you build: `shot`, `dev-db`, `preview`

Don't report a page as done without looking at it. Don't test a migration
against nothing, and don't test it against production. These three are on
`$PATH`:

```bash
shot page.html --both           # real headless Chromium, desktop + mobile PNGs
shot http://localhost:4321/ --a11y --strict    # + axe violations; exit 1 on console errors
dev-db up postgres --name mig   # throwaway Postgres (also mariadb, redis), 24h TTL
eval "$(dev-db env mig)"        # DATABASE_URL
preview up                      # build this checkout → https://pv-<repo>-<branch>.zachd.duckdns.org
preview shot <name> / -- --mobile
```

- `shot` prints each PNG path on stdout, then console errors, failed
  requests and horizontal overflow on stderr. Open the PNG with your image
  reader. Files and directories are served over http, and WebGL works
  through SwiftShader (slowly: give a 3D page `--timeout 240`). Output goes to
  `$WORKSPACE_SCRATCH/shots/` by default.
- `dev-db` databases live in the `devdb` namespace with their data in an
  emptyDir: `ls`, `shell NAME`, `load NAME dump.sql`, `dump`, `extend`, `rm`.
  The janitor deletes them at their TTL.
- `preview` runs one container behind Authelia. From the workspace, use the
  no-login in-cluster URL `http://pv-<name>.preview.svc.cluster.local`, which
  `preview shot` does for you. Give the public URL to the owner. `--db NAME`
  wires a dev-db in. Never pass a production secret to a preview.

Details: `selfhosted/dev/devdb/README.md`, `selfhosted/dev/preview/README.md`,
and "shot" in `selfhosted/dev/agent-workspace/README.md`.

## Windows: `win`, not RDP or raw `virsh`

The `dev/win11` VM is drivable from the workspace with `win` (on `$PATH`):

```bash
win ps 'Get-ComputerInfo | Select-Object OsName, OsVersion'   # PowerShell as SYSTEM, real exit code
win push ./build build ; win pull C:\agent\build\out.zip .
win screenshot                  # then open the PNG
win click 640 400 ; win type 'hello' --enter ; win key win+r
```

- Use `win ps` for anything a command can do. Keyboard and mouse are for GUI
  steps only.
- Input takes a shared lease. If `win` says another session holds it, wait or
  message that session; don't `--force` over a live one. Don't send keys any
  other way (VNC, `virsh send-key`): that bypasses the lease, and two
  sessions' keystrokes interleave.
- One guest-agent command runs at a time per VM. Big transfers while someone
  else is using the guest make their commands fail; see
  `selfhosted/dev/win11/README.md` "Driving it from an agent".

## Nodes: `onnode`, not raw `tailscale ssh` or `kubectl debug`

For root on a k3s node's host, use `onnode` (on `$PATH`):

```bash
onnode ls                                   # Ready, pods/max, and which route each node will use
onnode zachd-ubuntu-2 'uptime; free -h'     # bash -c as root on the host, real exit code
onnode zachd-ubuntu-2 -f fix.sh             # a script; `-f -` for stdin
onnode zachd-ubuntu-2 --unit fix-1 '...'    # detached under systemd-run, survives k3s restarts
onnode all 'uname -r'                       # every Ready node
```

- By default it runs through a privileged helper pod in kube-system
  (`nsenter` into PID 1). That needs no human and takes about a second.
- It falls back to `tailscale ssh root@<node>` only when the node is
  NotReady, full (`OutOfpods`), or can't pull the image. Tailnet SSH is in
  **check mode**: it can stop and wait for the owner to approve a
  `login.tailscale.com/a/…` link in a browser. **That is not a hang.**
  `onnode` prints a `NEEDS THE OWNER` banner with the link as soon as it
  appears, waits up to 15 min, then exits 75.
- When `onnode ls` shows `ssh (check)` for your node, run it with
  `run_in_background: true` and give the owner the link from its output
  right away. Never pipe `tailscale ssh` through `head`/`tail` or
  `2>/dev/null`, because that hides the prompt.
- Anything that restarts k3s or the network goes in `--unit`, with its own
  health check and auto-revert. See `selfhosted/dev/onnode/README.md`.

## TrueNAS: `nas`, not the web UI or democratic-csi's key

`nas` (on `$PATH`) reads the NAS over its JSON-RPC API:

```bash
nas version ; nas pools ; nas alerts        # health at a glance
nas datasets vault/k8s -d 1                 # used / avail / quota
nas shares ; nas services ; nas tasks       # what is exported, running, scheduled
nas call pool.dataset.query '[[["id","=","vault/media"]]]' --json
```

- It always uses the `nas-readonly` key (TrueNAS role `READONLY_ADMIN`), so
  the NAS refuses any write. `nas-admin` is for the plan/apply flow in
  selfhosted issue #328, not raw calls. Don't work around that.
- Never borrow democratic-csi's key from its pods. It is a root key, and
  using it for anything else is exactly what the storage boundary forbids.
- TrueNAS rate-limits logins and each `nas` command is one login. Prefer
  one `--json` call over a loop of many. If you hit `rate limit`, wait a
  minute. See `selfhosted/infra/truenas/README.md`.

## Grafana: `grafana`, and you already have read and write

Metrics, logs and alerts are in Grafana Cloud. `grafana` (on `$PATH` from
workspace v62; `~/Code/selfhosted/infra/grafana/grafana` otherwise) fetches
its own token from 1Password. Don't ask the owner for one.

```bash
grafana alerts ; grafana rules              # what is firing, rule state
grafana prom 'up == 0' ; grafana prom '…' --since 6h
grafana logs '{namespace="claude"} |= "error"' --since 30m
grafana api GET /api/search?query=nodes     # any API call, raw JSON
grafana api POST /api/annotations '{…}' --edit
```

- The default token is a Viewer. `--edit` switches to an Editor token
  (annotations, silences, dashboards). Neither can touch datasources,
  users or tokens.
- Durable dashboards, alert rules and contact points live in
  `selfhosted/infra/grafana-dashboards` and ship with its `./upgrade.sh`. An
  API edit to one is overwritten by the next push.
- An empty query usually means alloy doesn't ship that series. Check
  `selfhosted/infra/alloy/README.md` before concluding nothing happened. The
  `grafana` skill and `selfhosted/infra/grafana/README.md` have the rest.

## Missing something? `feature-request`

When a task hits a gap in the workspace (a tool you had to install by hand, a
command not found, access you lacked, a capability that would have helped),
work around it, finish, and then decide whether to file it:

```bash
feature-request search ffmpeg
feature-request file --kind tool --name ffmpeg --title "ffmpeg in the image" \
  --need "what the task needed" --workaround "what you did" --suggest "the change"
```

It opens a labelled issue in `zdiemer/selfhosted`, or adds a +1 to an open one.
Kinds are `tool`, `access`, `capability` and `friction`. File when another
session would plausibly hit the same gap. Skip repo dependencies (they go in the
repo's lockfile), one-offs (`uv run --with`), and anything you can fix in a PR
yourself. The repo is public, so never put a secret in the text. The CLI
refuses one anyway. The `feature-request` skill has the full guidance.

## Waiting: wait on the event, don't `sleep`

A foreground `sleep` holds your turn while nothing happens, and the owner's
next message (from the phone, Signal, or the terminal) can't land until it
ends. Each thing you wait for has a way to wait on it directly:

- **A background task you started** (`run_in_background`): you get a
  completion notice when it exits. Don't sleep and then `tail` its output.
- **CI**: `gh pr checks <n> --watch` or `gh run watch <id>`, with
  `run_in_background: true`.
- **Kubernetes**: `kubectl rollout status deploy/x --timeout=5m`, or
  `kubectl wait --for=condition=Ready pod/x --timeout=5m`. Both return the
  moment it's ready.
- **Anything else** (a URL answering, a file appearing, a log line): use the
  Monitor tool with an until-loop. It is deferred in these sessions, so load it
  first with ToolSearch `select:Monitor`. Or run the loop itself with
  `run_in_background: true`.
- **Nothing to wait on**: end the turn. A notification or the owner will
  bring you back.

Short sleeps are fine for real backoff, like a retry pause. In the workspace
pod a hook enforces this. It refuses a foreground `sleep` of 30 s or more, or
10 s or more inside a loop, and its message lists the options above.
Backgrounded commands are not checked.

## Deploying

**Default: merge, then deploy.** Once your PR's CI is green, squash-merge it
(`gh pr merge --squash --delete-branch`) and deploy what it changed. Don't stop
at an open PR and wait to be asked. The owner set this on 2026-11-29. Exceptions:

- CI is failing or pending: wait for green, or fix it. Never merge red.
- A merge needs a bypass (`--admin`, `--no-verify`, a forced push): stop and ask.
- A pin-only change in selfhosted (`submodules: record what the cluster is
  running`) has nothing to deploy. It records a deploy that already happened.
- Redeploying `dev/agent-workspace` restarts the pod your session runs in. Do
  it last, after everything else is merged and reported, and say so first.

Prefer each repo's `./upgrade.sh` over a raw `helm upgrade` — several do real
pre-flight work (Minecraft flushes the world and takes a backup first). If you
changed anything the image is built from, `./build.sh` first and bump the tag:
`imagePullPolicy: IfNotPresent` means reusing a tag will not re-pull.
