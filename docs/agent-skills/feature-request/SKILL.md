---
name: feature-request
description: File a structured, labelled GitHub issue asking the owner to change the workspace, with the `feature-request` CLI. Use when you find that a CLI, runtime, library or font is missing and you had to install it yourself (uv tool install, npm -g, apt-get download, curl | sh), when a command is not found, when a task needed access, a credential or a cluster right you did not have, when a workspace capability or integration would have made the task possible, or when something keeps costing sessions time. Filing is your call and never blocks the task.
---

# Asking for something in the workspace

The workspace image, chart and gateway belong to the owner. When a task runs
into a gap, work around it and finish, then decide whether to tell them with
`feature-request`. It opens a labelled issue in `zdiemer/selfhosted` (or adds a
+1 to an open one), so the next session finds the gap already filed and the
owner sees how often it bites.

## Should you file?

File when **another session would plausibly hit the same gap**:

- You installed a tool by hand that is generally useful here (`ffmpeg`,
  `pandoc`, `sqlite3`, a font, a language runtime).
- A command you expected was not found.
- A task needed access you lacked: a credential, an RBAC verb, a network path.
- A capability would have made the task possible or much simpler: a CLI like
  `shot` for some other system, a gateway feature, a new surface ability.
- Something works but wastes time in every session (a slow default, a
  misleading error, a doc gap that sent you the wrong way).

Do **not** file for:

- A repo's own dependencies. Those go in that repo's lockfile (`uv add`,
  `npm install`), not the image.
- A one-off package: `uv run --with <pkg>` is the sanctioned answer.
- Anything you could fix yourself in a PR during this task. Do that instead.
- Getting around a guardrail (read-only keys, the sleep guard, a deny rule).
  Those are deliberate; say so to the owner in your reply if it blocked you.
- Real bugs in a service. File those with `gh issue create` as usual.

If unsure, `feature-request search <words>` first. A +1 on an existing request
is cheap and is the signal the owner uses to prioritise.

## Filing

```bash
feature-request search ffmpeg                 # anything already open or closed?

feature-request file --kind tool --name ffmpeg \
  --title "ffmpeg in the workspace image" \
  --need "Cutting a clip for a Hyperframes render; ffmpeg is not installed." \
  --workaround "apt-get download ffmpeg + deps into scratch, ran it with LD_LIBRARY_PATH" \
  --suggest "Add ffmpeg to the apt-get install line in dev/agent-workspace/Dockerfile"

feature-request file --kind access --title "kubectl logs in the media namespace" \
  --need "Debugging Jellyfin transcodes; the workspace SA cannot read pod logs there." \
  --area media
```

Kinds: `tool` (needs `--name`, which is also the dedupe key), `access`,
`capability`, `friction`. `--area` takes the repo's area labels (`workspace`,
the default; `cluster`, `media`, `network`, `observability`, `security`, …).
`--dry-run` prints the issue without filing.

Write `--need` for the owner reading it on a phone: what the task was, what was
missing, and what it cost. `--workaround` lets them judge urgency, and
`--suggest` should name the file to change when you know it.

## What it does for you

- **Dedupes.** An open request with the same key gets your context as a
  comment (once per session). A similar one stops with exit 3 and lists the
  candidates: re-run with `--dup-of N` to add to one, or `--new` if yours is
  different. A closed one with the same key is reported, not refiled: read its
  comments, because it either shipped (your image may predate it) or the owner
  declined it.
- **Refuses secrets.** The repo is public. Text that looks like a token, key,
  password or e-mail address is refused (exit 2) without echoing it. Refer to a
  1Password item by its `op://` path, never its value.
- **Caps volume.** At most 5 new requests per 24 h across all sessions (exit 4
  after that); `--dup-of` still works.
- **Records context.** Surface (Happy, Rex, Signal, /term), agent, working
  directory and session id go into a table at the bottom, so the owner can find
  the conversation.

After filing, mention the issue URL in one line of your reply. Then carry on;
nobody is waiting on it.

Exit codes: 0 filed or recorded, 1 `gh` failed, 2 refused input, 3 a duplicate
or lookalike needs your decision, 4 daily cap reached.
