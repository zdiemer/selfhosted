import { afterAll, afterEach, beforeAll, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { isRunning, isWaiting, runClaude, steer, stop, type RunResult } from "../src/claude.ts";
import { config } from "../src/config.ts";
import { handleInbound } from "../src/router.ts";
import { updateChat } from "../src/state.ts";
import { registerTransport } from "../src/transport.ts";

// Mid-turn steering: a message sent while claude works is written into the
// turn in progress (claude.ts steer). These run the real runClaude and router
// against the fake CLI's slow-turn mode (FAKE_CLAUDE_TURN_MS), which takes a
// mid-turn line in at its next "tool call" like the real CLI does, or holds it
// for a turn of its own with FAKE_CLAUDE_FOLD=0.

const BIN = path.join(import.meta.dir, "fixtures", "fake-claude-bin");
const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "gw-steer-"));
const savedPath = process.env.PATH;
const savedSteer = config.steerMidTurn;
const savedProgress = config.progress.enabled;
const savedSecret = config.unlock.secret;
let n = 0;

const sent: string[] = [];
const reactions: { ref: unknown; emoji: string }[] = [];

beforeAll(() => {
  process.env.PATH = `${BIN}:${savedPath}`;
  // No live status message: its sends would interleave with the replies.
  config.progress.enabled = false;
  // unlock.test.ts sets a code, which would gate these chats behind it.
  config.unlock.secret = "";
  registerTransport("steer", {
    chunkLimit: 10000,
    async send(_chat, text) {
      sent.push(text);
      return sent.length;
    },
    async react(_chat, ref, emoji) {
      reactions.push({ ref, emoji });
    },
  });
});
afterAll(() => {
  process.env.PATH = savedPath;
  config.progress.enabled = savedProgress;
  config.unlock.secret = savedSecret;
});
afterEach(() => {
  delete process.env.FAKE_CLAUDE_TURN_MS;
  delete process.env.FAKE_CLAUDE_FOLD;
  config.steerMidTurn = savedSteer;
  sent.length = 0;
  reactions.length = 0;
});

function chat(): string {
  const key = `steer:chat-${++n}`;
  updateChat(key, { cwd: scratch, sessionId: undefined });
  return key;
}

async function until(cond: () => boolean, ms = 5000): Promise<void> {
  const deadline = Date.now() + ms;
  while (!cond()) {
    if (Date.now() > deadline) throw new Error("timed out");
    await Bun.sleep(10);
  }
}

const emojis = (ref: unknown) => reactions.filter((r) => r.ref === ref).map((r) => r.emoji);

test("a message steered mid-turn is answered by the turn in progress", async () => {
  process.env.FAKE_CLAUDE_TURN_MS = "300";
  const key = chat();
  const turns: RunResult[] = [];
  const run = runClaude(key, "first", "", { onTurn: async (r) => { turns.push(r); } });
  try {
    await until(() => isRunning(key));
    await Bun.sleep(80);
    const id = steer(key, "second");
    expect(id).toBeString();
    await run;
    expect(turns).toHaveLength(1);
    expect(turns[0].text).toBe("answered: first | second");
    expect(turns[0].answered).toEqual([id!]);
  } finally {
    stop(key);
    await run;
  }
});

test("a message that misses the last tool call gets a turn of its own", async () => {
  process.env.FAKE_CLAUDE_TURN_MS = "150";
  process.env.FAKE_CLAUDE_FOLD = "0";
  const key = chat();
  const turns: RunResult[] = [];
  const run = runClaude(key, "first", "", { onTurn: async (r) => { turns.push(r); } });
  try {
    await until(() => isRunning(key));
    await Bun.sleep(60);
    const id = steer(key, "second");
    expect(id).toBeString();
    await run;
    expect(turns.map((t) => t.text)).toEqual(["answered: first", "answered: second"]);
    expect(turns[0].answered).toEqual([]);
    expect(turns[1].answered).toEqual([id!]);
  } finally {
    stop(key);
    await run;
  }
});

test("steer declines when there is no busy run to take the message", async () => {
  const key = chat();
  expect(steer(key, "nobody here")).toBeUndefined();
  // Parked is handOff's job, not steer's.
  process.env.FAKE_CLAUDE_PARK = "1";
  const run = runClaude(key, "start");
  try {
    await until(() => isWaiting(key));
    expect(steer(key, "parked")).toBeUndefined();
  } finally {
    delete process.env.FAKE_CLAUDE_PARK;
    stop(key);
    await run;
  }
});

const inbound = (ref: number) => ({ sender: "me", allowed: true, owner: true, mentioned: false, ref });

test("router: a message sent mid-turn skips the queue and shares the reply", async () => {
  process.env.FAKE_CLAUDE_TURN_MS = "300";
  const key = chat();
  handleInbound(key, "first", inbound(1));
  await until(() => isRunning(key));
  await Bun.sleep(80);
  handleInbound(key, "second", inbound(2));
  await until(() => sent.some((t) => t.includes("answered:")));
  await until(() => !isRunning(key));
  const replies = sent.filter((t) => t.includes("answered:"));
  expect(replies).toHaveLength(1);
  expect(replies[0]).toContain("answered: first | second");
  // 👀 at once, never 🕒, and ✅ with the reply that took it in.
  expect(emojis(2)).toEqual([config.reactions.working, config.reactions.done]);
  expect(emojis(1)).toEqual([config.reactions.working, config.reactions.done]);
});

test("router: with steering off, a mid-turn message waits for its own run", async () => {
  process.env.FAKE_CLAUDE_TURN_MS = "200";
  config.steerMidTurn = false;
  const key = chat();
  handleInbound(key, "first", inbound(1));
  await until(() => isRunning(key));
  await Bun.sleep(60);
  handleInbound(key, "second", inbound(2));
  await until(() => sent.filter((t) => t.includes("answered:")).length === 2, 8000);
  const replies = sent.filter((t) => t.includes("answered:"));
  expect(replies[0]).toContain("answered: first");
  expect(replies[0]).not.toContain("second");
  expect(replies[1]).toContain("answered: second");
  expect(emojis(2)[0]).toBe(config.reactions.queued);
  await until(() => !isRunning(key));
});
