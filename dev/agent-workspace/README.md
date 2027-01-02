# agent-workspace

Formerly `dev/claude-workspace`. The directory, chart name and vault item
(`dev-agent-workspace`) were renamed on 2026-12-28. The Kubernetes names were
not. The helm release, Deployment and Service are still `claude-workspace` in
namespace `claude`, and so are the PVCs (`claude-workspace-home`,
`claude-workspace-scratch`), the image (`zdiemer/claude-workspace`) and the
tailnet device. Renaming those would recreate the PVCs, so they stay. Write
`kubectl -n claude ... deploy/claude-workspace` as before.

Always-on coding-agent workspace on the cluster, replacing ephemeral SSH
sessions from the iOS terminal app. One pod, one `$HOME` on a PVC, several
ways in sharing that home:

- **`/term`** — [ttyd](https://github.com/tsl0922/ttyd) running
  `tmux new -A -s main`: the real Claude Code TUI. Every browser connection
  attaches to the *same* tmux session, so closing Safari — or iOS suspending
  it — leaves claude running; reopening `/term` lands back in the live
  session. Reachable on `claude.zachd.duckdns.org` — **tailnet only**, and
  additionally gated behind Authelia forward-auth (same pattern as
  `docs/stirling-pdf`). It used to be published on the Cloudflare tunnel at
  `claude.diemer.codes`; that put a web terminal on a cluster-admin pod on the
  open internet with a single boolean in the way. Two independent gates is the
  right number for a root shell. See `values.yaml` `ingress.cloudflareHosts`.
- **[Happy](https://github.com/slopus/happy) app** (iOS/Android/web) — run
  `happy` instead of `claude` in tmux and the phone gets full remote control
  of that same real-harness session (plan mode, permission prompts as push
  notifications), relayed E2E-encrypted through the self-hosted
  [`dev/happy-server`](../happy-server/) on `happy.zachd.duckdns.org`.
  This replaced CloudCLI (claudecodeui), which drove claude through headless
  mode and lost most of the harness (plan mode, hooks, skills); nothing
  serves `/` anymore.
- **Signal / WhatsApp** — text the bot and it drives headless `claude -p`
  in this same `$HOME`; permission prompts round-trip as "reply 1/2/3"
  messages. The low-bandwidth surface: airline free-messaging wifi and
  slow data pass Signal/WhatsApp text when nothing else moves. See
  [Messaging surface](#messaging-surface).
- **[Rex](https://www.superlogical.com/rex/)** (Mac, iOS, Windows beta). The
  `rex` sidecar runs a Rex server, and the Rex apps attach to it as a remote
  host over its own tailnet device. Each Rex pane is a real terminal in this
  pod, so `claude` runs with the full harness, the same as in `/term`. Sessions
  survive closing the app, and Claude Code panes come back as
  `claude --resume` after a pod restart. See [Rex surface](#rex-surface).

## What persists, what doesn't

Bakery is retired: the workspace image, containers and routes no longer include
it. Any historical Bakery data on the home PVC is retained; removing the
harness does not authorize deleting its session history.

The home PVC holds `~/.claude` (OAuth credentials + conversation history),
`~/.happy` (Happy pairing keys), `~/.ssh`, and repos under `~/code` — all
of it survives pod deletes and reschedules, on any node (no hostPath, no
nodeSelector; the subscription login lives on the PVC, which is what frees
this chart from claude-bridge's node pin).

`/tmp` is shared, disk-backed ephemeral storage with a 16 GiB usage limit
(`tmp.sizeLimit`). It does not consume the home PVC or charge temporary file
contents against container memory limits. Pod replacement clears it; kubelet
enforces the usage limit through eviction, so `df /tmp` shows the node filesystem
capacity rather than a dedicated 16 GiB filesystem.

The tmux server itself is in-memory: a **pod restart drops tmux sessions and
any live claude process**. Recovery is cheap — the conversation jsonl is on
the PVC, so open `/term` and `claude --resume` (or `claude -c` for the most
recent; both work under `happy` too).

## First install

```sh
# 1. Image (once per Dockerfile change; needs the registry credential, see infra/registry)
./build.sh

# 2. Install with ingress off
python3 ../../infra/pod-security/namespace.py ensure claude   # labelled, from policy.json
helm install claude-workspace . -n claude -f values.yaml
kubectl -n claude get pods -w

# 3. Smoke test the ports
kubectl -n claude port-forward svc/claude-workspace 7681:7681 8088:8088
#   http://localhost:7681/term → tmux prompt echoes keystrokes
#   http://localhost:8088/ → journal viewer's latest runs

# 4. Expose
cp values.local.yaml.example values.local.yaml   # ingress.enabled: true
./upgrade.sh
```

**No Cloudflare step — this host is deliberately not on the tunnel.** Reaching
it requires being on the tailnet first (`infra/duckdns` is in `mode: tailnet`,
so `claude.zachd.duckdns.org` resolves to an unroutable 100.x address), then
passing Authelia. If a `claude.diemer.codes` Public Hostname still exists on
the tunnel from before the delisting, delete it: Traefik no longer has a
matching router, so it 404s rather than failing, and nothing tells you it is
still configured.

## First use (all from the phone, in-browser)

1. `https://claude.zachd.duckdns.org/term` → Authelia 2FA → tmux prompt.
2. Run `claude` → it prints an OAuth URL. Open it in a second tab, authorize
   with the claude.ai subscription account, paste the code back. Credentials
   land in `~/.claude/.credentials.json` on the PVC — this is the only login
   claude ever needs. (The other three agents have their own; see
   [Other agents](#other-agents).)
3. Git: `ssh-keygen -t ed25519 -C claude-workspace`, add
   `~/.ssh/id_ed25519.pub` to GitHub, then clone into `~/code/`. The key
   persists on the PVC. (NetworkPolicy allows egress 443 + 22 to public IPs
   only.)
4. Happy pairing (needs `dev/happy-server` deployed first): install the Happy
   app on the phone, set its custom server URL to
   `https://happy.zachd.duckdns.org` (tailnet only — the phone needs Tailscale
   up), then in tmux run `happy` and scan the QR it prints. The QR embeds that
   same duckdns host, which both the pod and the phone can reach, so pairing
   works as it always did.
   Pairing keys land in `~/.happy` on the PVC. From then on, `happy` instead
   of `claude` = same session, controllable from the phone with push
   notifications for permission prompts.

## Other agents

Since image v32 claude is not the only agent here. Three more are on `PATH`,
each a real CLI with its own agent loop, tools, and model — not a model id
handed to claude:

| CLI | Agent | Login (once, from `/term`) | Lands on the PVC |
|---|---|---|---|
| `codex` | OpenAI Codex | `codex login --device-auth` | `~/.codex/auth.json` |
| `gemini` | Google Gemini | `gemini`, then paste the OAuth code | `~/.gemini/gemini-credentials.json` |
| `muse` | Meta Muse Code | `muse login` (device code) | `~/.config/muse` + `~/.local/share/muse` |

**No API key is involved in any of them**, and none is stored in the chart or in
1Password. All four agents run on subscriptions, which is the same bargain
claude has always had here — and the same reason the messaging gateway shells
out to a CLI instead of using an SDK.

Each login is a one-time interactive pass, exactly like `gh auth login`. The
dirs are created 0700 by `init-home`; the PVC is cleartext iSCSI, so treat them
the way you would `~/.claude`.

Smoke-test each one after logging in — this is what tells you the credential
actually works headlessly, which is the thing both the gateway and Happy depend
on:

```sh
codex  exec --json "print hello"
gemini -p "print hello" --output-format json
muse   exec --json "print hello"
muse-acp --selftest
```

### From Happy

`happy` has shipped multi-agent subcommands since 1.2.0 — the pod was only ever
missing the binaries. Run any of these in tmux instead of plain `happy`:

```sh
happy codex             # Codex
happy gemini            # Gemini, over ACP
happy acp -- muse-acp   # Muse, via the ACP adapter
```

All of them share this `$HOME`, so they see the same `~/code` checkouts and the
same git/ssh identity.

### Why gemini-cli and not agy

Google's newer Antigravity CLI (`agy`) persists its OAuth token **only** through
the `org.freedesktop.secrets` D-Bus API, and degrades to nothing when that is
absent rather than falling back to a file the way docker and gh do
(google-antigravity/antigravity-cli#57). There is no dbus or keyring daemon in
this image, and no good way to share one session across the pod's containers —
`term`, `happy-daemon` and `messaging-gateway` are separate containers. The API
key path (`GEMINI_API_KEY` + `modelProvider` in settings.json) works headlessly
but is a different quota from the subscription. `gemini-cli` writes a plain
`~/.gemini/oauth_creds.json`, speaks ACP via `--experimental-acp`, and needs
none of that.

0.60.0 writes `gemini-credentials.json`, not the `oauth_creds.json` older
write-ups describe. If `gemini` ever claims it is not logged in despite the file
being there, it is google-gemini/gemini-cli#5474 — the token is only picked up
when the CLI starts from `~/.gemini`. The workaround is a `~/.gemini/.env`
setting `GOOGLE_CLOUD_PROJECT`.

### Muse is pinned, not self-updating

Upstream only documents `curl https://dev.meta.ai/install.sh | bash`, which
installs a self-updating launcher into `~/.local/bin` — unusable under a
read-only rootfs and impossible to pin. The channel endpoint and the manifest it
points at are both public and unauthenticated, though, and the manifest hands
out a direct versioned artifact URL plus its sha256, so the Dockerfile pins the
binary like everything else here. To bump it:

```sh
curl -s https://api.meta.ai/muse-code/channels/muse-stable          # → version, manifest_url
curl -s "<manifest_url>" | jq -r .artifacts.x86_linux.checksum      # → MUSE_SHA256
```

It is ~300MB, by a wide margin the largest thing in the image.

### Which Muse model

`muse-spark-1.3` and `muse-spark-1.3-contributor` are the same model. The
contributor row is ~12x cheaper ($0.10 vs $1.25 /Mtok in) because its data is,
in Meta's words, *"used to improve our products"*.

The default here is the **non-contributor** one. What goes through this pod is
private repos, `~/code` checkouts and a cluster-admin seat; that is not training
data, and the price difference is not a reason to make it some. `!model
muse-spark-1.3-contributor` still selects it per chat when the work is
throwaway. See [Muse Spark](https://developer.meta.com/ai/models/muse-spark/).

**Muse's own default is the contributor row.** Its ACP session comes up with
`model_id: muse-spark-1.3-contributor, source: startup`, so the chart's
`messaging.agents.museModel` is not cosmetic — it is the thing that moves a run
off the training-data variant, applied per session via
`session/set_config_option`.

### What each agent actually offers

Probed against the live adapters once logged in, rather than taken from docs:

| Agent | Models advertised | Its default | Effort option |
|---|---|---|---|
| `codex` | `gpt-6-astra`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`, `gpt-5.5` | `gpt-6-astra` | yes (`low`) |
| `muse` | `muse-spark-1.3`, `muse-spark-1.3-contributor`, `muse-spark-1.2`, `muse-spark-1.2-contributor` | ⚠️ `muse-spark-1.3-contributor` | yes (`medium`) |
| `gemini` | **none** — advertises no model config option | n/a | no |

So `!model` and `!effort` work on codex and muse, and are refused on gemini
(`messaging.agents.geminiModel` is inert, kept only in case a later gemini-cli
starts publishing one). `codex-acp` will not start at all until
`codex login --device-auth` has run — it bridges to `codex app-server`, which
hangs with no output when unauthenticated.

## Cluster powers

Since image v2 the workspace is a full operations seat, not just a dev shell.
Three capabilities, three mechanisms:

- **Deploy anything with helm/kubectl** — the pod's ServiceAccount is bound to
  **cluster-admin** (`rbac.clusterAdmin`, see the ⚠️ in values.yaml). kubectl
  and helm pick up the in-cluster SA token automatically. `init-home` also
  writes that same identity to `~/.kube/config` as the context
  `claude-workspace` (CA plus `tokenFile`, so token rotation keeps working),
  for tools that check a context by name, like talaria's Tiltfile. It only adds
  the context when missing and never replaces an existing current-context.
- **Run `tilt up`** — `tilt` is baked in (pinned, checksum-verified) for
  talaria's `talaria-dev` environment, whose Tiltfile builds with buildctl when
  there is no docker.
- **Build + push images to the in-cluster registry** — `buildctl` against the in-cluster rootless
  buildkitd ([`infra/buildkit`](../../infra/buildkit/)); every per-chart
  `build.sh` falls back from docker to buildctl automatically. Push auth comes
  from `~/.docker/config.json` on the PVC (setup below).
- **Create repos + open PRs with `gh`** — the GitHub CLI is baked into the
  image (since v5). A one-time `gh auth login` (device flow) persists under
  `~/.config/gh` on the PVC, so Claude can scaffold and push new app repos
  (e.g. `finance/money`) without leaving the workspace. This is a **separate**
  credential from the registry password below: `gh` needs a
  token with `repo` + `read:org` scope.
- **Node maintenance (`scripts/k3s/`)** — a `tailscaled` container (userspace
  networking, unprivileged) joins the pod to the tailnet so
  `tailscale ssh root@<node>` works. The `tailscale` CLI in the image is a
  wrapper pointing at the shared socket in `/tmp/tailscale/`.
- **Root on a node's host: `onnode`** (since v58). It runs through a privileged
  kube-system helper pod first, and uses `tailscale ssh` only when the node is
  NotReady or full. Tailnet SSH is in check mode, so the ssh route can stop
  and wait for the owner to approve a link in a browser. `onnode` prints that
  link in a `NEEDS THE OWNER` banner instead of looking hung. See
  [`dev/onnode`](../onnode/).
- **The TrueNAS API: `nas`** (since v60). It reads pools, datasets, shares,
  services, disks, alerts and tasks with the `nas-readonly` key, over the
  NetworkPolicy's single NAS rule (`networkPolicy.nasIP`, HTTPS only). See
  [`infra/truenas`](../../infra/truenas/).
- **Grafana Cloud: `grafana`** (since v62). PromQL, LogQL, firing alerts and
  the raw HTTP API with the `agent-readonly` Viewer token, or the
  `agent-editor` Editor token on `--edit`. See [`infra/grafana`](../../infra/grafana/).
  The `grafana` skill comes from `docs/agent-skills/`, which the init
  container copies into `~/.claude/skills/` on every start.
- **Look at pages with `shot`** (since v52). See below.
- **Throwaway databases and branch previews**: `dev-db` and `preview` (since
  v52), documented in [`dev/devdb`](../devdb/) and [`dev/preview`](../preview/).
  The NetworkPolicy allows TCP to the `devdb` namespace on the engine ports and
  to the `preview` namespace on any port, so agents reach both directly.

⚠️ Together these make Authelia forward-auth the ONLY thing between the
internet and cluster-admin + root-on-every-node. Never disable
`auth.forwardAuth` or expose the Service any other way while
`rbac.clusterAdmin` / `tailscale.enabled` are on.

### shot

`shot` is real headless Chromium: Playwright's headless shell, pinned in
[`shot/package.json`](shot/package.json), with SwiftShader for WebGL. It
replaces the scratch-volume Chromium and `LD_LIBRARY_PATH` workaround agents
used to rebuild by hand.

```bash
shot site/index.html                 # a file or a directory is served over http on 127.0.0.1
shot https://example.com --both      # 1280x800 and an iPhone-sized 390x844 @3x
shot dist/ --full --dark --a11y      # whole page, dark scheme, axe-core violations
shot http://localhost:4321/ --click '#menu' --wait-for '.open' --selector nav
shot page.html --diff before.png     # + a diff image and the % of pixels changed
shot diff a.png b.png                # just the diff; exit 1 if any pixel differs
```

stdout carries only the PNG paths, one per line. stderr carries the page
title, HTTP status, load time, console errors and warnings, uncaught
exceptions, failed requests, any HTTP status of 400 or more, and horizontal
overflow. `--strict` exits 1 if any of those appeared. `--text` prints the
visible text. Output defaults to `$WORKSPACE_SCRATCH/shots/`, not the session
scratchpad, which a restart wipes.

WebGL renders in software, at about 0.4 fps for a heavy three.js scene. Give
such pages `--timeout 240` and a longer `--wait`.

The browser lives read-only in `/opt/ms-playwright`. `PLAYWRIGHT_BROWSERS_PATH`
is set only inside the `shot` wrapper, so a repo's own Playwright, pinned to a
different version, still installs its browser into `~/.cache/ms-playwright`.
That now works without extra libraries, because the image build ran
`playwright install --with-deps`.

### Feature requests

`feature-request` lets any agent in the pod (Happy, Rex, `/term`, the Signal
and WhatsApp gateway, codex and gemini through `AGENTS.md`) ask for a change
to the workspace by opening a structured GitHub issue in this repo. It exists
because agents kept installing the same tools by hand, one session at a time,
and the owner never heard about it. Whether to file is the agent's call; the
[`feature-request` skill](../../docs/agent-skills/feature-request/SKILL.md)
says when it is worth it.

```bash
feature-request file --kind tool --name ffmpeg --title "ffmpeg in the image" \
  --need "what the task needed" --workaround "what I did" --suggest "Dockerfile line"
feature-request search ffmpeg        # open and closed requests that match
feature-request list                 # open requests
```

| Kind | For | Label |
|---|---|---|
| `tool` | a CLI, runtime, library or font missing from the image (`--name` required) | `request:tool` |
| `access` | a credential, permission, network path or RBAC verb | `request:access` |
| `capability` | a new workspace feature, integration or surface ability | `request:capability` |
| `friction` | works, but costs every session time | `request:friction` |

Every issue also gets `agent-request`, `enhancement` and an `area:` label
(`--area`, default `workspace`). The labels are created on first use. Triage is
the owner's: add a P-label, or close as **not planned** with a reason, which
stops agents refiling it.

What the CLI enforces, since agents run it unattended:

- **Dedupe.** A hidden key in the body (`tool:<name>`, else the kind plus the
  title's significant words) matches open and closed requests. An open match
  gets a +1 comment with the new session's context, at most once per session.
  A lookalike title stops with exit 3 and the candidates, and the agent chooses
  `--dup-of N` or `--new`. A closed match is reported, not refiled, without
  `--new`.
- **Redaction.** This repo is public. Text that looks like a token, private
  key, JWT, `OP_SESSION_*`, password assignment or e-mail address is refused
  (exit 2) without echoing it. `op://` references pass.
- **Volume.** `FEATURE_REQUEST_DAILY_CAP` (default 5) new issues per rolling
  24 h, counted from GitHub, so every container shares one budget.
- **Context.** Surface, agent, container, working directory and Claude session
  id go into a table, so the owner can find the conversation.

It talks through `gh` as the owner's account, so issues show up as filed by
`zdiemer` and the body says an agent filed it. The gateway allows
`Bash(feature-request:*)` without a phone round-trip (`messaging.allowedTools`),
because the point is that agents decide. A delegated instance has no `gh`
login on its own PVC, so there it fails at `gh` rather than filing as the owner.

A managed-settings hook ([`feature-request/install-nudge.py`](feature-request/install-nudge.py),
PostToolUse and PostToolUseFailure on Bash) adds one line of context when an
agent installs something outside a repo (`uv tool install`, `npm i -g`,
`apt-get download`, `pip install` outside a venv, `curl | sh`, …) or hits
`command not found`. Once per name per session; it never blocks, and repo
dependency work (`uv sync`, `uv add`, `npm install` without `-g`) is ignored.

### One-time setup (from `/term`)

1. **Tailscale**: `tailscale up --ssh=false --hostname=claude-workspace
   --accept-dns=false`, open the printed URL, authorize. Then in the Tailscale
   admin console: approve the node (if approval is on) **and make sure the ACL
   `ssh` rules allow this node as a source for `root@` the k3s nodes** — a
   healthy `tailscale status` with a failing `tailscale ssh` means ACLs, not
   the pod. State persists on the PVC.
2. **Registry credential** for `registry.zachd.duckdns.org` in
   `~/.docker/config.json` — the recipe is in
   [`infra/registry/README.md`](../../infra/registry/README.md) ("Pushing from
   somewhere new"); it reads the password from the vault, no typing. A GHCR
   entry is only still needed for the two images that remain on GitHub
   (rachel-freeman, whatnowgg).
3. **GitHub CLI** (`gh`, for creating repos / pushing from the pod): run
   `gh auth login` (choose GitHub.com → HTTPS → login with a web browser) and
   authorize the device code. Use a token/login with `repo` + `read:org` scope
   — the registry password above is not a GitHub credential and `gh` will reject it. Auth persists
   on the PVC at `~/.config/gh`.
4. **Repo**: clone this repo to `~/code/selfhosted`. The secrets it needs are
   no longer a manual step — see below.
5. **Gotcha**: kubectl/helm use the in-cluster SA only while `~/.kube/config`
   does not exist. If one ever lands on the PVC it silently takes precedence
   and everything breaks confusingly — `rm ~/.kube/config` is the fix.

### Secrets

Two paths, deliberately. The pod needs every chart's `values.local.yaml` or
deploys from here fail on `required` values — or worse, silently render a
secret empty.

**The relay is the bootstrap path.** `secret/selfhosted-secrets` (ns `claude`)
is a bundle the laptop publishes with
[`scripts/secrets.sh`](../../scripts/secrets.sh) `publish`. It is mounted into
the `init-home` initContainer, which unpacks it on **every pod start**, so a
restart is self-sufficient and needs nobody — this used to be a
`secrets.sh pull --from-cluster` you had to remember, and a pod that came back
without it looked fine right up until a deploy. `publish` still applies it
immediately when the pod is already running.

It grants the pod nothing new: this SA is cluster-admin (`templates/rbac.yaml`)
and can already read every Secret in the cluster, including the rendered chart
Secrets carrying these same values. It needs no credentials, which is exactly
why it stays even though the pod can now reach 1Password.

**1Password is the return path**, and it is optional
(`secrets.onePassword.enabled`, credentials in `values.local.yaml`). Without it
the relay is one-directional: a secret edited *here* sits on the PVC until the
laptop publishes over the top of it. With it, `scripts/secrets.sh` `pull`,
`push` and `sync` all work here —
[`scripts/op-session.sh`](../../scripts/op-session.sh) signs in unattended from
`~/.config/selfhosted/op-password`, adding the account on first use if the PVC
has never seen it. Turned on 2026-08-12; verified by pushing a change from the
pod and watching the laptop see it as `DRIFT (vault newer)`.

The one thing that does *not* work here is the NAS archive `push`/`sync` chain
onto a write. This image ships neither `age` nor `smbclient`, and the netpol
excludes RFC1918 anyway, so the pod has no route to the NAS by design. That
used to end a pod push with a bare `FAIL: age required` printed *after* the
vault write had already succeeded; `secrets.sh` now skips the archive where one
cannot be taken and says so. The vault holds the change either way, and the
laptop's next `push`/`sync`/weekly timer sweeps it into an archive.

The honest accounting, since this reverses an earlier decision recorded here:
the account password is now on the PVC. Against a cluster-admin SA that could
already read the rendered Secrets, what is genuinely new is reach into vault
items no chart has deployed yet. Everything stays behind Authelia. The earlier
objection assumed Service Accounts (a Teams/Business feature this account does
not have) were the only alternative to the password; the pty sign-in in
`scripts/lib/op-signin-pty.py` is the third option that did not exist then.

**Other repos:**
- gamedex / money / smitele-bot / sms-relay / whatnowgg (standalone clones): in
  scope by default now — `publish` bundles them, and they land beside each clone
  under `~/code` if the clone exists.
- talaria keeps secrets sops-encrypted in-git; the image ships `sops` (age
  support built in). Its age private key belongs in the vault, materialized to
  `~/.config/sops/age/keys.txt` (chmod 700 dir / 600 file) — sops' default
  search path, so it works in every shell and script with no env var (a
  `SOPS_AGE_KEY_FILE` export in `~/.bashrc` only reaches interactive shells).
  ⚠️ That key decrypts every talaria secret.

### Self-upgrade

`./upgrade.sh` from inside the pod works — helm applies server-side — but the
`Recreate` strategy then kills this very pod, so **your session dies at the
"Waiting for rollout" line**. That's expected: reconnect to `/term`,
`claude --resume`, then check `helm status claude-workspace -n claude` and
`kubectl -n claude rollout status deploy/claude-workspace`.

Helm used to be collateral damage in that: it writes the new revision as
`pending-upgrade`, applies, and only then marks it `deployed`, so the kubelet's
SIGTERM landing in between left a permanently pending revision and every later
upgrade failed with "another operation is in progress". `upgrade.sh` now
handles both ends of it:

- It **ignores SIGTERM around the helm call**. An ignored signal disposition
  survives `exec`, so helm inherits it and finishes inside the pod's
  termination grace period — 30s against an operation that needs
  milliseconds. The pod still goes down; it no longer takes the release record
  with it.
- On startup it **repairs an already-stuck release**: the pending revision is
  dropped and the previous one restored to `deployed`, then the normal upgrade
  re-applies and converges. Deliberately "forget the dead revision" rather than
  "assume it worked" — a killed run may or may not have applied its manifests,
  and re-applying is correct either way.

From the messaging surface the session itself survives, because the gateway
stores `session_id` and resumes it on the new pod. A `/term` tmux session does
not; that one needs `claude --resume`.

Image-only refresh (tag unchanged): `kubectl -n claude rollout restart
deploy/claude-workspace` — same session-death caveat.

## Rex surface

[Rex](https://www.superlogical.com/rex/docs/) is a terminal built around a
server that owns the sessions, plus clients that attach to it. The server runs
in the `rex` container (`rex server run`). Clients are Rex for Mac, Rex for
iOS, Rex for Windows (beta, through the Rex Discord), and the `rex` CLI. There
is no Linux client yet. The binary is pinned by version, commit and sha256 in
the Dockerfile (`REX_*` ARGs), because upstream's `install.sh` wants apt and
systemd.

**How clients reach it.** With `--tailscale`, the server joins the tailnet as
its own device, `rex-workspace` (`rex.tailscale.hostname`). That device is
separate from the `tailscaled` container: that one is userspace networking, so
no other process can listen on its address. The address is
`https://rex-workspace.taila58f7e.ts.net`. The server admits only the Tailscale
user who signed its device in. That gate is tailnet membership plus your own
Tailscale identity, the same trust model as `tailscale ssh`, and there is no
Authelia in front of it. Rex has no login of its own yet. Upstream says it
"trusts a caller based only on how they connect", so do not add
`--allow-anonymous` or a plain `http` listener. Either one would put a
cluster-admin shell on the network with no gate at all.

**Where things live.**

| What | Where |
| --- | --- |
| Sessions, snapshot, tailnet login | `~/.local/state/rex` (home PVC) |
| Config | `~/.config/rex/init.lua` (home PVC; `rex config check`) |
| Server socket | `/tmp/rex` (pod-shared emptyDir; `REX_RUNTIME_DIR`) |

`REX_AUTOSTART=0` is set image-wide. A `rex` typed in `/term` or a Happy
session therefore talks to the sidecar's server instead of starting its own
private one in that container.

### One-time setup

1. Sign the server's tailnet device in. The link is in the log:
   `kubectl -n claude logs deploy/claude-workspace -c rex | grep -i login`
   (or `rex server status` from `/term`). Sign in as yourself, not as a tagged
   device: a tagged device has no owner, and the owner-only check would then
   need `--tailscale-allow-tailnet-members`.
2. Install the Claude Code integration from `/term`:
   `rex skill setup --agent claude`. It adds `~/.claude/skills/rex` and a
   startup hook in `~/.claude/settings.json`. The hook is what reports
   `claude --resume <uuid>`, so it is what makes a restart bring Claude back
   instead of a bare shell.
3. On each client device, sign it in to the same tailnet as the same user, then
   add the host:
   - **Mac / iOS / Windows app:** Settings > Remote Hosts, or Settings >
     Tailscale to use the app's built-in Tailscale instead of the system
     Tailscale app. Point it at `https://rex-workspace.taila58f7e.ts.net`.
     On iOS, `rex server tailscale pair` in `/term` shows the address as a
     QR code.
   - **CLI on any OS:** `rex hosts add workspace https://rex-workspace.taila58f7e.ts.net`,
     then `rex -S workspace ls`.

### Restarts

A pod restart or deploy ends every program in every Rex pane, as it does for
tmux. The difference is what comes back. On SIGTERM the server saves its
sessions, and on start it restores sessions, windows, panes and working
directories. Panes running Claude Code come back as `claude --resume <uuid>`
under Rex's built-in resume rule. A flag the rule does not trust, such as
`--dangerously-skip-permissions`, is not carried into the resumed command. See
`rex config check` and the
[resume rules](https://www.superlogical.com/rex/docs/customize/resume-rules).
Other panes come back as a shell in the same directory.

### Bumping Rex

```sh
curl -fsSL https://blob.superlogical.com/api/releases/rex/stable
```

Copy `version`, `commit` and the `linux`/`amd64` `.tar.gz` artifact's
`sha256` into the Dockerfile's `REX_*` ARGs. The build checks the sha256 and
that `rex version` matches. `rex version` also prints the API revisions the
server accepts (1.0.1: "revision 31 (supports 0 to 31)"). The Mac and iOS apps
update themselves, so bump the server when an app starts warning about it.

## Journal surface

`https://trading.zachd.duckdns.org` — a read-only web view of the trading
agent's journal (`journal/` in this chart, baked to `/opt/journal-viewer`,
served by one bun container).

The trading agent was retired on 2026-12-08 (its gateway schedules are gone
and `trading/CLAUDE.md` now opens with a do-not-trade notice). Nothing writes
to the journal any more; the viewer stays up as the record of what it did.
While it ran, routine runs were silent and the only scheduled message was
Friday's weekly report, so this was where the detail went.

- **Front page**: the last `journal.recent` runs (8 = a market day of hourly
  runs plus yesterday's tail), newest first, each collapsible, the latest one
  open. Nav has `positions.md`, `benchmark.md`, the mandate (`CLAUDE.md`), the
  commit log, and each month's journal file.
- **No copy, no cache.** It reads `journal.dir` — the agent's own working copy
  on the shared `$HOME` PVC — on every request. The agent commits and pushes
  each run, so the checkout is the freshest thing that exists; anything
  mirrored from git would only ever be staler. `cache-control: no-store` for
  the same reason: a cached page can be wrong about a position that just moved.
- **`/log`** shells out to `git log` over that checkout. One commit per run, so
  it is also the quickest answer to "did the 11:45 run actually happen?" — the
  push is the agent's dead-man's-switch heartbeat.
- **Read-only in the strong sense**: GET (and HEAD) only, no writes, no shell
  but `git log`, read-only rootfs, and every `/f/<path>` resolved with
  `realpath` back inside `journal.dir` — so `..`, an absolute path and a
  symlink out of the checkout all fail the same way. It will serve any `.md`
  under that directory; the nav is a menu, not the boundary.
- **DuckDNS only — no Cloudflare host, deliberately.** This is a live view of a
  brokerage account's positions and cash. `infra/duckdns` is in `mode:
  tailnet`, so the host resolves to a 100.x address (no DNS record to add —
  the wildcard already answers), and Authelia's forward-auth is the second
  gate. Same two-gate reasoning as the `/term` host; see `ingress.cloudflareHosts`.
- Turn it off with `journal.enabled: false` (drops the container, the service
  port, the ingress host and the netpol rule).

Point it at a different repo by setting `journal.dir` — nothing in the viewer
is specific to trading beyond the defaults (a `journal/` directory of month
files with one `##` heading per entry is what the front page splits on).

## Messaging surface

Signal (primary) and WhatsApp (optional) drive headless `claude -p` runs in
the pod's `$HOME`. Why headless is right *here* when it was wrong for
CloudCLI: this is the degraded-network fallback, not the primary surface —
`/term` and Happy keep the full harness, and the one interactive feature that
matters on a phone (permission prompts) is preserved by relaying it over chat.

```
you (Signal app) ──Signal servers──▶ signal-cli daemon ──unix socket──▶ ┐
you (WhatsApp)  ──WA servers──────▶ Baileys (in-process) ─────────────▶ messaging-gateway
                                                                        │ spawns per message
                                                          claude -p --resume <session>
                                                                        │ --permission-prompt-tool
                                                          approve-mcp ──unix socket──▶ gateway ──▶ "reply 1/2/3"
```

Everything is outbound (Baileys websocket, signal-cli to Signal's servers):
no new ingress, no netpol change, nothing new behind or around Authelia. Auth is
two things and both matter: the **sender allowlist** (ACIs and session JIDs
only — a phone number cannot admit anyone) says whose account may drive this
shell, and the **TOTP session unlock** says whether that account's owner is
holding the phone right now. Anyone past both holds a shell on the cluster, so
it is your identifiers only, set in values.local.yaml (vault item
`dev-agent-workspace`). See "Who the gateway believes you are".

The gateway app lives in-repo at `gateway/` and is baked into the image at
`/opt/messaging-gateway` (small, single-consumer — same documented exception
as `web/apartment-watch` and `minecraft/claude-bridge`).

### One-time pairing

The spare number serves both networks. Register **before** flipping
`messaging.enabled` (the signal-cli daemon crash-loops accountless, and
registration needs the storage lock the daemon would hold):

```sh
# Signal — from /term (same image, same $HOME the daemon will use):
signal-cli -a +1<botnumber> register            # or `register --voice` for a voice call
signal-cli -a +1<botnumber> verify <sms-code>
# CAPTCHA required? Follow the URL signal-cli prints, then re-run register
# with the captcha token it produces.

# Then: add the messaging block to the vault item —
#   scripts/secrets.sh edit dev/agent-workspace
# (see values.local.yaml.example for the shape), flip messaging.enabled: true,
# ./upgrade.sh. There is no publish step any more: the pod resolves from
# 1Password itself, so the edit is live the moment it lands in the vault.

# WhatsApp (optional, after messaging.whatsapp.enabled: true) — pair by QR:
kubectl -n claude logs -f deploy/claude-workspace -c messaging-gateway
# scan the QR from the bot number's phone: WhatsApp → Linked Devices
```

Both registrations persist on the PVC (`~/.local/share/signal-cli`,
`~/.config/selfhosted/messaging-gateway/wa-auth/`) — pod restarts reconnect
without re-pairing.

### Chat commands

`!new` / `!clear` fresh session · `!resume [id]` continue the newest session for
the current cwd (this is the cross-surface handoff — start in tmux, `!resume`
from the plane) · `!cwd <repo|path>` switch repo (bare names resolve under
`~/code/`) · `!auto <30m|2h>` per-chat auto mode with an expiry (tools run
unprompted; questions and plans still ask — see the relay contract below).
Prefer the duration: bare `!auto on`
still works and is still open-ended, but what it grants is unprompted root in
a cluster-admin pod, and a standing grant outlives the reason it was given.
Expiry is checked at every use, not swept by a timer, and the lapse is
announced rather than just quietly prompting again ·
`!more` the rest of a reply that was cut short (the four-chunk cap keeps a
runaway answer off a metered link, but the remainder is now kept rather than
discarded, and paging chains) · `!use <name>` / `!sessions` several named
threads in one chat, since there is only one chat with the bot and switching
context used to destroy the old thread · `!plan [on|off]` per-chat plan mode (`--permission-mode plan` — claude
researches and proposes, never edits; bare `!plan` turns it on, and it clears
`!auto`, which is the opposite instruction) ·
`!agent claude|codex|gemini|muse` switch which coding agent this chat drives
(see [Other agents in chat](#other-agents-in-chat)) ·
`!model opus|sonnet|haiku|fable|<id>|default` — aliases are the ACTIVE agent's,
and anything unrecognised is passed through verbatim so a model newer than this
build still works · `!effort
low|medium|high|xhigh|max|default` ·
`!verbose quiet|low|normal|high|live|default` how often the live status message
redraws while a run is going (see below) ·
`!bash <cmd>` shell command in the chat's
cwd, no model in the loop · `!usage [days]` token totals ·
`!stop` SIGTERM the running claude (and any `!bash`) · `!status` · `!help`.

`!bash` is the escape hatch for cheap questions — `kubectl get pods`,
`git log --oneline -5` — where a whole claude run plus a permission round-trip
costs four messages and a minute to answer one line. Owner-only, 1:1 only (a
group reads every byte, and its members are not on the personal allowlist), runs
under `bash -lc` in the chat's `!cwd`, bounded by `messaging.bash.timeoutSeconds`
and `maxOutputChars`. It is not a widening of the trust boundary — the same chat
can already `!auto on` — so it is on by default; `messaging.bash.enabled: false`
makes the model the only path to the shell.

`!usage [days]` (default `messaging.usageDays`) sums the `usage` block of every
assistant message in `~/.claude/projects/**.jsonl`: the rolling 5h window (the
subscription's limit block), today, and the last N days split by model. It reads
the PVC, not the network — there is no `claude usage` subcommand, no supported
endpoint for the subscription counters, and the interactive `/usage` panel is a
TUI this headless surface can't reach. So it counts **every** claude run in this
pod (chat, tmux, Happy) and nothing you ran anywhere else.

Runs default to **Opus 5.5 at medium effort** (`messaging.model` /
`messaging.effort`); `!model` and `!effort` override per chat and persist in the
state file. `!clear` is `!new` under a name that reads right in a chat — it
drops the session pointer so the next message starts cold, and kills a live run
and its pending wake-up with it. (It has to: a parked child would otherwise be
handed the next message with the full old context, landing the clear one
message late — on the reply that needed that context.) The transcript itself
stays on the PVC under `~/.claude`, so `!resume <id>` can still reach it.

Long threads are kept resumable rather than left to die. A cold resume rebuilds
the thread into the context window, and once it no longer fits, that rebuild
comes back `Prompt is too long`, permanently. A live child never notices (its
in-context trimming isn't persisted), so the thread balloons for hours and dies
on the first message after its process exits. So the gateway sizes the thread
after every turn (`messaging.transcript`) and past `compactTokensK` queues a
quiet `/compact` turn, announced as `⚙ … compacting in the background`. If a
resume still comes back `Prompt is too long`, the run is retried once from a
fresh session instead of delivering a dead thread's error forever.

Two details that were wrong until v35, both of which made compaction useless on
exactly the threads that needed it. It triggered on transcript bytes, but
bytes-per-token runs **5x-37x** depending on how much tool output a thread
accumulated, so the old 1MB trigger meant anywhere from 27k to 200k tokens —
while threads here run to ~350k with a perfectly good resume. It now reads the
`usage` block the API returns on each assistant entry, which states the context
size instead of estimating it. And above a second byte threshold the old code
declared a thread *past* compacting and only warned from then on, so nothing
ever compacted twice: every compacted transcript on the PVC had one boundary at
~1.2MB with megabytes of tail behind it, one at 11.3MB. A thread over the line
is now always offered a compaction — if one genuinely no longer fits, the
request fails and nothing is lost by having asked. `backstopKB` remains as a
second trigger (3MB) for what tokens can't see: a cold rebuild can replay more
than the live child was last billed for. A compaction that doesn't shrink the
thread is called out, because `!clear` is then the move and the window for it is
still open.

Anything else is sent to claude. Replies are prefixed
`[repo · session · auto|plan?]` in a 1:1, chunked to ~1.9k (Signal) / ~2.9k
(WhatsApp) chars, max 4 chunks then truncated — bandwidth is the point.

While a run is going, three things say so, in increasing order of detail:

- Messages the gateway accepts are marked **read** on the sender's side, so a
  read receipt means "the bot has this", not "a packet arrived".
- Your message is **reacted to**: 👀 while it is the one being worked on, 🕒
  while it waits behind another run in the same chat, then ✅ or ❌.
  `messaging.reactions.*` turns this off or changes the emoji — it is the one
  part of this that shows up in a group whether the room asked or not.
- A message sent **while Claude is working** steers the turn in progress
  (`messaging.steerMidTurn`, since v54). It gets 👀 straight away rather than 🕒,
  and Claude reads it at its next tool call, the way typing into `/term`
  mid-turn does. One reply answers both messages, and both get the ✅. If it
  arrives after the turn's last tool call, it gets a reply of its own right
  after. Group chats, scheduled and maintenance turns, Codex and Gemini, and a
  message with others already queued ahead of it still wait in the queue. So
  does any message once `background.waitSeconds` is 0. A steered message the
  run never took in goes back to the head of the queue. `!stop` marks it ❌
  along with the turn.
- Reactions go the other way too: **answer a permission prompt by reacting to
  it** — 👍 allow, 👎 deny, 💯 allow all. Typing 1/2/3 is ambiguous once two
  prompts are open; a reaction names the message it answers. It needs the same
  credential as a `!` command, must be on the prompt itself, and an emoji
  outside that vocabulary does nothing — a reaction can never start a run or
  reach claude.
- **Attachments** work both ways (`messaging.attachments`). Photograph an
  error on a screen and send it: the media is saved under
  `~/.cache/messaging-gateway/inbox` (pruned to a week at startup — a cache,
  not an archive) and the run is told the paths, so claude reads it like any
  other file. Coming back, claude puts `[[send:/abs/path]]` alone on a line and
  the gateway strips the marker and delivers the file — a screenshot, a
  rendered chart, a diff too long to read as text. Signal takes it as `send --attachment`, with one wrinkle: the GraalVM native
  signal-cli build ships no ImageIO/AWT, and signal-cli reaches for them only
  when an attachment is typed as an image, to read its dimensions — so sending
  a photo by path fails with `Can't load library: awt`. The gateway retries
  those as an untyped data URI, which is identical bytes and still previews
  inline on the phone, just without dimensions attached. WhatsApp renders
  images inline and everything else as a document. Honoured in 1:1 chats only: the marker is parsed from text, and
  text is the one thing a room can steer.
- In a 1:1, a **status message** is sent when the run starts and edited in
  place as tool calls land (`Bash: helm upgrade …`, `Read src/router.ts`,
  `waiting for your approval`), collapsing to `✓ done · 14 tools · 1m42s` when
  the answer goes out. It is deliberately a separate message from the answer:
  the answer is chunked across up to four messages, so it has no single
  identity to edit, and WhatsApp refuses edits more than ~15 minutes after the
  original — a long run would lose the thread partway. It redraws on a free-
  running ticker rather than only when an event arrives, so the elapsed clock
  keeps counting through a single tool call that runs for a minute in silence;
  a tick that would render identical text is skipped. Two constraints shape the
  rest. Signal makes every revision its own message and only accepts an edit
  aimed at the newest one, so each edit chains off the timestamp the last one
  returned — re-aiming at the original lands a revision or two and is then
  ignored. And a message is capped at ten revisions
  (`MessageConstraintsUtil.MAX_EDIT_COUNT`), which is a budget, not a rate
  limit: nine progress edits with the tenth held back for the line the message
  ends on. That budget used to be stretched over the whole run by doubling the
  gap after every edit, which bought coverage by going stale — past the first
  minute you were reading a tool call from four minutes ago beside a clock that
  had stopped. So the gap is a real **cadence**, steady for as long as one
  message lasts, and set by **verbosity**: `!verbose quiet|low|normal|high|live`
  per chat (no status message at all / 3m / 1m / 15s / 5s), defaulting to
  `messaging.progress.verbosity` (`normal`). A minute is the default because
  this is a phone — the status says the run is alive and roughly where it is,
  and the 5s this used to run at spent Signal's whole budget in under a minute
  for a line nobody was watching that closely. `live` is that old behaviour if
  you want it. `messaging.progress.minEditSeconds` (3s) and `signalMinEditSeconds`
  (5s) are floors under whatever verbosity asks for, not cadences: WhatsApp is
  an unofficial client and does not get a fast tick regardless.
  When the ninth edit is spent the status **rolls onto a new message**: the old
  one is retired to `⏺ continued below`, a fresh one starts with a fresh
  ten-revision budget, and the elapsed clock and tool count carry over. Each
  successive message runs at twice the cadence of the last, so
  `messaging.progress.maxMessages` (6) at the one-minute default is several
  hours — nine minutes of step-by-step detail, coarsening as the run goes, in
  six messages rather than eighty. WhatsApp targets the original key throughout,
  which is what that surface expects. Groups get no status message — the room
  did not ask to watch, and a group run only has `WebFetch`/`WebSearch` to show.
  Answering a question or a plan rolls the status the same way, under your
  reply and labelled `⏺ answered — continuing below`; otherwise the work your
  answer just bought happens against a status that is both out of revisions and
  scrolled off the screen.

### Other agents in chat

`!agent codex|gemini|muse|claude` switches which agent the chat drives. Each
keeps **its own thread**, so `!agent codex`, a conversation, `!agent claude`
lands back in the claude conversation you left rather than a fresh one — and
`!use`/`!sessions` operate on the active agent's threads. A run belonging to the
old agent is stopped on the switch rather than orphaned: its replies would
arrive in a chat that has moved on.

Opt in per instance with `messaging.agents.enabled` (empty by default). Each one
needs its own PVC login first — see [Other agents](#other-agents).

**How they are driven, and why.** Not each CLI's own headless mode
(`codex exec --json`, `muse exec --json`) but **ACP**, the Agent Client Protocol,
over stdio. The reason is permissions: ACP is the only one of the available
protocols with a `session/request_permission` in it, and that is what lets every
agent reach the same `reply 1/2/3` prompt claude has always used. A
`codex exec` can only be run pre-approved, and a pre-approved agent on a
cluster-admin pod is not a thing to hand a phone.

Only gemini speaks ACP itself (`gemini --acp`). codex goes through
`@agentclientprotocol/codex-acp`, muse through the `muse-acp` binary — both of
which still drive the real CLI, so the subscription login is still the
credential and there is no API key anywhere in this chart.

**What they cannot do.** These say so rather than accepting the command and
dropping it on the floor, which is the failure worth avoiding — a `!plan on`
that reports success and then lets the agent edit files is worse than a refusal:

| | Why |
|---|---|
| `!plan` | `--permission-mode plan` is a Claude Code flag; ACP has no equivalent |
| `!usage` | counts tokens from `~/.claude/projects` transcripts, which only claude writes |
| `ScheduleWakeup` | the model cannot arm one. **Gateway schedules still fire** — those timers live on this side of the process boundary |
| background tasks | no parked runs, so no second reply when a long job lands; a turn ends when it ends |
| `!resume` with no id | there is no transcript layout to search, so it asks for an id |
| project MCP servers | `~/.claude.json` project scope is claude's |

The harness system prompt still applies: with no `--append-system-prompt` to put
it in, the gateway prepends it to the first message of a new session.

**`!model` and `!effort` do work** — through ACP **session config options**, the
standard mechanism that replaced the unstable `session/set_model`. On
`session/new` (and `session/load`) an agent may publish a list of options; the
gateway selects against the `model` and `thought_level` categories at session
start, with the same precedence claude uses — a schedule's pin beats the chat's
`!model` beats `messaging.agents.*Model`.

Model availability depends on the installed client as well as the account.
The v36 image updates Codex to 0.163.0 and codex-acp to 2.2.2; both advertise
`gpt-6.1-sol` for the workspace login. Codex still defaults to Astra; select
`!model gpt-6.1-sol` to use Sol 6.1. Claude shortcuts now select Opus/Sonnet/
Haiku 5.5 and Fable 5.1, and bare `!model` displays those shortcuts immediately.
Explicit Claude IDs remain accepted, including older models.

Happy iOS can still show an old bundled menu on its latest App Store release.
Updating the CLI alone does not refresh that list. With
`happy.modelCatalog.enabled`, a minute-by-minute CronJob publishes model choices
in encrypted session metadata, which the **in-session** picker prefers over
its bundled list. It adds Opus 5.5 and Sol 6.1 without changing the selected
model or launching an agent turn. The initial **New Session** screen still
uses the app's own catalog: open the session, wait up to a minute, then select
the desired model before sending work.

Edit `~/.happy/claude-models.json` and `~/.happy/codex-models.json` to customize
the choices. Each file has `{"version":1,"models":[{"id":"model-id","name":"Display name"}]}`.
If an override is absent, the job uses the examples in `happy-models/`.
The refresher preserves other agent-provided choices and any saved selection.
For a manual refresh, run
`HAPPY_SERVER_URL=https://happy.zachd.duckdns.org node ~/.happy/refresh-claude-models.cjs`.
The script also accepts `--dry-run` (read-only counts).

Only this machine's locally recorded Claude/Codex sessions are eligible:
Happy keeps their encryption keys in `~/.happy/sessions.json`. Old sessions
whose local keys have expired cannot be refreshed; start/resume one through
Happy so the daemon records its key. New sessions are refreshed automatically.
Credentials, keys, and decrypted metadata remain in memory; only counts are
logged. Updates use metadata version checks and an encrypted read-back, and
never change session liveness or send messages. Protocol compatibility is
checked against Happy 1.2.5; review the refresher when bumping that pin.
The CronJob mounts home read-only, without `fsGroup`, and stays on the
workspace node so it can share the RWO volume without changing permissions.

Because the agent publishes its own catalogue, bare `!model` lists **its real
models** rather than anything hardcoded here, and a name it does not offer is
refused in chat naming what is available. A value it accepts but then rejects
fails the run loudly rather than quietly answering on some other model.

An agent that advertises no model option gets an honest refusal instead. Two
wrinkles worth knowing, both found by probing the real adapters:

- muse advertises `model` with an **empty list** until `muse login` has
  refreshed its catalogue from the host. Empty means "not known yet", not
  "nothing is valid", so the value is still attempted.
- The option's identifier field is `id` on the wire, though the published spec
  calls it `configId`. Both are read.

This is worth stating plainly because the first version of this got it wrong:
`!model` wrote the value to state, replied `✓ … applies to the next message`,
and **nothing ever read it back**. `AgentSupports` now carries a `model` flag
alongside the rest so the router has something to check.

**Allowlist and groups.** claude gets `messaging.allowedTools` as a CLI flag, so
a read-only tool never reaches the relay. ACP has no such flag, so the gateway
applies the list itself — which means **bare tool names only**. A pattern entry
like `Bash(git status:*)` deliberately does *not* pre-approve `Bash`, because
treating it as a match would turn "git status is fine" into a standing grant for
`Bash(rm -rf /)`. Pattern entries prompt instead. Groups are unaffected: their
ceiling has no patterns in it.

### Schedules

`messaging.schedules` (values.yaml) is a list of cron entries the **gateway**
fires as headless runs — the durable way to run a recurring agent, and the
successor to asking the model to keep a ScheduleWakeup chain alive. The
difference is who owns the next occurrence: a wake-up chain dies the first
time a run errors or forgets to re-arm (which is how the Robinhood trading
agent sat dead in a tmux session for three weeks), while a cron entry is
config — every boot re-arms it, and `!status` lists what is armed and when it
next fires.

Each entry names a five-field cron (evaluated in its `timezone`), a `cwd`,
a named `session` slot, and a `prompt`; optional `model`/`effort` override
the chat defaults, and `fresh: true` starts a new session per firing (the
files in the cwd are then the agent's durable memory — its CLAUDE.md should
say so). Firings are **pinned**: they resume their own slot and write their
session ids back to it, never the thread the chat's `!use`/`!cwd` currently
point at, and a ScheduleWakeup armed by a pinned run inherits the pin, so an
intraday "check back in an hour" lands in the schedule's thread too. Replies
go to the surface owner's 1:1 (the first allowed sender) with the usual
banner — but only when the run asks for it: since v28 a firing's final text
is delivered **only if it contains `[[notify]]` on a line of its own**, which
is stripped before sending. Silence is the default and speaking is the opt-in,
because the instruction alone did not hold — told in the preamble, its schedule
prompt and its own CLAUDE.md to end quiet runs with no text, the trading agent
still signed off every hourly run with "nothing that needs you", and on a phone
that is indistinguishable from an alert. Unmarked text is dropped and logged
(`schedule <name>: held back N chars`); a run that errored or was killed still
speaks unmarked, since a failure that goes quiet is the worse bug. A schedule
whose prompt has a *must-send* case (the Friday weekly) has to name the marker.

Firings run in a **lane** of the owner's chat (`signal:<owner>#<session>`),
not in the chat itself. The queue, the live process, wake-ups, pending prompts
and chat state all key on that, so the owner using the chat mid-run cannot
reach the scheduled agent: `!stop` and `!clear` act on the chat's own thread,
a typed message queues for (or hands off to) the chat's own run, and the
chat's `!plan`/`!auto` no longer leak into scheduled runs. Only the transport
strips the suffix, so replies and prompts still arrive in the same 1:1. A lane
run's tool prompts are tagged `[<lane>]` and answered as usual (a reaction on
the prompt is unambiguous; a bare 1/2/3 goes to the chat's own prompt first);
questions and plans are denied outright in a lane, since they take free text
and would swallow the next ordinary message. `!status` shows a busy lane and
`!stop <lane>` is the one way to kill its run — the schedule stays armed.

Occurrences missed while
the pod is down are skipped, not caught up: these are cadences, not promises,
and a market-open run fired at 11pm because the pod was rescheduled is worse
than no run.

Pinned 1:1 runs (all 1:1 runs, in fact) also get the MCP servers registered
for their cwd at **project scope** in `~/.claude.json` — `claude mcp add`
from the directory is the registration, and stored MCP OAuth credentials
match by server name + URL, so an HTTP OAuth server (the trading agent's
brokerage MCP) authenticates identically headless. `--strict-mcp-config`
still stands: project servers are merged in deliberately, the global block
stays interactive-only, and the `gw` approval relay always wins its name.

**Tracked shell jobs.** Long builds, migrations and test suites use
`mcp__gw__job_start` (with the same shell approval policy as Bash). A detached
worker owns the command, independently of the Claude process. `!jobs` lists
recent jobs; `!job <id>` shows status and the log tail; `!job <id> cancel`
requests cancellation of the command's process group. IDs can be abbreviated
when unique. `!stop` stops the conversation, not these jobs.

Job specifications, statuses, output and delivery receipts live under
`$GW_STATE_DIR/jobs/<id>/` on the PVC. Logs are capped at 10 MiB per job, with
eight active jobs allowed per chat. Completed records are retained for manual
inspection; they are not automatically pruned. A worker survives the launching
conversation or gateway *process* exiting, but **not a container/pod restart**.
The next gateway reconciles missing workers as interrupted using boot ID and
process start time, rather than trusting reusable PIDs. Commands are never
automatically replayed. Jobs may name a checkpoint file that their command
maintains with progress and safe resume instructions.

Completion first sends a job receipt, then queues a model turn against the
exact originating Claude transcript. Switching chat sessions does not redirect
it or change the selected session. Delivery is at-least-once: failed sends or
turns remain pending, and a crash after send but before acknowledgment may
repeat the same job ID. The job itself is not rerun. Review logs/checkpoints
before asking to resume interrupted work. Model handling gets three attempts
with backoff; after that the pending outcome remains available and
`!job <id> report` explicitly retries the report without rerunning the command.
These MCP tools currently belong to
the Claude backend; ACP backends retain their foreground-only contract.

**CLI-managed background tasks.** Subagents still depend on the parent CLI.
`!tasks` shows active tasks and recent outcomes with stable short aliases,
elapsed time, tool usage and progress. `!tasks all` includes older history;
`!task @alias` shows session IDs, output paths and details. Add `cancel` or
`resume` to ask the originating conversation to stop or recover that task.
The harness can inspect the same records with `task_list` and `task_read`.
Interrupted records survive a restart. The harness asks agents to save checkpoints
and transcript/agent IDs; recovery uses those checkpoints rather than restoring an agent's in-memory state. Claude Code wakes *itself*
when one reports back. It can only do that while its process is still up, and
`claude -p <prompt>` closes stdin, which the CLI reads as "that was the whole
conversation": it tore the run down at end of turn and killed the task with it
(`status: "killed"`). So the gateway feeds the prompt over `--input-format
stream-json` instead and holds the run open. What a chat sees is a reply now
(`Started the build`), a receipt saying what is still outstanding
(`✓ done · 3 tools · 12s · ⏳ helm upgrade`), and a **second reply** when the
work lands — where before it sat on "I'll report back" until someone sent
another message to nudge it. `!status` says `parked on …` in the meantime, and a
message sent while a run is parked is handed straight to it rather than queued
behind the wait, so the chat stays answerable. `messaging.background.waitSeconds`
(1800) bounds one park, or `agentWaitSeconds` (14400) while a subagent or
workflow is among the outstanding tasks, and `messaging.background.maxTurns`
(10, or `agentMaxTurns` 50 with an agent outstanding) bounds the chain of
wake-ups since the user last spoke; whatever is still
outstanding when either runs out dies with the
process, and the chat is told so rather than left waiting. Set `waitSeconds: 0`
to go back to the first answer ending the run.

A chat has **one claude at a time**. Starting a run for a chat that still has
one registered stops the old one first, and a CLI still up
`messaging.background.exitGraceSeconds` (60) after its input ended is stopped.
Two CLIs resuming one session append to the same transcript and act on the same
wake-ups: on 2026-10-19 both copies of a chat merged the same branch and pushed.
Prompts carry UUIDs and use `--replay-user-messages` acknowledgments. A stale
result emitted during resume cannot answer a prompt the CLI has not consumed,
close its input, or start the shutdown timer. A continuation interrupted after
an earlier successful reply is reported as interrupted, rather than returning
the cached success.

A run has **no wall-clock timeout**. The old 30-minute cap killed exactly the
runs that were working — a long build, a migration, a research sweep, or one
parked on an approval — and threw away the answer they had already earned.
`!stop` ends one on demand, a redeploy ends them all, and
`messaging.claudeTimeoutSeconds` restores a ceiling if you want one.

The run itself is driven off `claude -p --output-format stream-json`, which is
also where the session id now comes from: it is written to the state file the
moment the run starts rather than when it finishes, which is what makes an
interrupted run recoverable (below).

Every run carries an appended system prompt (`--append-system-prompt`, so Claude
Code's own prompt still teaches it its tools) explaining the harness: the far
end is a phone, Markdown is not rendered so asterisks and backticks arrive
literally, and replies should lead with the answer and stay short. Override with
`messaging.systemPrompt`.

The bot's Signal profile is set with `signal-cli updateProfile --given-name …`
(or the daemon's `updateProfile` JSON-RPC while it holds the account lock).
Without it the account shows as **Unknown** in everyone's client.

### Restarts

This pod can redeploy itself (`build.sh && ./upgrade.sh` from `!bash` or an
`!auto on` chat), and `strategy: Recreate` means the old pod is gone before the
new image is pulled. Any run in flight simply stops. So the gateway says so at
both ends:

- On `SIGTERM`, every chat with a run going gets `⏳ gateway restarting — back
  shortly` and its status message is overwritten with the same. Strictly
  time-boxed (`messaging.restartNotice.shutdownGraceSeconds`) — the pod's
  termination grace period is the real ceiling and being killed mid-send is a
  normal outcome here, not something to handle.
- On boot, once each transport connects, `messaging.autoResume.enabled`
  (default true) resumes interrupted conversations against their original
  backend, working directory and transcript, including parked background work.
  The recovery prompt checks files, task status and checkpoints before continuing;
  it does not blindly rerun commands. Explicit `!stop` and `!clear` cancel recovery.
  Groups are excluded. Default limits are three recovery attempts and 24 hours
  (`maxAttempts`, `maxAgeHours`); beyond those, resume manually.
- Restart notices remain independently controlled by `messaging.restartNotice`.
  Recent chats get a boot notice, and recovering chats are told they are resuming.
  Notice deduplication never suppresses recovery. Disabling auto-resume retains
  the manual “continue” behavior.

Recovery needs the PVC state and native transcripts. A container restart still
kills its shell workers; the resumed conversation inspects their interrupted job
records before deciding what work remains.

### Group chats

Off by default (`messaging.groups.enabled`), and the default is a statement:
**the allowlist decides who may drive this shell, not who reads the output.**
In a group, every member sees whatever claude prints. So a group run is a
different thing from a 1:1 run:

- **The room is the credential.** A group is authorised by ID
  (`signal.allowedGroups` / `whatsapp.allowedGroups`), and then *every member*
  may address the bot — the personal `allowedSenders` list is not consulted.
  This is the point: a shared room is useful only if the people in it can use
  it. Membership of a listed room does **not** grant a 1:1 conversation; a DM
  from someone not on `allowedSenders` is still dropped.
  With no groups listed the feature does nothing — it fails closed.
- **`!` commands stay owner-only, everywhere.** A room grant is permission to
  ask the bot things, not to repoint its cwd, switch its model, or wipe its
  session — which in a shared room would be everyone's settings changed by one
  person. Non-owner commands are ignored and logged.
- **Un-allowlisted rooms are dropped, not buffered.** Anyone can add this number
  to a group; holding context for rooms that will never get an answer is memory
  spent on strangers' conversations.

- **Mention-gated** (`groups.requireMention`) — the bot answers only when
  actually tagged: a real @-mention, or a reply to one of its own messages.
  Structured address only. Matching the bot's *name* in the message text was
  tried and removed — "claude" comes up in ordinary group conversation, and the
  bot answering that is the exact failure this gate exists to prevent.
  ⚠️ Signal mentions carry the sender's **ACI**, not the number, and signal-cli
  does not expose the account's own ACI over JSON-RPC (`listAccounts` returns
  the number only). The gateway reads it from
  `~/.local/share/signal-cli/data/accounts.json` at startup — if that lookup
  fails it logs `could not resolve own ACI` and **no @-mention will ever match**.
- **A hard tool ceiling** (`groups.allowedTools`, default `WebFetch
  WebSearch`) — no filesystem, no shell, no cluster. Anything outside the list
  is **denied outright, not prompted**: the room would see the prompt, only one
  member could answer it, and a "3 = allow all" from that member would quietly
  widen what everyone else can reach for the rest of the session.
- **The whole room is context** — every message is buffered and handed to the
  next run, not just the allowlisted sender's. "What did we decide?" is
  unanswerable otherwise. In memory only, newest `groups.contextLines`.
- **Rate-limited** (`groups.rateLimit` per `groups.rateWindowMinutes`) — this
  is a personal Claude subscription, and a group is the one surface where other
  people can spend it.
- **No banner** — group replies skip the `[repo · session · auto?]` prefix.
  That's workspace bookkeeping and means nothing to the rest of the room.

Auto mode is never available in a group, regardless of `!auto`.

### Who the gateway believes you are

Two questions, answered separately, because the allowlist can only answer the
first one:

**1. Is this the owner's account?** The allowlist — and only identifiers that
carry cryptographic weight are matched against it (`gateway/src/identity.ts`):

- **Signal: the ACI (UUID), never the number.** The ACI is what the
  sealed-sender certificate is issued for and what the session is established
  with. A phone number is recyclable by the carrier, moveable by SIM swap, and
  re-registerable on Signal by whoever holds it next. Matching admits on *any*
  identifier, so listing both made the number the real gate — in front of a
  cluster-admin shell. `sourceNumber` is still used for addressing replies and
  logs; it just cannot let anyone in.
- **WhatsApp: the JID the session is with** (`remoteJid` in a DM, `participant`
  in a group). The `senderPn` / `remoteJidAlt` / `participantAlt` siblings are
  *not* matched, though they used to be: those are WhatsApp's claim about which
  other identity belongs to the same person, not something the sender proves. A
  mis-mapped LID→number pair would otherwise admit an arbitrary account. If a
  client migrates to LIDs the gateway logs `sender not allowlisted (ids: …)` —
  list the id it prints.

**2. Is the owner actually holding the phone?** The TOTP session unlock
(`messaging.unlock`), which a stolen phone, a linked device, or a recycled
number all fail. Off unless `messaging.unlock.totpSecret` is set — an
unprovisioned deploy behaves exactly as before rather than locking you out.

- **1:1 chats only.** A group has no filesystem, no shell and no `!` commands,
  and the *room* is its credential; there is no one phone to type a code on.
- **A chat locks** after `idleHours` of silence (default 12, the window slides
  on every message), at `maxHours` since the unlock regardless (24), and on
  **every pod restart** — the state is in memory deliberately.
- **Unlocking is one message:** the six digits, nothing else. The reply says
  `🔓 unlocked`, which doubles as the alert for an unlock that wasn't you —
  answer it with `!lock`.
- **`!bash` and `!auto` need a code from the last `freshSeconds`** (300)
  regardless of the window. A session open since this morning is permission to
  talk; handing over a shell with no model in the loop is a separate question.
  `!auto off` is exempt — turning a grant off is never worth gating. Send the
  code into an already-open chat to re-stamp freshness.
- **Codes are single-use** (a replayed code is refused inside its own window)
  and wrong ones cost a `lockoutMinutes` cooldown after `maxAttempts`.
- Why gate reads at all: the read-only baseline is `Read`/`Grep` over `~/code`
  in a pod that can reach 1Password. That is enough to exfiltrate every secret
  in the fleet, so the gate is on the session, not on writes.

The seed is generated locally (`openssl rand -base32 20 | tr -d '='`), stored
in `values.local.yaml`, and enrolled by hand:
`otpauth://totp/claude-gateway?secret=<SECRET>&issuer=selfhosted`. Any
authenticator computes codes offline from the seed and the clock — nothing is
sent anywhere, which is the point on a surface reached over airline wifi.

### Permission relay contract

Without auto mode, claude runs with a read-only `--allowedTools` baseline
(`messaging.allowedTools`); any other tool triggers
`--permission-prompt-tool mcp__gw__approve` → the `gateway/src/approve-mcp.ts`
stdio MCP server → the gateway's approvals socket → a chat message. Reply
`1` allow once, `2` deny, `3` allow that tool for the rest of the session
(in-memory; resets with the pod, which is the safe direction). No reply for
`messaging.approvalTimeoutSeconds` (default 30m) denies — long, because most of
what arrives here is claude asking a question or proposing a plan, and five
minutes denied those while you were still walking back to the phone.

**AskUserQuestion and ExitPlanMode arrive on this same socket but are not
permission requests** — they're claude talking to you, and the generic prompt
rendered them as truncated JSON with no way to answer:

- A question is sent as its options, numbered. Reply with a number (or `1,3`
  when it's multi-select), or type your own words for the "Other" branch. The
  answer goes back as the tool's `answers` field, keyed by question text; that
  field is the whole mechanism, and a bare "allow" without it is why an
  approved question used to come back as "user did not answer". Multiple
  questions are asked one at a time.
- A plan is sent as the plan text itself, de-marked for a surface that renders
  no markdown. `1` approves — and **clears `!plan` for the chat**, since
  approving a plan means "go do it" and leaving plan mode on sends the next
  message straight back into planning. Anything else keeps planning, with what
  you typed handed to claude as the reason.
- Neither offers `3 allow all`, and neither is eligible for it — and neither is
  eligible for auto mode either. **Auto mode keeps the relay wired** rather than
  running `--permission-mode bypassPermissions`: a bypassed run never calls the
  prompt tool at all, so an AskUserQuestion came back allowed with no `answers`
  field and claude was told the user didn't answer. A question asked outside
  plan mode simply vanished. Under auto, `approvals.ts` allows ordinary tools
  itself without a trip to the phone — the same grant, with the conversation
  left in — while questions and plans still reach you. Read-only tools stay in
  `--allowedTools` so they never make the socket round trip.
- Answering is acknowledged. A question's answer is echoed back (`✓ answered:
  SQLite`) and plan feedback as `✎ still planning — taking: …`, because
  replanning is minutes of silence and an unacknowledged reply is
  indistinguishable from a lost one. The reply also gets the 👀 an ordinary
  message gets, and the run's status message hands over to a fresh one below
  the reply (see the status message, above) — by then the old one has spent its
  ten revisions sitting on the prompt, and it is scrolled out of sight anyway.

Two claude-CLI dependencies to re-verify on every image bump (the image
tracks `claude-code@latest` at build time):

- `--permission-prompt-tool` is accepted but **hidden from `--help`** as of
  2.1.224. If it's ever dropped, the fallback is a `PreToolUse` hook (via
  `--settings`) pointed at the same approvals socket.
- `--permission-mode plan` spelling. `bypassPermissions` is no longer used —
  auto mode goes through the relay so questions survive it.
- `AskUserQuestion` still arriving on the permission socket. That is what makes
  a question outside plan mode answerable at all; if it stops, the symptom is
  claude guessing instead of asking, not an error.

### Messaging gotchas

- **Baileys is pinned EXACTLY, never with a caret.** Upstream published
  `6.17.16` on 2025-03-04, *after* the 6.7.x line, so semver ranks it above the
  genuinely newer `6.7.24` (2026-07-29) and `^6.7.x` resolves **backwards** to a
  year-old client. WhatsApp refuses that client's stale protocol version at the
  handshake with a `405`, before pairing ever starts — the symptom is a
  reconnect loop that never prints a QR. The gateway also calls
  `fetchLatestBaileysVersion()` at connect, because the version baked into the
  library goes stale between releases and is refused the same way. Bump the pin
  deliberately; never restore the caret.
- **`SIGNAL_ALLOWED_SENDERS` takes ACIs (UUIDs) ONLY.** A phone number in that
  list is ignored, and the gateway says so at startup (`ignoring N non-ACI
  allowlist entries`); an allowlist with no ACI in it drops every message. Find
  the UUID in the daemon log: `kubectl -n claude logs deploy/claude-workspace -c
  signal-cli` prints `Envelope from: "Name" <uuid>`. The ACI is stable — it
  survives number changes, re-links, and reinstalls; only deleting the account
  and re-registering mints a new one. See "Who the gateway believes you are".
- **Baileys 7 (v70) means re-pairing, and maybe a LID in the allowlist.** 6.x
  auth folders are not documented as carrying over, so the upgrade moved
  `wa-auth/` aside (`wa-auth.6x-<date>`) and re-paired by QR. 7.x treats the
  LID (`<id>@lid`) as the canonical identity, so a DM can arrive from your LID
  rather than your phone JID. The gateway still authenticates only the
  session's own JID (`remoteJid` / `participant`, never the `*Alt` aliases),
  so if your messages are skipped with `sender not allowlisted (ids: …)`, add
  the id that log line prints to `WA_ALLOWED_SENDERS`. 7.x also stops sending
  the per-message `ack` stanzas WhatsApp has banned accounts for.
- **Baileys ban risk**: unofficial WhatsApp client; Meta bans
  automation-smelling numbers. Dedicated number, low volume, default-off. A
  ban costs the number, not the account you actually use.
- **Never smoke-test the gateway with the default runtime dir.** `main.ts`
  unlinks `approve.sock` before binding it, so a second copy started in `/term`
  (or by a chat-driven claude run) deletes the socket the *live* gateway is
  listening on. The running server keeps the unlinked inode and notices nothing;
  every subsequent permission prompt dies with `gateway unreachable: connect
  ENOENT`, which strands the in-flight run read-only. It now refuses to start
  when the socket answers — pass `GW_RUNTIME_DIR=/tmp/gwtest GW_STATE_DIR=…
  GW_STDIN=true bun run src/main.ts` to test against a scratch path. The same
  applies to `bun test`, which binds a real socket to exercise the approval
  round trip; `tests/setup.ts` (preloaded via `bunfig.toml`) redirects both
  dirs to a temp path, so run the suite from `gateway/` with
  `bun test` / `bun run typecheck` and don't bypass that preload.
- **One surface per session at a time**: chat `!resume` of a session that
  tmux/Happy is actively driving interleaves jsonl writes. Hand off, don't
  share.
- **signal-cli staleness**: Signal's servers reject old clients — when
  receiving stops working after months of neglect, bump
  `SIGNAL_CLI_VERSION` in the Dockerfile and rebuild (pinned like ttyd,
  but it can't rot indefinitely).
- Turn the whole surface off with `messaging.enabled: false` (drops both
  containers and the Secret; pairing state stays on the PVC).

## Delegated instances

A second release of this chart, handed to someone who should reach exactly one
project.

`PROFILE=<name>` layers `values.<name>.yaml` over `values.yaml` and resolves
`values.<name>.local.yaml` from its own 1Password item rather than the main
one. It refuses to run against `RELEASE=claude-workspace`, because deploying a
delegated profile onto the main release would swap a cluster-admin workspace for
a scoped one — or, reversed, hand the scoped instance this release's name and
its cluster-admin binding.

**What actually enforces the boundary**, in descending order:

1. **Credentials that aren't there.** A delegated instance gets a fresh PVC: no
   1Password files, no GHCR PAT, no `gh` auth, one repo-scoped deploy key. Most
   of what this workspace can do, that one cannot, because the credential to do
   it with does not exist.
2. **RBAC.** `rbac.namespaceDeploy` renders a Role + RoleBinding scoped to one
   namespace instead of the cluster-admin binding — and pointedly grants **no
   verb in its own namespace**, so the instance cannot redeploy itself with a
   wider grant. Setting `clusterAdmin` and `namespaceDeploy` together fails the
   render. See `templates/rbac.yaml` for the verbs deliberately withheld
   (`jobs`, `pods/exec`, `serviceaccounts`, `rbac.*`) and why each one matters.
   Helm's Secret list can't be label-scoped, so the holder can read every Secret
   in the target namespace: **only ever point this at a namespace containing
   nothing but the release they own.**
3. **`managedSettings`**, `messaging.cwdRoots`, `messaging.auto.enabled: false`,
   `messaging.bash.enabled: false`, and a task-shaped `allowedTools`. Defence in
   depth. Deny rules are advisory against a determined model and `Bash()`
   patterns are prefix matches a compound command walks past — these stop
   accidents, not attacks.

`managedSettings` ships `/etc/claude-code/managed-settings.json` as a configMap
mount. It has to be there rather than on the PVC: a settings file under `$HOME`
is writable by the very agent it constrains, and a delegated instance has `Write`
in `allowedTools`. `readOnlyRootFilesystem` is what makes the mount unforgeable.

`cwdRoots` closes a real hole — `!cwd` used to accept any absolute path that
existed, so a scoped instance could walk to `/etc` or another repo. Empty (the
default, and what this release uses) preserves that old behaviour; set, `!cwd`
refuses anything outside, and the gateway refuses to start if `defaultCwd` is not
under one of the roots. `auto.enabled: false` is enforced in `state.ts`'s
`autoActive`, not just the router, so a chat that ran `!auto on` before the
switch flipped does not keep its bypass.

Setup is the same as this release's — register a **second** Signal number from
`term` before `messaging.enabled` is ever true, `kubectl exec` a one-time
`claude` login, pair WhatsApp from the gateway's QR — plus the repo clones the
instance is scoped to.

## Day-2 notes

- **Upgrading claude/happy**: bump the pin in `Dockerfile`, `./build.sh`,
  then `kubectl -n claude rollout restart deploy/claude-workspace` (static
  tag + `pullPolicy: Always`). Schedule around live claude sessions — a
  restart kills tmux. Keep the `happy` pin roughly in step with
  happy-server's `HAPPY_REF` (see that chart's README).
- **readOnlyRootFilesystem**: on by default; claude, happy, and tmux all
  write under `$HOME`/`/tmp` only.
  If a tool upgrade starts writing into its npm package dir, flip
  `security.readOnlyRootFilesystem: false` in
  values.local.yaml and note the version here.
- **happy daemon**: the daemon is what lets the Happy app spawn NEW sessions in
  any `~/code` directory, not just attach to ones started in tmux. It now runs
  as its own always-on `happy-daemon` container (`happy.daemon.enabled`,
  `happy daemon start-sync`), so it comes back with the pod — no manual
  `happy daemon start` after a restart. Notes:
  - Phone-spawned sessions are **children of the `happy-daemon` container**, not
    the `term` one; `kubectl -n claude logs deploy/claude-workspace -c
    happy-daemon` and the daemon's own logs under `~/.happy/logs/` are where
    they surface (start-sync writes little to stdout).
  - It shares `~/.happy` with the interactive `happy` in `/term`; the singleton
    lock (`~/.happy/daemon.state.json.lock`) keeps them from fighting, and
    interactive `happy` defers to the running daemon. This holds only while
    every container runs the same happy version (they share one image) — a
    mismatch makes them kill and replace each other.
  - **Automatic recovery** (`happy.autoResume.enabled`, default true): sessions
    observed in either `term` or `happy-daemon` reconnect after container restart,
    preserving both the Happy conversation ID and Claude/Codex transcript ID.
    Idle sessions reconnect without a prompt; working sessions receive a prompt
    to inspect progress and continue. Terminal sessions return as remote sessions;
    this does not recreate their tmux interface. Other Happy backends are not yet
    supported by this recovery path.
  - A heartbeat and per-container recovery ledger under
    `~/.happy/workspace-recovery` distinguish live sessions from historical entries.
    Explicitly stopped/archived sessions are not relaunched. Default limits are
    three consecutive attempts and 24 hours (`happy.autoResume.maxAttempts` and
    `maxAgeHours`). Existing encryption material stays in Happy's `sessions.json`.
    First upgrade can recover sessions listed by the old graceful-shutdown marker;
    an unclean restart before the hook was installed has no reliable live inventory.
  - **Mid-turn steering** (since v54): upstream Happy holds a phone message
    sent while Claude is working until the turn ends. The image patches the
    pinned 1.2.5 (`happy-steer/patch-happy-steer.py`) so the message goes in
    at once and Claude reads it at its next tool call, as typing in `/term`
    does. A message that changes permission mode or model, and a slash command
    (`/compact`, `/clear`), still wait for the turn to end. The session log
    shows each one as `[claudeRemote] steer: pushing mid-turn message`. To
    trial a change to it, run a patched copy of the package from scratch,
    started with the `happy-daemon` container's environment: a shell inside a
    Happy chat carries `HAPPY_RECONNECT_*`, and a `happy` launched from it
    attaches to that chat instead of opening a new one.
  - Recovery requires a **full workspace image rebuild**, not the gateway-only
    health image. The build patches a narrowly scoped callback in pinned Happy
    1.2.5 and fails if the expected version or hook changes. A supervisor runs in
    both containers; retries retain the original identity and never create a fresh
    conversation as a fallback.
  - Recovery fetches and decrypts current server metadata before launching.
    Happy's local `sessions.json` can contain only startup metadata, before a
    Codex thread ID exists; it is a credential cache, not an authoritative
    transcript inventory. Server-side archives are honored as well.
    Codex reconnect acknowledgments wait for `thread/resume` to succeed, and
    resume requests omit returned turn history (`excludeTurns`) to avoid large
    transcripts timing out. The transcript itself remains intact.
  - The old pre-hook restart marker proves only that sessions were live.
    Those sessions reconnect idle; only the newer hook's recorded busy state
    authorizes an automatic continuation prompt. Happy skips existing messages
    on reconnect, so messages sent while disconnected may need to be resent.
  - **Restart notices** (`happy.restartNotice.enabled`) remain separate. The
    ConfigMap preStop hook sends a best-effort deploy notice; the next boot reports
    automatic restoration, or manual `happy resume` instructions when recovery is
    disabled. Abrupt termination can skip this notice without disabling recovery.
  - Turn it off with `happy.daemon.enabled: false` (drops the container); the
    old manual `happy daemon start` from `/term` still works if you do.
- **Sleep guard** (since v55, `wait-guard/`): a PreToolUse hook on Bash
  refuses a foreground `sleep` of 30 s or more, or 10 s or more inside a
  while/until/for loop. The refusal names the native way to wait (background
  completion notices, `gh pr checks --watch`, `kubectl wait`, Monitor), and the
  rule itself is "Waiting" in `docs/code-tree-CLAUDE.md`. The hook ships in the
  image as `/etc/claude-code/managed-settings.d/50-sleep-guard.json`, so every
  Claude session in the pod loads it (term, Happy, the gateway's headless runs)
  and none can edit it. Claude Code merges that drop-in with any
  `managed-settings.json`. That is why `managedSettings` mounts its file with
  `subPath` instead of covering the whole directory, and rolls the pod on a
  change through a checksum annotation. Backgrounded commands, other tools, and
  sleeps whose length isn't a literal (`sleep "$n"`) pass. To retune it, edit
  `LONG`/`LOOP` in `sleep-guard.py` and rebuild.
- The chart holds no secrets at all, so `values.local.yaml` is just the
  ingress toggle. (The relay's master secret lives in `dev/happy-server`'s
  values.local.yaml, not here.)

The model-catalog CronJob has a 180-second total Job deadline (including pod
startup), with `concurrencyPolicy: Forbid`. A delayed run skips overlapping
minute ticks instead of being killed after 50 seconds. Its API request timeouts
and no-retry policy remain bounded; recurring failures still alert.

### Model-catalog image cache

`upgrade.sh` resolves the workspace tag's registry manifest digest during its
existing image preflight and stores it as `happy.modelCatalog.imageDigest` in
Helm release values. The catalog uses `repository@sha256:...` with `IfNotPresent`,
so its minute-by-minute runs reuse the cached image without generating registry
authentication challenges. The workspace Deployment keeps its mutable tag and
`Always` policy.

Run `upgrade.sh` after publishing a workspace image, including when reusing the
same tag: each upgrade resolves a fresh digest. Restarting only the workspace
pod does not update the catalog pin. Image garbage collection remains safe:
`IfNotPresent` pulls the pinned image again when it is absent from the node.
The enabled catalog makes the upgrade fail before Helm changes anything if the
registry does not return a valid digest. Disabled profiles need no pin. Direct
Helm callers can supply `--set-string happy.modelCatalog.imageDigest=sha256:...`;
leaving it empty preserves the tag's normal pull policy rather than caching a
potentially stale mutable tag.

Validation: `python3 -m unittest discover -s dev/agent-workspace/tests -v`.

### Provider IaC drift check

The `provider-drift` sidecar (`providerDrift` in values, script in
`provider-drift/provider-drift.sh`) runs `infra/provider-iac/drift.py --report` once a
day at `providerDrift.atUTC`. It lives in this pod because the encrypted OpenTofu
state, the pinned `tofu`, the 1Password credentials and `gh`'s login are all on the
home PVC. A CronJob elsewhere would need its own state copy, which the local
backend forbids. It plans from a `git archive` of `origin/main` in scratch, never
from the shared checkout, and never applies. To run it now:
`kubectl -n claude exec deploy/claude-workspace -c provider-drift -- bash
/etc/claude-workspace-provider-drift/provider-drift.sh --once`. Details are in
`infra/provider-iac/README.md`, "Drift check".

### Login expiry alerts

The access token in `~/.claude/.credentials.json` lapses every few hours and the
CLI exchanges the refresh token for a new one unattended. The refresh token is
the one that ends in a human: when it expires, `/term`, the Happy app, the
messaging gateway and every scheduled agent are signed out at the same moment,
and the only repair is the interactive login under
[First use](#first-use-all-from-the-phone-in-browser).

`tokenExpiry` watches that date. A CronJob (daily, `tokenExpiry.schedule`) reads
the credentials file from the home PVC read-only and publishes to the private
ntfy `alerts` topic once a run falls inside `tokenExpiry.warnDays` — so the
daily schedule *is* the reminder interval, and the check keeps no state to
reconcile. Priority rises on the last day and again once the token has expired.
A missing or unparseable credentials file reports the pod as signed out; a
credentials format without `refreshTokenExpiresAt` reports that the check has
gone blind rather than staying quiet about it.

It is a CronJob and not a container in the Deployment on purpose: `strategy:
Recreate` means a sidecar could not be upgraded without tearing down whatever
is live in `/term`. Job pods fall outside this chart's NetworkPolicy (which
selects the Deployment's pods), so they need no ntfy egress exception.

One out-of-band step, once per cluster and again after rotating ntfy's publisher
password:

```sh
python3 dev/agent-workspace/scripts/provision-ntfy-secret.py
```

That copies the write-only `alerts` password from `infra/ntfy`'s seed Secret
into `claude/claude-workspace-ntfy` without decoding it. It is not resolved from
this chart's vault item deliberately — the credential belongs to
`op://homelab/infra-ntfy`, and a second copy would drift on the next rotation.
Without the Secret the CronJob pods stay `CreateContainerConfigError`; the
workspace itself is unaffected.

Validation: `python3 -m unittest discover -s dev/agent-workspace/tests -v`, and
`kubectl -n claude create job --from=cronjob/claude-workspace-token-expiry
token-expiry-probe` for a live run (it publishes only inside the window; add
`--dry-run=client -o yaml` and raise `WARN_DAYS` to force a test notification).

### Messaging health metrics

The gateway exports aggregate enabled-transport connection state at private
port 9105 `/metrics`. Only Alloy is admitted to this port by NetworkPolicy;
no Service, public route, shell, account identifier or message data is exposed.
Signal reports the local signal-cli connection, not a successful upstream send.
WhatsApp reports live connection open/close events. Grafana alerts after five
minutes disconnected, with a separate missing-exporter check.

`messaging.image` allows a gateway-only image refresh while other containers
keep the workspace image. Build `Dockerfile.gateway-health` from this directory,
with `--build-arg BASE_IMAGE=<current workspace image>` when rebasing. The main
Dockerfile also includes these gateway sources. Clear the override when a future
full workspace image includes the changes. A normal Helm deployment still
recreates the shared workspace pod; perform it from outside the pod.
