#!/usr/bin/env python3
"""PostToolUse / PostToolUseFailure hook on Bash: when an agent installs
something into the workspace by hand, or a command is not found, remind it
that `feature-request` exists.

Agents in this pod keep rediscovering the same gaps: one session
`apt-get download`s a library, the next `uv tool install`s the same CLI, and
the owner never hears about either. This hook adds one line of context at the
moment of discovery. It never blocks, and whether to file stays the agent's
call.

What counts:
  - a per-user or system install: `uv tool install`, `pipx install`,
    `npm i -g`, `apt-get download|install`, `cargo install`, `go install`,
    `pip install` outside a venv, `curl … | sh`;
  - `<name>: command not found` (or exit 127) in a failed command.
Repo-local dependency work (`uv sync`, `uv add`, `npm ci`, `npm install` without
-g, `uv run --with`) does not: those belong to the repo, not the image.

Each name nudges at most once per session (state in $XDG_RUNTIME_DIR or /tmp).
Fails open and silent: any payload it can't read produces no output.
"""

import json
import os
import re
import sys
from pathlib import Path

# A command start: line start, after ; & | ( ` or a keyword like do/then/sudo.
BOUNDARY = r"(?:^|[;&|(`\n]|\b(?:do|then|else|sudo|exec)\s)\s*"
ARGS = r"([^;&|\n]*)"
INSTALLS = [
    re.compile(BOUNDARY + r"uv\s+tool\s+install\b" + ARGS),
    re.compile(BOUNDARY + r"pipx\s+install\b" + ARGS),
    re.compile(BOUNDARY + r"(?P<npm>npm)\s+(?:i|install|add)\b" + ARGS),
    re.compile(BOUNDARY + r"apt(?:-get)?\s+(?:-\S+\s+)*(?:download|install)\b" + ARGS),
    re.compile(BOUNDARY + r"cargo\s+(?:binstall|install)\b" + ARGS),
    re.compile(BOUNDARY + r"go\s+install\b" + ARGS),
    re.compile(BOUNDARY + r"(?P<pip>(?:python3?\s+-m\s+)?pip3?)\s+install\b" + ARGS),
]
PIPE_TO_SHELL = re.compile(r"\b(?:curl|wget)\s[^|\n]*\|\s*(?:sudo\s+)?(?:ba)?sh\b")
# Flags whose next word is their value, not a package.
VALUE_FLAGS = {
    "-r",
    "-e",
    "-c",
    "-i",
    "-t",
    "-p",
    "--index-url",
    "--extra-index-url",
    "--with",
    "--python",
    "--from",
    "--target",
    "--prefix",
    "--root",
    "--registry",
}
NOT_FOUND = [
    re.compile(r"\b([A-Za-z][\w.+-]*): command not found"),
    re.compile(r"\bsh: \d+: ([A-Za-z][\w.+-]*): not found"),
]

MESSAGE = (
    "{what}. If other sessions would plausibly need it too, consider "
    "`feature-request file --kind tool --name {name} ...` so the owner can bake it into the workspace "
    "(see the feature-request skill; it dedupes, so a +1 on an existing request is cheap). "
    "Your call: skip it for one-offs and repo dependencies, and finish the task either way."
)


SCRIPT = "<name>"  # a curl | sh install: the package is not in the command line


def in_venv(command):
    return bool(os.environ.get("VIRTUAL_ENV")) or bool(
        re.search(r"(?:\.venv|venv)/bin/pip", command)
    )


def first_package(args):
    """The first operand of an install command, as a bare package name."""
    words = args.split()
    skip = False
    for word in words:
        if skip:
            skip = False
            continue
        if word in VALUE_FLAGS:
            skip = True
            continue
        if word.startswith(("-", "./", "/")) or word in (".", ".."):
            continue
        word = word.strip("'\"")
        if word.startswith("$"):
            return None  # a loop variable: the name is not on the command line
        # npm @scope/pkg@ver, pip pkg==1.2, go example.com/x/cmd/foo@latest
        word = re.sub(r"(?<=.)[@=<>~!\[].*$", "", word)
        return word.rsplit("/", 1)[-1] or None
    return None


QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
WORDLIKE = re.compile(r"[\w.@/=<>~+:,-]+")


HEREDOC = re.compile(
    r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?(?:\n\s*\2\s*(?:\n|$)|\Z)", re.DOTALL
)


def strip_heredocs(command):
    """A heredoc body is data for the command reading it (a script, a patch,
    a file being written), not something the shell runs."""
    return HEREDOC.sub("\n", command)


def unquote(command):
    """Drop quoted text that is not a single word: grep patterns, commit
    messages, echo'd prose. `grep -E "apt-get install|sysctl"` is not an
    install, but `pip install "requests>=2"` still names its package."""

    def sub(m):
        inner = m.group(0)[1:-1]
        return inner if WORDLIKE.fullmatch(inner) else " _ "

    return QUOTED.sub(sub, command)


def installs(command):
    command = unquote(strip_heredocs(command))
    for pattern in INSTALLS:
        m = pattern.search(command)
        if not m:
            continue
        args = m.groups()[-1]
        groups = m.groupdict()
        if groups.get("npm") and not re.search(r"(?:^|\s)(?:-g|--global)\b", args):
            continue  # a repo's own dependency
        if groups.get("pip") and in_venv(command):
            continue
        name = first_package(args)
        if name:
            return name  # no operand means it wasn't really an install
    if PIPE_TO_SHELL.search(command):
        return SCRIPT
    return None


def response_text(payload):
    resp = payload.get("tool_response")
    parts = []
    if isinstance(resp, dict):
        parts += [str(resp.get(k) or "") for k in ("stdout", "stderr", "output")]
    elif resp is not None:
        parts.append(str(resp))
    parts.append(str(payload.get("error") or ""))
    return "\n".join(parts)


def first_seen(session, name):
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "feature-request-nudge"
    try:
        base.mkdir(parents=True, exist_ok=True)
        marker = base / re.sub(r"[^\w.-]", "_", f"{session}--{name}")[:200]
        if marker.exists():
            return False
        marker.touch()
    except OSError:
        pass
    return True


def decide(payload):
    if payload.get("tool_name") != "Bash":
        return None
    command = (payload.get("tool_input") or {}).get("command") or ""
    session = payload.get("session_id") or "nosession"
    name = installs(command)
    if name:
        what = (
            "You ran an installer script by hand"
            if name == SCRIPT
            else f"You installed `{name}` by hand"
        )
    else:
        text = response_text(payload)
        m = next((m for p in NOT_FOUND if (m := p.search(text))), None)
        if not m:
            return None
        name = m.group(1)
        what = f"`{name}` is not on PATH here"
    if not first_seen(session, name):
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": payload.get("hook_event_name") or "PostToolUse",
            "additionalContext": MESSAGE.format(
                what=what, name=re.sub(r"\W+", "-", name)
            ),
        }
    }


def main():
    try:
        payload = json.load(sys.stdin)
        out = decide(payload)
    except Exception:  # noqa: BLE001 — a nudge must never break a tool call
        return 0
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
