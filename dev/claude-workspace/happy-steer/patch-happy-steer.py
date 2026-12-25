#!/usr/bin/env python3
"""Mid-turn steering for Happy's remote Claude mode.

Happy 1.2.5 asks its message queue for the next phone message only after
Claude's `result` event, so anything sent mid-turn waits until the turn is
over. The Agent SDK prompt stream is open for the whole query, and Claude
Code reads user messages pushed onto it at the next tool boundary. This
patch keeps a reader on the queue for the life of the query and pushes each
same-mode message straight through.

These messages still wait for the turn to end, as they do upstream:
- one that changes permission mode or model, or is isolated. The launcher
  restarts Claude to apply the change, so the stream ends after the turn.
- a slash command (/compact, /clear, ...), which runs as its own turn.

Fail the image build on an incompatible upstream layout. Do not patch a live
installation: invoke against the npm install in the Docker build.
"""
import json
import pathlib
import re
import sys

MARKER = "workspace-steer-v1"

EDITS = [
    # Launcher: nextMessage takes the reader's own abort signal. If a message
    # is collected after that signal fired, it goes back to `pending`, so a
    # reader that is shutting down can never swallow it.
    (
        """          nextMessage: async () => {
            if (pending) {""",
        """          nextMessage: async (pumpSignal) => {
            if (pending) {""",
    ),
    (
        """            let msg = await session.queue.waitForMessagesAndGetAsString(controller.signal);
            if (msg) {
              if (modeHash && msg.hash !== modeHash || msg.isolate) {""",
        """            const waitSignal = pumpSignal ? AbortSignal.any([controller.signal, pumpSignal]) : controller.signal;
            let msg = await session.queue.waitForMessagesAndGetAsString(waitSignal);
            if (msg && pumpSignal?.aborted) {
              logger.debug("[remote]: steer pump stopped with a message in hand, keeping it pending");
              pending = msg;
              return null;
            }
            if (msg) {
              if (modeHash && msg.hash !== modeHash || msg.isolate) {""",
    ),
    # claudeRemote: read the queue for the whole query, not only after a result.
    (
        """  updateThinking(true);
  try {
    logger.debug(`[claudeRemote] Starting to iterate over response`);""",
        """  // """ + MARKER + """: keep reading the queue while a turn runs.
  let turnActive = true;
  let endAfterTurn = false;
  let heldForIdle = null;
  const pumpAbort = new AbortController();
  const textOf = (next) => typeof next.message === "string" ? next.message : next.message.find((b) => b.type === "text")?.text ?? "";
  const pushUser = (next) => {
    mode = next.mode;
    turnActive = true;
    updateThinking(true);
    messages.push({ type: "user", parent_tool_use_id: null, message: { role: "user", content: next.message } });
  };
  const pump = async () => {
    while (!pumpAbort.signal.aborted) {
      let next;
      try {
        next = await opts.nextMessage(pumpAbort.signal);
      } catch {
        next = null;
      }
      if (pumpAbort.signal.aborted) return;
      if (!next) {
        // Mode change, isolate, abort or close: let the current turn finish,
        // then end the stream so the launcher restarts with the new mode.
        if (turnActive) {
          logger.debug("[claudeRemote] steer: stream end deferred until the turn completes");
          endAfterTurn = true;
        } else {
          messages.end();
        }
        return;
      }
      if (turnActive && textOf(next).trimStart().startsWith("/")) {
        logger.debug("[claudeRemote] steer: holding slash command until the turn completes");
        heldForIdle = next;
        return;
      }
      logger.debug(turnActive ? "[claudeRemote] steer: pushing mid-turn message" : "[claudeRemote] steer: pushing next message");
      pushUser(next);
    }
  };
  void pump();
  updateThinking(true);
  try {
    logger.debug(`[claudeRemote] Starting to iterate over response`);""",
    ),
    (
        """      if (message.type === "result") {
        updateThinking(false);
        logger.debug("[claudeRemote] Result received");""",
        """      if (message.type === "result") {
        updateThinking(false);
        turnActive = false;
        logger.debug("[claudeRemote] Result received");""",
    ),
    (
        """        providerAuthFailed = false;
        opts.nextMessage().then((next) => {
          if (!next) {
            messages.end();
          } else {
            mode = next.mode;
            messages.push({ type: "user", parent_tool_use_id: null, message: { role: "user", content: next.message } });
          }
        }).catch(() => {
          messages.end();
        });
      }""",
        """        providerAuthFailed = false;
        if (endAfterTurn) {
          messages.end();
        } else if (heldForIdle) {
          const held = heldForIdle;
          heldForIdle = null;
          pushUser(held);
          void pump();
        }
      }
      if (message.type === "assistant") {
        updateThinking(true);
      }""",
    ),
    (
        """  } finally {
    updateThinking(false);
  }
}

function getToolDescriptor(toolName) {""",
        """  } finally {
    pumpAbort.abort();
    updateThinking(false);
  }
}

function getToolDescriptor(toolName) {""",
    ),
]

# Every edit lands in the bundle that holds claudeRemote; this picks it out
# among the index-* chunks without depending on the hashed file name.
ANCHOR = "[claudeRemote] Starting to iterate over response"
# The bundles name the logger differently (`logger` in ESM, `api.logger` in
# CJS); the edits are written with `logger.` and rewritten per bundle.
LOGGER = re.compile(r"([\w$.]+)\.debug\(`\[claudeRemote\] Starting to iterate over response")


def patch(root):
    root = pathlib.Path(root)
    version = json.loads((root / "package.json").read_text())["version"]
    if version != "1.2.5":
        raise RuntimeError(f"Happy {version}: review the steering patch before upgrading")
    dist = root / "dist"
    targets = [f for f in sorted(dist.glob("index-*.mjs")) + sorted(dist.glob("index-*.cjs"))
               if ANCHOR in f.read_text()]
    if len(targets) != 2:
        raise RuntimeError(f"expected ESM and CJS claudeRemote bundles, found {len(targets)}")
    changes = {}
    for file in targets:
        source = file.read_text()
        if MARKER in source:
            continue
        log = LOGGER.search(source).group(1)
        for old, new in EDITS:
            old = old.replace("logger.debug(", log + ".debug(")
            new = new.replace("logger.debug(", log + ".debug(")
            if source.count(old) != 1:
                raise RuntimeError(f"Happy steering patch mismatch in {file.name}: {old.strip().splitlines()[0]}")
            source = source.replace(old, new)
        changes[file] = source
    for file, source in changes.items():
        file.write_text(source)


if __name__ == "__main__":
    patch(sys.argv[1])
