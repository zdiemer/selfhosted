#!/usr/bin/env python3
"""PreToolUse hook on Bash: refuse a foreground command that sleeps to wait.

Agents in this pod used to poll by sleeping: `sleep 120; gh pr checks`,
`sleep 60 && kubectl get pods`, `tail` of a background task after a sleep.
Each one holds the turn while nothing happens, and a phone message can't be
answered until it ends. Claude Code has better ways to wait, and the deny
reason below names them.

What is refused, in a command that runs in the foreground:
  - one `sleep` of LONG seconds or more, or
  - a `sleep` of LOOP seconds or more inside a while/until/for loop
    (a foreground poll loop).
Short sleeps (real backoff, a retry pause) pass. So does anything with
run_in_background, which is the sanctioned way to run a poll loop: the
completion notice wakes the session.

Fails open: a payload it can't read, or a sleep whose length it can't work
out (`sleep "$n"`), is allowed. This is a nudge, not a boundary.
"""

import json
import re
import sys

LONG = 30
LOOP = 10

UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
# `sleep` as a command word: start of line or after ; & | ( ` { or `do`/`then`.
SLEEP = re.compile(
    r"(?:^|[;&|(`{\n]|\b(?:do|then|else)\b)\s*(?:command\s+)?sleep((?:[ \t]+[^\s;&|)`]+)+)"
)
DURATION = re.compile(r"^(\d+(?:\.\d+)?|\.\d+)([smhd]?)$")
LOOPWORD = re.compile(r"\b(?:while|until|for)\b.*?\bdo\b", re.DOTALL)

REASON = (
    "Blocked: a {secs:g}s foreground sleep {why}. Don't poll by sleeping; wait on the event itself.\n"
    "- A background task you started: you get a completion notice when it finishes, so don't sleep and tail its output.\n"
    "- CI: `gh pr checks <n> --watch` (or `gh run watch <id>`) with run_in_background: true.\n"
    "- Kubernetes: `kubectl rollout status ...` / `kubectl wait --for=condition=... --timeout=...`, which return the moment it's ready.\n"
    "- Anything else: load the Monitor tool (ToolSearch `select:Monitor`) with an until-loop, or run the loop with run_in_background: true.\n"
    "- Nothing to wait on at all? Finish the turn, and the user or a notification will bring you back.\n"
    "Short sleeps (under {long}s, under {loop}s inside a loop) are fine for real backoff."
)


def seconds(args):
    """Total seconds for sleep's operands, or None if any isn't a literal."""
    total = 0.0
    for arg in args.split():
        if arg.startswith((">", "2>")):
            break
        m = DURATION.match(arg.strip("'\""))
        if not m:
            return None
        total += float(m.group(1)) * UNITS[m.group(2)]
    return total


def verdict(command):
    """(seconds, why) for the first sleep that should be refused, else None."""
    looping = bool(LOOPWORD.search(command))
    for m in SLEEP.finditer(command):
        secs = seconds(m.group(1))
        if secs is None:
            continue
        if secs >= LONG:
            return secs, "holds the turn"
        if looping and secs >= LOOP:
            return secs, "inside a foreground poll loop holds the turn"
    return None


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input") or {}
    if tool_input.get("run_in_background"):
        return 0
    found = verdict(str(tool_input.get("command") or ""))
    if not found:
        return 0
    secs, why = found
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": REASON.format(
                    secs=secs, why=why, long=LONG, loop=LOOP
                ),
            }
        },
        sys.stdout,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
