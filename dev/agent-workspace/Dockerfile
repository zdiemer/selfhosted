# Workspace image: Claude Code CLI + happy CLI (mobile remote control, see
# dev/happy-server) + ttyd web terminal + tmux, on the same node base as
# minecraft/claude-bridge. One image serves every pod container (term,
# tailscaled, init) — they differ only in `command:`.

# ACP adapter for Muse Code (Muse speaks Meta's own MSP over `muse serve`, not
# ACP). Built from source rather than taken from the release tarballs, which are
# all -unknown-linux-gnu built on a newer CI: the published binary dies here with
# "GLIBC_2.39 not found", because bookworm has 2.36. Cheap to build — the crate's
# [dependencies] is EMPTY ("the shipped binary remains dependency-free"), so this
# stage compiles std-only Rust and pulls nothing from crates.io.
# The pinned tag is the trust anchor.
# renovate: datasource=github-releases depName=BrokkAi/muse-acp extractVersion=^v(?<version>.+)$
ARG MUSE_ACP_VERSION=0.29.0
# renovate: datasource=docker depName=rust
ARG RUST_VERSION=1.101.0
FROM rust:${RUST_VERSION}-slim-bookworm AS muse-acp-build
ARG MUSE_ACP_VERSION
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && git clone --depth 1 --branch "v${MUSE_ACP_VERSION}" \
        https://github.com/BrokkAi/muse-acp /src \
 && cargo build --locked --release --manifest-path /src/Cargo.toml

# Happy 1.2.5 includes happy-terminal, which requires Node >=24. Node 26 from
# v70: every native addon in the global tree is N-API (ABI-stable across majors).
# uv and ruff, copied as static binaries from Astral's own images. uv stays on
# the 0.13 line agents already use from ~/.local/bin; 0.14 changes the cache
# layout, so let Renovate propose that bump on its own.
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
FROM ghcr.io/astral-sh/ruff:0.17.8 AS ruff

FROM node:26-bookworm-slim

# ttyd isn't packaged in bookworm; ship the static release binary. Pinned so
# rebuilds are reproducible — bump deliberately (Renovate proposes, human merges).
# renovate: datasource=github-releases depName=tsl0922/ttyd
ARG TTYD_VERSION=1.7.7
# Cluster tooling, all pinned static binaries:
# kubectl tracks the cluster minor (v1.35.x) — bump after scripts/k3s/k3s-upgrade.sh.
# renovate: datasource=github-tags depName=kubernetes/kubernetes
ARG KUBECTL_VERSION=v1.35.12
# renovate: datasource=github-releases depName=helm/helm
ARG HELM_VERSION=v4.3.3
# tailscaled runs in-pod with userspace networking (no TUN, no root) so the
# scripts/k3s maintenance scripts can `tailscale ssh root@<node>`.
# renovate: datasource=github-releases depName=tailscale/tailscale extractVersion=^v(?<version>.+)$
ARG TAILSCALE_VERSION=1.106.7
# buildctl client only — builds run on the in-cluster buildkitd from
# infra/buildkit. MUST stay in lockstep with that chart's image tag.
# renovate: datasource=github-releases depName=moby/buildkit
ARG BUILDKIT_VERSION=v0.32.2
# sops for repos that keep secrets encrypted in-git (talaria's
# secrets.prod.yaml); age support is built in, no age binary needed.
# Key expected at ~/.age/keys.txt via SOPS_AGE_KEY_FILE (see README).
# renovate: datasource=github-releases depName=getsops/sops
ARG SOPS_VERSION=v3.13.3
# Tilt, so `tilt up` for talaria's talaria-dev environment runs here as well as
# on a laptop or a node. The Tiltfile builds with buildctl when there is no
# docker. The tarball is checksum-verified: bump TILT_SHA256 with the version,
# from the release's checksums.txt (tilt.<version>.linux.x86_64.tar.gz).
# renovate: datasource=github-releases depName=tilt-dev/tilt extractVersion=^v(?<version>.+)$
ARG TILT_VERSION=0.38.0
ARG TILT_SHA256=678bb3fbe9fe4ce6a62f67fd7c560cdc661b324a72e82cfd57e2e9b20ff03261
# Rex (Superlogical): server + CLI in one static binary. The `rex` sidecar runs
# `rex server run`, and the Mac/iOS/Windows Rex apps attach to it over Rex's
# built-in Tailscale node (README "Rex"). Upstream's install.sh adds an apt repo
# and wants systemd. Neither fits a read-only rootfs, so pin the release tarball
# like tilt. Download URLs are keyed by COMMIT, not version. To bump:
#   curl -fsSL https://blob.superlogical.com/api/releases/rex/stable
# and copy .version, .commit and the linux/amd64 .tar.gz artifact's .sha256.
ARG REX_VERSION=1.0.1
ARG REX_COMMIT=fd6318a2a8b1aeb29f554dc25d55aaaa8febbdb0
ARG REX_SHA256=5edbd023e837b88cc376b547ac0c8408091930ba61cb941e5b429da1e22a19ac
# GitHub CLI — create repos, open PRs, and push from the workspace (Claude
# scaffolds new app repos here). Auth is a one-time `gh auth login` persisted on
# the home PVC under ~/.config/gh (see README "Cluster powers"), same shape as
# the tailscale/docker/happy logins — no token is baked into the image.
# renovate: datasource=github-releases depName=cli/cli extractVersion=^v(?<version>.+)$
ARG GH_VERSION=2.108.0
# renovate: datasource=npm depName=bun
ARG BUN_VERSION=1.5.0
# 1Password CLI. The pod used to have no path to the vault at all — secrets
# arrived only in the cluster relay bundle, so an edit made HERE was stranded
# until the laptop published again. With op present, scripts/op-session.sh signs
# in unattended from ~/.config/selfhosted/op-password and `secrets.sh sync`
# works the same here as on the laptop. The relay stays as the bootstrap path.
ARG OP_VERSION=2.38.1
# signal-cli (GraalVM native build, no JRE) powers the messaging surface
# (gateway/ + the signal-cli pod container). Signal's servers reject stale
# clients, so bump this deliberately but don't let it rot — a too-old client
# stops receiving. Registration state lives on the PVC (~/.local/share/signal-cli).
#
# ⚠️ HELD AT 0.14.6: 0.14.7 added "Set width/height on outgoing image
# attachments" (AsamK/signal-cli#2093), which reads the image through
# javax.imageio — and the GraalVM NATIVE build ships no ImageIO/AWT at all.
# So on 0.14.7 every outgoing image dies with "Can't load library: awt
# (UnsatisfiedLinkError)", or "Could not initialize class javax.imageio.ImageIO"
# when the type is declared. Text and non-image attachments are unaffected,
# which is why this only showed up the first time a photo was sent.
# Before bumping, send yourself a photo from chat and confirm it arrives as an
# image rather than a "MacBinary archive" file card. The JVM distribution
# (signal-cli-<v>.tar.gz + a Java 21 runtime) is the other way out, and would
# even shrink the image ~200MB, but it replaces the daemon this surface talks
# over — not worth it to recover a dimensions field.
#
# The pin alone was not enough: 0.14.7 had already run once, and it migrates
# account.db to schema 30 (0.14.6 tops out at 28). A downgraded daemon then
# refuses to start — "Database has been updated by a newer signal-cli version",
# CrashLoopBackOff on the signal-cli container only. Fixed by rolling the
# schema marker back on the PVC:
#   sqlite3 ~/.local/share/signal-cli/data/<acct>.d/account.db \
#     'PRAGMA user_version = 28;'
# Safe here because migrations 29/30 are purely additive (sticker storage-sync
# columns + recipient.pni_signature_verified, all NOT NULL DEFAULT or nullable)
# and every 0.14.6 INSERT names its columns. So the DB now carries 0.14.7's
# columns while claiming 28 — going FORWARD again would re-run 29/30 and die on
# "duplicate column name". Set user_version back to 30 before any bump past
# 0.14.6, and back it up first: k8up snapshots this PVC, but the Signal
# registration is not re-creatable without a fresh SMS verify.
# renovate: datasource=github-releases depName=AsamK/signal-cli extractVersion=^v(?<version>.+)$
ARG SIGNAL_CLI_VERSION=0.14.11
# The other coding agents. Each is a real CLI with its own agent loop and tools,
# not a model id handed to claude — the messaging gateway drives them over ACP
# (Agent Client Protocol) and Happy has had `happy codex` / `happy gemini` /
# `happy acp` since 1.2.0. Auth for all three is a one-time interactive login
# persisted on the home PVC (~/.codex, ~/.gemini, ~/.muse), the same shape as
# the claude/gh/tailscale logins — no API key is baked in or passed as env.
#
# NOT agy (the Antigravity CLI) for Google: it stores its OAuth token only
# through the org.freedesktop.secrets D-Bus API with no plaintext fallback
# (google-antigravity/antigravity-cli#57), and there is no dbus or keyring
# daemon here — nor a way to share one across the pod's containers. gemini-cli
# writes ~/.gemini/oauth_creds.json, a plain file on the PVC, and is the only
# one of the three that speaks ACP itself (`gemini --acp`).
#
# The other two need an adapter, and each needed a different one — verified
# against v32 rather than assumed, which is the only reason this is right:
# `codex` has no acp subcommand (it has `app-server`, its own JSON-RPC), and
# `muse` has `serve`, which is Meta's MSP rather than ACP.
# renovate: datasource=npm depName=@openai/codex
ARG CODEX_VERSION=0.180.0
# ACP server for codex, from the agentclientprotocol org (the protocol's own).
# renovate: datasource=npm depName=@agentclientprotocol/codex-acp
ARG CODEX_ACP_VERSION=2.18.0
# renovate: datasource=npm depName=@google/gemini-cli
ARG GEMINI_CLI_VERSION=0.74.1
# Muse Code (Meta). Upstream only documents `curl https://dev.meta.ai/install.sh
# | bash`, which drops a SELF-UPDATING launcher in ~/.local/bin — useless under a
# read-only rootfs and unpinnable besides. But the channel endpoint
# (api.meta.ai/muse-code/channels/muse-stable) and the manifest it points at are
# both public and unauthenticated, and the manifest hands out a direct versioned
# artifact URL plus its sha256. So we pin the binary like every other tool here.
# To bump: curl the channel endpoint for the current version, then its
# manifest_url for the new artifacts.x86_linux.checksum.
# ⚠️ ~300MB — by far the largest thing in this image.
ARG MUSE_VERSION=1.3.0-R3057.1
ARG MUSE_SHA256=5187dfc9e5b460999acb5c2326b09190d307e3fe09127490eb5de39a8b200309
# muse-acp is built in the stage at the top of this file; MUSE_ACP_VERSION is
# declared there. Re-declared here only so the COPY below can name it.
ARG MUSE_ACP_VERSION

# git/openssh for repo work, tmux for session persistence, ripgrep/jq/less/
# procps/curl as the dev baseline claude expects, python3 for scripting, tini
# as PID 1 so SIGTERM cleanly reaps claude subprocesses.
#
# The second and third lines are what agents reached for and did not find,
# counted from session transcripts (2026-10 to 2026-12): requests 74 times,
# numpy 22, bc 54, shellcheck 12 (CI runs it), file/column 11, sqlite3/dig 6.
# Only general-purpose script libraries belong here. A repo's own dependencies
# go in that repo's uv environment (`uv run` / `uv sync`), never in this image.
#
# The fourth line is the v52 round from the same count: ffmpeg (video and
# audio), strings/objdump (binutils), ss/ip (iproute2) and ping, plus the
# design-side converters ImageMagick, rsvg-convert, pdftoppm/pdftotext and
# cwebp, for turning an SVG or a PDF into something an agent can look at.
# ping is copied over itself to drop its cap_net_raw file capability: under
# allowPrivilegeEscalation: false the kernel refuses to exec a binary carrying
# one ("Operation not permitted"). Without it, ping uses an unprivileged ICMP
# socket, which the pod's net.ipv4.ping_group_range sysctl allows.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        git openssh-client tmux curl ca-certificates \
        ripgrep jq less procps python3 python3-yaml tini unzip \
        python3-venv python3-requests python3-numpy python3-pil python3-jinja2 \
        bc file bsdextrautils sqlite3 bind9-dnsutils shellcheck \
        ffmpeg binutils iproute2 iputils-ping imagemagick librsvg2-bin poppler-utils webp \
 && rm -rf /var/lib/apt/lists/* \
 && cp /usr/bin/ping /usr/bin/ping.nocap && mv /usr/bin/ping.nocap /usr/bin/ping \
 && curl -fsSL -o /usr/local/bin/ttyd \
        "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.x86_64" \
 && chmod 0755 /usr/local/bin/ttyd

# Cluster tooling as static binaries (no apt sources, no systemd units): the pod
# runs as uid 1000 with a read-only rootfs, so everything must work from
# /usr/local/bin with state under $HOME or /tmp.
RUN curl -fsSL -o /usr/local/bin/kubectl \
        "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
 && chmod 0755 /usr/local/bin/kubectl \
 && curl -fsSL "https://get.helm.sh/helm-${HELM_VERSION}-linux-amd64.tar.gz" \
    | tar xz -C /usr/local/bin --strip-components=1 linux-amd64/helm \
 && curl -fsSL "https://github.com/moby/buildkit/releases/download/${BUILDKIT_VERSION}/buildkit-${BUILDKIT_VERSION}.linux-amd64.tar.gz" \
    | tar xz -C /usr/local/bin --strip-components=1 bin/buildctl \
 && curl -fsSL -o /usr/local/bin/sops \
        "https://github.com/getsops/sops/releases/download/${SOPS_VERSION}/sops-${SOPS_VERSION}.linux.amd64" \
 && chmod 0755 /usr/local/bin/sops \
 && curl -fsSL -o /tmp/op.zip \
        "https://cache.agilebits.com/dist/1P/op2/pkg/v${OP_VERSION}/op_linux_amd64_v${OP_VERSION}.zip" \
 && unzip -p /tmp/op.zip op > /usr/local/bin/op \
 && chmod 0755 /usr/local/bin/op \
 && rm -f /tmp/op.zip \
 && curl -fsSL "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.tar.gz" \
    | tar xz -C /usr/local/bin --strip-components=2 "gh_${GH_VERSION}_linux_amd64/bin/gh" \
 && curl -fsSL "https://github.com/AsamK/signal-cli/releases/download/v${SIGNAL_CLI_VERSION}/signal-cli-${SIGNAL_CLI_VERSION}-Linux-native.tar.gz" \
    | tar xz -C /usr/local/bin signal-cli \
 && chmod 0755 /usr/local/bin/signal-cli \
 && curl -fsSL "https://pkgs.tailscale.com/stable/tailscale_${TAILSCALE_VERSION}_amd64.tgz" \
    | tar xz -C /usr/local/bin --strip-components=1 \
        "tailscale_${TAILSCALE_VERSION}_amd64/tailscale" \
        "tailscale_${TAILSCALE_VERSION}_amd64/tailscaled" \
 && mv /usr/local/bin/tailscale /usr/local/bin/tailscale.real \
 && printf '#!/bin/sh\nexec /usr/local/bin/tailscale.real --socket=/tmp/tailscale/tailscaled.sock "$@"\n' \
        > /usr/local/bin/tailscale \
 && chmod 0755 /usr/local/bin/tailscale

RUN curl -fsSL -o /tmp/tilt.tgz \
        "https://github.com/tilt-dev/tilt/releases/download/v${TILT_VERSION}/tilt.${TILT_VERSION}.linux.x86_64.tar.gz" \
 && echo "${TILT_SHA256}  /tmp/tilt.tgz" | sha256sum -c - \
 && tar xzf /tmp/tilt.tgz -C /usr/local/bin tilt \
 && chmod 0755 /usr/local/bin/tilt \
 && rm -f /tmp/tilt.tgz

RUN curl -fsSL -o /tmp/rex.tgz \
        "https://blob.superlogical.com/download/rex/stable/${REX_COMMIT}/rex-linux-amd64.tar.gz" \
 && echo "${REX_SHA256}  /tmp/rex.tgz" | sha256sum -c - \
 && tar xzf /tmp/rex.tgz -C /usr/local/bin rex \
 && chmod 0755 /usr/local/bin/rex \
 && rm -f /tmp/rex.tgz \
 && REX_AUTOSTART=0 /usr/local/bin/rex version | grep -qx "rex ${REX_VERSION}"

# Muse itself. The checksum is verified rather than trusted: this comes off a
# lookaside CDN with no signature, and the manifest that publishes the digest is
# a different request from the one that serves the bytes.
RUN curl -fsSL -o /usr/local/bin/muse \
        "https://lookaside.facebook.com/lookaside/muse/download/?channel=muse&version=${MUSE_VERSION}&file=muse-x86-linux" \
 && echo "${MUSE_SHA256}  /usr/local/bin/muse" | sha256sum -c - \
 && chmod 0755 /usr/local/bin/muse
COPY --from=muse-acp-build --chmod=0755 \
     /src/target/release/muse-acp /usr/local/bin/muse-acp
# The `tailscale` wrapper exists because the CLI has no socket env var, only
# --socket, and the default /var/run/tailscale is unwritable here (read-only
# rootfs, uid 1000). Pointing it at the tailscaled container's socket on the
# shared /tmp emptyDir keeps scripts/k3s/_common.sh's `tailscale ssh` working
# unmodified.

# claude-code tracks latest (bump = rebuild, same as claude-bridge); happy is
# pinned — it must track the self-hosted relay (dev/happy-server, HAPPY_REF in
# its build.sh), so upgrade the pair deliberately. Run `happy` instead of
# `claude` in tmux to get phone remote control; plain `claude` still works.
# Bun runs the messaging gateway and journal viewer.
# codex and gemini-cli are pinned like every other tool here; they are agents in
# their own right, not models, and both Happy and the messaging gateway select
# between them at runtime (see the agent ARGs above).
RUN npm install -g @anthropic-ai/claude-code@latest happy@1.2.5 "bun@${BUN_VERSION}" \
        "@openai/codex@${CODEX_VERSION}" \
        "@agentclientprotocol/codex-acp@${CODEX_ACP_VERSION}" \
        "@google/gemini-cli@${GEMINI_CLI_VERSION}" \
 && npm cache clean --force

COPY recovery /opt/workspace-recovery
RUN python3 /opt/workspace-recovery/patch-happy.py /usr/local/lib/node_modules/happy
# Mid-turn steering: a phone message sent while Claude works reaches it at the
# next tool call instead of waiting for the turn to end (happy-steer/). Same
# rules as above: pinned to 1.2.5, and the build fails if the code moved.
COPY happy-steer/patch-happy-steer.py /tmp/patch-happy-steer.py
RUN python3 /tmp/patch-happy-steer.py /usr/local/lib/node_modules/happy \
 && rm /tmp/patch-happy-steer.py

# Sleep guard (wait-guard/): a managed-settings drop-in with a PreToolUse hook
# that refuses a foreground `sleep` used to wait, and tells the agent what to
# wait on instead. Baked into the read-only rootfs so every Claude session in
# the pod gets it (term, Happy, the gateway's headless runs) and none can edit
# it. Claude Code merges managed-settings.d/*.json alongside managed-settings.json.
# The directories come first: COPY --chmod applies its mode to the parent
# directories it creates, and a 0644 /etc/claude-code (v55) hid the drop-in
# from every session. The check fails the build if that ever comes back.
RUN install -d -m 0755 /etc/claude-code/managed-settings.d /usr/local/libexec/claude-hooks
COPY --chmod=0755 wait-guard/sleep-guard.py /usr/local/libexec/claude-hooks/sleep-guard.py
COPY --chmod=0644 wait-guard/50-sleep-guard.json /etc/claude-code/managed-settings.d/50-sleep-guard.json
RUN su node -s /bin/sh -c 'cat /etc/claude-code/managed-settings.d/50-sleep-guard.json >/dev/null \
      && test -x /usr/local/libexec/claude-hooks/sleep-guard.py' \
 && [ "$(stat -c %a /etc/claude-code)" = 755 ] \
 && [ "$(stat -c %a /etc/claude-code/managed-settings.d)" = 755 ]
# Feature-request nudge (feature-request/): a PostToolUse(+Failure) hook that,
# when an agent installs something by hand or hits "command not found", adds
# one line pointing at `feature-request`. Never blocks; once per name per session.
COPY --chmod=0755 feature-request/install-nudge.py /usr/local/libexec/claude-hooks/install-nudge.py
COPY --chmod=0644 feature-request/60-feature-request-nudge.json /etc/claude-code/managed-settings.d/60-feature-request-nudge.json
RUN su node -s /bin/sh -c 'cat /etc/claude-code/managed-settings.d/60-feature-request-nudge.json >/dev/null \
      && echo "{}" | /usr/local/libexec/claude-hooks/install-nudge.py'

# The messaging gateway (Signal/WhatsApp → headless claude, see gateway/ and
# README "Messaging surface"). In-repo app baked into this image;
# deps resolve at build time so the pod never runs a package install. Owned by
# uid 1000, and runs read-only.
# The secrets CLI, generated into the context by build.sh. On PATH as `secrets`
# so the pod can read and edit vault items with no checkout and no script path.
COPY --chmod=0755 secrets-cli /usr/local/bin/secrets
COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=ruff /ruff /usr/local/bin/ruff
# blender-run: headless Blender Jobs on the big nodes (dev/blender). Talks to
# the cluster with kubectl only; its defaults live in the blender-run-config
# ConfigMap, so a Blender upgrade does not need a new workspace image.
COPY --chmod=0755 blender-run-cli /usr/local/bin/blender-run
# dev-db and preview: throwaway databases and branch previews (dev/devdb,
# dev/preview). Same shape as blender-run: kubectl only, defaults read from a
# ConfigMap in their namespace.
COPY --chmod=0755 dev-db-cli /usr/local/bin/dev-db
COPY --chmod=0755 preview-cli /usr/local/bin/preview
# win: the win11 VM from an agent (dev/win11): PowerShell through the guest
# agent, file push/pull, screenshots, keyboard and mouse through QEMU.
COPY --chmod=0755 win-cli /usr/local/bin/win
# onnode: root on a node's host (dev/onnode). A privileged helper pod in
# kube-system first; tailscale ssh, with its check-mode link surfaced, only when
# the node is NotReady or full.
COPY --chmod=0755 onnode-cli /usr/local/bin/onnode
# nas: the TrueNAS API (infra/truenas), read-only key by default. The cert is
# the NAS's own; the CLI pins TLS to it rather than to the system store.
# Directory first, for the same reason as the sleep guard below: v60 let
# COPY --chmod=0644 create /usr/local/share/selfhosted as 0644, and nas could
# not read its certificate. The check fails the build if that comes back.
RUN install -d -m 0755 /usr/local/share/selfhosted
COPY --chmod=0755 nas-cli /usr/local/bin/nas
COPY --chmod=0644 truenas-api.crt /usr/local/share/selfhosted/truenas-api.crt
RUN su node -s /bin/sh -c 'cat /usr/local/share/selfhosted/truenas-api.crt >/dev/null \
      && nas --help >/dev/null'
# grafana: the Grafana Cloud stack (infra/grafana): PromQL, LogQL, alerts and
# the raw HTTP API, with a Viewer token by default and an Editor one on --edit.
COPY --chmod=0755 grafana-cli /usr/local/bin/grafana
RUN su node -s /bin/sh -c 'grafana --help >/dev/null'
# feature-request: agents file structured, labelled GitHub issues asking for a
# tool, access or capability in the workspace (feature-request/, README
# "Feature requests"). gh does the talking; the CLI dedupes and redacts.
COPY --chmod=0755 feature-request/feature-request /usr/local/bin/feature-request
RUN su node -s /bin/sh -c 'feature-request --help >/dev/null'

# shot: real headless Chromium for agents (shot/). "I couldn't check how it
# looks, this workspace can't run a browser" was the commonest complaint after
# the missing CLIs. Playwright's headless shell plus SwiftShader renders WebGL
# too. --with-deps installs Chromium's system libraries into the image, which
# also lets a repo's own Playwright (`npx playwright install chromium` into
# ~/.cache) run here without the LD_LIBRARY_PATH workaround.
#
# The browser lives in /opt/ms-playwright, read-only. PLAYWRIGHT_BROWSERS_PATH
# is set only inside the `shot` wrapper, not globally: a repo pinned to another
# Playwright version must keep looking in ~/.cache for its own browser revision.
COPY shot/package.json shot/package-lock.json shot/shot.mjs /opt/shot/
RUN cd /opt/shot \
 && npm ci --omit=dev --ignore-scripts \
 && PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright npx playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/* /root/.npm \
 && chmod 0755 /opt/shot/shot.mjs \
 && printf '#!/bin/sh\nPLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright exec node /opt/shot/shot.mjs "$@"\n' \
        > /usr/local/bin/shot \
 && chmod 0755 /usr/local/bin/shot

COPY --chown=1000:1000 gateway /opt/messaging-gateway
RUN cd /opt/messaging-gateway \
 && HOME=/root bun install --frozen-lockfile --production \
 && chown -R 1000:1000 /opt/messaging-gateway/node_modules \
 && rm -rf /root/.bun/install/cache

# The journal viewer (read-only web view of the trading journal checkout on the
# PVC, see journal/ and README "Journal surface"). Same shape as the gateway:
# in-repo bun app, deps resolved at build time, read-only at runtime.
COPY --chown=1000:1000 journal /opt/journal-viewer
RUN cd /opt/journal-viewer \
 && HOME=/root bun install --frozen-lockfile --production \
 && chown -R 1000:1000 /opt/journal-viewer/node_modules \
 && rm -rf /root/.bun/install/cache

# UTF-8 so the claude TUI's box-drawing renders in tmux/ttyd.
# BUILDKIT_HOST points buildctl at the in-cluster buildkitd (infra/buildkit) so
# the per-chart build.sh scripts work from inside the pod with no flags.
# ~/.local/bin comes first: it is where `uv tool install`, `pipx` and agents'
# hand-installed CLIs land (gh, cmake, ninja live there today). Before this
# it was on no PATH at all, which is why "uv: command not found" was the
# commonest error in agent transcripts (64 times) though uv was installed.
# REX_RUNTIME_DIR puts the Rex server's socket on the pod-shared /tmp. Every
# container's `rex` CLI then reaches the one server in the `rex` sidecar, just as
# the tailscale wrapper reaches tailscaled. REX_AUTOSTART=0 stops a `rex` typed in
# /term from quietly starting a second, private server in the term container.
ENV HOME=/home/node \
    PATH=/home/node/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 \
    BUILDKIT_HOST=tcp://buildkitd.buildkit.svc.cluster.local:1234 \
    REX_RUNTIME_DIR=/tmp/rex \
    REX_AUTOSTART=0

# UID 1000 = the base image's `node` user; matches the pod securityContext.
# /home/node itself is replaced by the PVC mount at runtime.
USER node
WORKDIR /home/node

ENTRYPOINT ["/usr/bin/tini", "--"]
# No CMD — each pod container sets its own `command:`.

# Authenticated shared BuildKit client; arbitrary remote endpoints remain supported.
USER root
RUN mkdir -p /usr/local/libexec && mv /usr/local/bin/buildctl /usr/local/libexec/buildctl
COPY files/buildctl /usr/local/bin/buildctl
RUN chmod 0755 /usr/local/bin/buildctl
USER node
