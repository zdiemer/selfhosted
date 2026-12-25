import fs from "node:fs";
import { beginRecovery, patchRecovery, clearRecovery, takeRecoveries, recoveryPrompt, isShuttingDown, type Recovery } from "./recovery.ts";
import { jobsFor, findJob, describeJob, jobLog, cancelJob, retryJobReport, type Job } from "./jobs.ts";
import { nativeTasksFor, describeNativeTask, findNativeTask, taskDetails, taskActionPrompt, isActiveTask } from "./native-tasks.ts";
import path from "node:path";
import { attachmentPreamble, extractSendMarkers } from "./attachments.ts";
import {
  answerPending,
  hasPending,
  pendingKind,
  pendingLanesOf,
  pendingPromptRef,
  reactionAnswer,
} from "./approvals.ts";
import { replyPrefix } from "./chunk.ts";
import {
  type BackgroundTask,
  describeTasks,
  jobContext,
  type RunOverrides,
  type RunResult,
} from "./claude.ts";
import {
  atCapacity,
  backendById,
  backendFor,
  allBackends,
  DEFAULT_AGENT,
  isRunning,
  isWaiting,
  stop,
  waitingOn,
} from "./agent/index.ts";
import { lanesFor, scheduleStatus, setScheduleRunner } from "./schedules.ts";
import {
  groupRateAllows,
  groupRateResetMinutes,
  isGroupChat,
  laneKey,
  recordGroupMessage,
  takeGroupContext,
} from "./chat.ts";
import {
  config,
  describeVerbosity,
  isWithinCwdRoots,
  VERBOSITY_LEVELS,
} from "./config.ts";
import { isBashRunning, runBash, stopBash } from "./bash.ts";
import {
  autoActive,
  autoExpired,
  DEFAULT_SESSION,
  getChat,
  listSessions,
  sessionName,
  resumeIdForSlot,
  switchSession,
  threadOf,
  threadPatch,
  updateChat,
} from "./state.ts";
import { createStatus, type Status } from "./status.ts";
import {
  attempt as attemptUnlock,
  isFresh,
  isUnlocked,
  lock,
  looksLikeCode,
  refresh,
  touch,
  unlockEnabled,
  unlockSummary,
  verifyCode,
} from "./unlock.ts";
import {
  type MsgRef,
  overflowSize,
  sendFileTo,
  reactTo,
  refIdOf,
  sendReply,
  sendTo,
  takeOverflow,
} from "./transport.ts";
import { usageReport } from "./usage.ts";
import {
  armWakeup,
  cancelWakeup,
  pendingWakeup,
  setWakeupRunner,
} from "./wakeup.ts";

export { registerTransport, sendTo, type MsgRef, type Transport } from "./transport.ts";

const EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"];

// One in-flight claude per chat; extra messages wait their turn. The inbound
// ref rides along so the reaction can be moved from 🕒 to 👀 to ✅ on the
// message that asked for it, rather than on whatever arrived most recently.
interface Queued {
  source?: "recovery" | "job" | "task";
  recovery?: Recovery;
  onComplete?: (handled: boolean) => void;
  body: string;
  ref?: MsgRef;
  /** Paths of files that came with this message. */
  files?: string[];
  /** Already told the sender it is waiting on the global concurrency cap, so
   * the 3s re-check doesn't re-send the same reaction every time round. */
  waiting?: boolean;
  /** This entry is a scheduled wake-up firing, not something the person typed.
   * The run gets told so, and there is no inbound message to react to. */
  wakeup?: boolean;
  /** Pinned cwd/session for a gateway-scheduled run — or a wake-up such a run
   * armed. The run happens in this thread regardless of where the chat's
   * `!use`/`!cwd` currently point. */
  run?: RunOverrides;
  /** Name of the gateway schedule behind this entry, for its preamble. */
  schedName?: string;
  /** Gateway maintenance (the auto-compact turn): no reaction, no status
   * ticker, and the reply stays in unless it is an error. */
  quiet?: boolean;
}
const queues = new Map<string, Queued[]>();
let droppedLog = 0;

function enqueueScheduled(chatKey: string, item: Queued): void {
  const queue = queues.get(chatKey) ?? [];
  if (queue.length >= config.queueDepth) {
    item.onComplete?.(false);
    if (!item.onComplete) void sendTo(chatKey, "⚠ queue full — scheduled wake-up dropped");
    return;
  }
  queue.push(item);
  queues.set(chatKey, queue);
  if (queue.length === 1 && (!isRunning(chatKey) || isWaiting(chatKey)))
    void drain(chatKey);
}

/** Durable completion remains pending on disk until delivery finishes. */
export function handleJobCompletion(job: Job, body: string): Promise<boolean> {
  return new Promise((resolve) => enqueueScheduled(job.chatKey, {
    body, wakeup: true, source: "job",
    run: { cwd: job.cwd, session: job.session, resumeId: job.sessionId, agent: "claude" },
    onComplete: resolve,
  }));
}
const activeRecoveries = new Map<string, string>();
export function resumeInterrupted(prefix: string): void {
  for (const { chatKey, record, run } of takeRecoveries(prefix)) {
    if (pendingWakeup(chatKey) && pendingWakeup(chatKey)!.at <= Date.now()) cancelWakeup(chatKey);
    enqueueScheduled(chatKey, {
      source: "recovery", recovery: record, run, wakeup: true,
      body: recoveryPrompt(record, nativeTasksFor(chatKey).map(describeNativeTask).join("\n")),
    });
  }
}
function forgetRecovery(chatKey: string): void {
  activeRecoveries.delete(chatKey);
  clearRecovery(chatKey);
}

const completionCallbacks = new Map<string, (handled: boolean) => void>();
// Status.begin() awaits network I/O before agent.run registers the process.
// A second inbound message in that window must not start a competing CLI.
const startingRuns = new Set<string>();
const drainingRuns = new Set<string>();

// A wake-up firing is a message from the schedule, not from the person. It
// enters the same per-chat queue an inbound message does — so it hands off to
// a parked run exactly like a typed message would, queues behind a busy one,
// and its reply goes out with the usual banner.
setWakeupRunner((chatKey, wakeup) =>
  enqueueScheduled(chatKey, {
    body: wakeup.prompt,
    wakeup: true,
    run: wakeup.run,
    schedName: wakeup.schedName,
  }),
);

// A gateway schedule firing (values.yaml messaging.schedules). Same queue,
// same quiet-on-empty delivery as a wake-up; what differs is that the timer
// belongs to the gateway and the run is pinned to its own cwd and session.
setScheduleRunner((spec, chatKey) =>
  enqueueScheduled(chatKey, {
    body: spec.prompt,
    wakeup: true,
    schedName: spec.name,
    run: {
      cwd: spec.cwd,
      session: spec.session,
      fresh: spec.fresh,
      model: spec.model,
      effort: spec.effort,
    },
  }),
);

/** What a wake-up run is told about why it is running. */
const WAKEUP_PREAMBLE =
  "[Scheduled wake-up: this run was started by your own ScheduleWakeup call, " +
  "not by a new message from the user. The prompt below is the one you " +
  "scheduled.]";

/** The marker a scheduled run writes to break its own silence. */
const NOTIFY_MARKER_TEXT = "[[notify]]";
const NOTIFY_MARKER = /^\s*\[\[notify\]\]\s*$/i;

/** And what a gateway-scheduled run is told. The distinction matters: this
 * run never armed anything and must not believe it owes the user an answer —
 * a turn with nothing to report should end with no text at all.
 *
 * Silence is the default and speaking is the opt-in, because the instruction
 * alone does not hold: the trading agent was told to end quiet runs with no
 * text here, in its schedule prompt, and in its own CLAUDE.md, and still
 * closed every hourly run with "nothing that needs you" — which is a phone
 * notification saying there was no reason to send a phone notification. So
 * the marker is what actually sends, and a turn that forgets it is silent. */
function preambleFor(item: Queued): string {
  if (item.source) return `[Gateway ${item.source} event for this originating conversation.]`;
  if (!item.wakeup) return "";
  if (!item.schedName) return WAKEUP_PREAMBLE;
  return (
    `[Scheduled run "${item.schedName}": started by the gateway's recurring ` +
    "schedule, not by a message from the user. Your final text is NOT " +
    "delivered by default — this run is silent unless it opts in. If " +
    "something genuinely needs the user's attention, put " +
    `${NOTIFY_MARKER_TEXT} on a line by itself in your final message and the ` +
    "rest of that message is sent to their phone. Otherwise end your turn " +
    "with no text. Do not write a sign-off, a summary of a routine run, or " +
    "a note explaining that you are staying quiet: unmarked text is " +
    "discarded, so it reaches nobody either way.]"
  );
}

/**
 * Split the marker off a scheduled run's reply.
 *
 * Same shape as the `[[send:]]` attachment marker: on its own line, taken out
 * of the text before it goes out, so the person reads the message rather than
 * the mechanism.
 */
export function takeNotifyMarker(text: string): {
  notify: boolean;
  text: string;
} {
  const kept: string[] = [];
  let notify = false;
  for (const line of text.split("\n")) {
    if (NOTIFY_MARKER.test(line)) notify = true;
    else kept.push(line);
  }
  return {
    notify,
    text: kept.join("\n").replace(/\n{3,}/g, "\n\n").trim(),
  };
}

/** Reaction state machine on the sender's own message. Both networks replace a
 * previous reaction from the same account, so each call is the whole update. */
function react(chatKey: string, ref: MsgRef | undefined, emoji: string): void {
  if (!config.reactions.enabled) return;
  void reactTo(chatKey, ref, emoji);
}

/** The status message for the run currently draining this chat, so SIGTERM can
 * tell it why it is about to stop. A run that outlives its first answer gets a
 * fresh Status per turn, so this is replaced as the run goes, not set once. */
const statuses = new Map<string, Status>();

/**
 * The inbound message a run's NEXT reply answers, so the ✅ lands on it.
 *
 * A run no longer maps one-to-one onto a message: it can wake itself when
 * background work finishes, and it can be handed a second message while it is
 * parked. Only a turn that some message actually asked for reacts — a wake-up
 * answers the build, not the phone, and there is nothing there to react to.
 */
const deliveryRefs = new Map<string, MsgRef | undefined>();
/** A person's message is waiting on the next turn's reply. Off for gateway
 * wake-ups and the CLI's own resumptions, whose turns may say nothing. */
const awaitingReply = new Map<string, boolean>();

/** Chats whose NEXT turn is gateway maintenance (a quiet `/compact`), set at
 * dispatch and consumed by onTurn. A set rather than a field on the run: a
 * hand-off lands in a run whose onTurn closed over some earlier message's
 * item, so the flag has to travel outside the closure. */
const quietTurn = new Set<string>();

/** Chats whose current run came from a gateway schedule, by schedule name.
 * Its turns are silent unless they carry the notify marker. Set at dispatch
 * and cleared when the run ends rather than consumed per-turn: a scheduled
 * run that chains a ScheduleWakeup is still the schedule talking, and every
 * turn of it owes the same silence. A person who messages mid-run is not
 * caught by this — their turn is guarded by awaitingReply, not by this map. */
const scheduledRuns = new Map<string, string>();

/**
 * Mid-turn steering (config.steerMidTurn). A message that arrives while a run
 * is busy is written into the turn in progress instead of waiting in the
 * queue. Keyed by chat, then by the id steer() returned. An entry is
 * `answered` once a turn has taken it in. Its ✅ goes out with that turn's
 * reply.
 */
const steered = new Map<string, Map<string, { item: Queued; answered: boolean }>>();
/** The chat's live run is on the chat's own thread: not a pinned schedule run,
 * not a quiet maintenance turn. Only such a run can be steered, because only
 * its reply goes to the person in this chat's thread. */
const ownThreadRuns = new Set<string>();

/** Write `item` into the chat's busy run, if that is possible and safe.
 * False sends the message down the ordinary queue. */
function trySteer(chatKey: string, item: Queued): boolean {
  if (!config.steerMidTurn || isGroupChat(chatKey)) return false;
  // Something already waiting goes first. Steering past it would reorder
  // the conversation.
  if (queues.get(chatKey)?.length) return false;
  if (!isRunning(chatKey) || isWaiting(chatKey) || startingRuns.has(chatKey)) return false;
  if (!ownThreadRuns.has(chatKey) || quietTurn.has(chatKey) || scheduledRuns.has(chatKey)) return false;
  // The backend the chat points at must be the one that is running: a
  // `!agent` switch mid-run applies to the next message, not this turn.
  const agent = backendFor(chatKey);
  if (!agent.steer || !agent.isRunning(chatKey)) return false;
  const id = agent.steer(chatKey, item.body || NO_CAPTION, attachmentPreamble(item.files ?? []));
  if (!id) return false;
  const forChat = steered.get(chatKey) ?? new Map();
  forChat.set(id, { item, answered: false });
  steered.set(chatKey, forChat);
  // The turn now owes this person a reply, even if it began as a wake-up.
  awaitingReply.set(chatKey, true);
  // Recovery after a restart re-asks the run what it still owes; this message
  // is part of that.
  const recoveryId = activeRecoveries.get(chatKey);
  const record = getChat(chatKey).recovery;
  if (recoveryId && record?.id === recoveryId)
    patchRecovery(chatKey, recoveryId, {
      prompt: `${record.prompt}\n\nSent while you were working:\n${item.body || NO_CAPTION}`,
      pendingUserReply: true,
    });
  react(chatKey, item.ref, config.reactions.working);
  return true;
}

/** Turn `answered` ids into marks on their entries, so the reply that
 * delivers them can tick them off. */
function markSteered(chatKey: string, answered: string[] | undefined): void {
  const forChat = steered.get(chatKey);
  if (!forChat) return;
  for (const id of answered ?? []) {
    const entry = forChat.get(id);
    if (entry) entry.answered = true;
  }
}

/** The ✅ (or ⚠) for every steered message the delivered reply answers. */
function reactSteered(chatKey: string, isError: boolean): void {
  const forChat = steered.get(chatKey);
  if (!forChat) return;
  for (const [id, entry] of forChat) {
    if (!entry.answered) continue;
    react(chatKey, entry.item.ref, isError ? config.reactions.error : config.reactions.done);
    forChat.delete(id);
  }
}

/** The run is over. A steered message it took in but never answered failed
 * with it. One it never took in (its input closed first) goes back to the
 * head of the queue. A run the user stopped takes those down with it. */
function settleSteered(chatKey: string, queue: Queued[], stopped: boolean): void {
  const forChat = steered.get(chatKey);
  steered.delete(chatKey);
  if (!forChat) return;
  const requeue: Queued[] = [];
  for (const { item, answered } of forChat.values()) {
    if (answered || stopped) react(chatKey, item.ref, config.reactions.error);
    else requeue.push(item);
  }
  if (requeue.length) {
    console.log(`steer ${chatKey}: ${requeue.length} message(s) not taken in; queued instead`);
    queue.unshift(...requeue);
  }
}

export function activeStatus(chatKey: string): Status | undefined {
  return statuses.get(chatKey);
}

export interface InboundMeta {
  /** Display label for the sender, used for group context lines. */
  sender: string;
  /**
   * This message is permitted to drive a run. In a 1:1 that means the sender is
   * on the personal allowlist; in a group it means the GROUP is allowlisted —
   * any member of an approved room qualifies.
   */
  allowed: boolean;
  /**
   * Sender is on the personal allowlist. Required for `!` commands anywhere:
   * a group grant is permission to ask the bot things, not to reconfigure it.
   */
  owner: boolean;
  /** The bot was tagged in this message (groups only). */
  mentioned: boolean;
  /** Absolute paths of files that came with this message, already saved. */
  files?: string[];
  /** Handle on the inbound message itself, for reacting to it. Both transports
   * already hold this (it is what the read receipt is addressed to); it is
   * optional only so a surface without message ids stays valid. */
  ref?: MsgRef;
}

/**
 * An inbound reaction on one of the bot's own messages. Only one thing
 * currently answers to this: a 👍/👎 on an open permission prompt.
 *
 * Deliberately narrow. A reaction is not a message — it cannot start a run,
 * change settings or reach claude — so the blast radius is exactly the prompt
 * that is already on screen waiting for a 1/2/3.
 */
export function handleReaction(
  chatKey: string,
  targetId: string | undefined,
  emoji: string,
  meta: { owner: boolean },
): void {
  // Answering a permission prompt is a privileged act, so it takes the same
  // credential as a `!` command: membership of an allowlisted group is not it.
  if (!meta.owner || !targetId) return;

  // The reaction has to be ON the prompt. Otherwise a 👍 on some older message
  // would silently approve whatever happens to be pending now. That is also
  // what picks between the chat's own prompt and a schedule lane's, both of
  // which are on the same screen.
  const key = [chatKey, ...pendingLanesOf(chatKey)].find(
    (k) =>
      hasPending(k) && refIdOf(k, pendingPromptRef(k)) === targetId,
  );
  if (!key) return;

  const answer = reactionAnswer(emoji);
  if (!answer) return;
  const kind = pendingKind(key);
  if (answerPending(key, answer)) {
    console.log(`${key}: prompt answered ${answer} by reaction ${emoji}`);
    // Same handover as a typed answer — a 👍 on a plan is still minutes of work
    // starting, and there is no inbound message here to react back to.
    if (kind !== "tool") void activeStatus(key)?.restart();
  }
}

/**
 * Feed a reply to the open prompt, and — if it took — say so.
 *
 * A prompt answer is the one kind of message that reaches claude without going
 * through the queue, so it used to get none of the queue's feedback: no
 * reaction on what you typed, and a status message already stranded above the
 * prompt. On a plan, where the reply buys minutes of replanning, that reads as
 * the gateway having dropped it. So the reply gets the same 👀 an ordinary
 * message gets, and the run's status moves to a fresh message below it.
 */
function answerReceived(
  chatKey: string,
  body: string,
  ref: MsgRef | undefined,
): boolean {
  const kind = pendingKind(chatKey);
  if (!answerPending(chatKey, body)) return false;
  react(chatKey, ref, config.reactions.working);
  // Not for a plain 1/2/3 on a tool: that resumes instantly, and a second
  // status message per approval would bury the thread on a busy run.
  if (kind !== "tool") void activeStatus(chatKey)?.restart();
  return true;
}

export function handleInbound(
  chatKey: string,
  text: string,
  meta: InboundMeta,
): void {
  const body = text.trim();
  // A photo with no caption is still a message; only a genuinely empty one
  // (a receipt, a reaction we don't act on) is nothing.
  if (!body && !meta.files?.length) return;

  if (isGroupChat(chatKey)) {
    // Everything said in the room becomes context, whoever said it — that is
    // the point of a group, and answering "what did we land on?" needs the
    // messages the bot was never addressed in.
    recordGroupMessage(chatKey, meta.sender, body);
    if (!meta.allowed) return;
    if (config.groups.requireMention && !meta.mentioned) {
      // Logged because the silent version of this is genuinely hard to
      // diagnose: typing "@claude" by hand does NOT create a Signal mention —
      // only picking the bot from the autocomplete does — and the two are
      // indistinguishable in the chat UI.
      console.log(`group: ${meta.sender} not a mention, skipped`);
      return;
    }
    if (!groupRateAllows(chatKey)) {
      void sendTo(
        chatKey,
        `⚠ group limit reached (${config.groups.rateLimit} per ` +
          `${config.groups.rateWindowMs / 60_000}m); resets in ` +
          `~${groupRateResetMinutes(chatKey)}m`,
      );
      return;
    }
  } else if (!meta.allowed) {
    return;
  } else if (unlockEnabled()) {
    // 1:1 only. A group has no filesystem, no shell and no `!` commands, and
    // the room — not a person — is its credential, so there is nothing for a
    // code to attest to and no one phone to type it.
    if (!isUnlocked(chatKey)) {
      const result = attemptUnlock(chatKey, body);
      void sendTo(chatKey, result.reply);
      if (result.status === "unlocked")
        console.log(`${chatKey}: unlocked by TOTP`);
      // Either way this message is spent: a code is not also a prompt, and
      // anything else arrived while locked and is not going to claude.
      return;
    }
    // A code sent into an already-open chat re-stamps freshness, which is how
    // "code, then !bash" works when the session has been open all day. Guarded
    // on hasPending so it can never eat an answer to a permission prompt —
    // those are 1/2/3, but a plan reply is free text and could be anything.
    if (looksLikeCode(body) && !hasPending(chatKey)) {
      const ok = verifyCode(body) !== null;
      if (ok) refresh(chatKey);
      void sendTo(
        chatKey,
        ok
          ? `🔓 code accepted — !bash / !auto for the next ` +
              `${Math.round(config.unlock.freshMs / 60_000)}m`
          : "🔒 wrong code",
      );
      return;
    }
    touch(chatKey);
  }

  // Digit replies feed a pending permission prompt, never claude.
  if (hasPending(chatKey) && answerReceived(chatKey, body, meta.ref)) return;
  // Then a schedule lane's prompt. Those are tool prompts only (approvals.ts
  // denies questions and plans in a lane), so this takes a bare 1/2/3 and
  // nothing else — ordinary text still goes to this chat's own thread.
  for (const lane of pendingLanesOf(chatKey))
    if (answerReceived(lane, body, meta.ref)) return;

  if (body.startsWith("!")) {
    // Owner-only, everywhere. Membership of an allowlisted group buys the
    // right to ask the bot things, not to repoint its cwd, switch its model, or
    // wipe its session — and in a shared room those would be everyone's
    // settings, changed by one person.
    if (!meta.owner) {
      console.log(`group: ignoring ${body.split(/\s+/)[0]} from ${meta.sender}`);
      return;
    }
    void handleCommand(chatKey, body);
    return;
  }

  if (trySteer(chatKey, { body, ref: meta.ref, files: meta.files })) return;

  const queue = queues.get(chatKey) ?? [];
  if (queue.length >= config.queueDepth) {
    react(chatKey, meta.ref, config.reactions.error);
    void sendTo(chatKey, `⚠ queue full (${config.queueDepth}); message dropped`);
    return;
  }
  queue.push({ body, ref: meta.ref, files: meta.files });
  queues.set(chatKey, queue);
  // 🕒 means "yours is next"; drain() swaps it for 👀 when the run actually
  // starts. That distinction is the whole reason a reaction beats a read
  // receipt here — and the reason only the waiting case reacts from here, so a
  // message that starts immediately gets one reaction rather than two.
  //
  // isWaiting is the second door: a run parked on background work IS running,
  // but it is idle, and drain() can hand the message straight to it rather
  // than sit on it until the build it is waiting for reports back.
  if (queue.length === 1 && (!isRunning(chatKey) || isWaiting(chatKey)))
    void drain(chatKey);
  else react(chatKey, meta.ref, config.reactions.queued);
}

/** What a message with nothing but attachments is handed to the model as. */
const NO_CAPTION = "(the user sent this with no caption)";

async function drain(chatKey: string): Promise<void> {
  if (isShuttingDown() || startingRuns.has(chatKey)) return;
  // A child can close while its last delivery is still in flight. Its router
  // cleanup must finish before a new run takes ownership of this chat.
  if (drainingRuns.has(chatKey) && !isWaiting(chatKey)) return;
  const queue = queues.get(chatKey);
  while (queue?.[0]?.recovery && getChat(chatKey).recovery?.id !== queue[0].recovery?.id) {
    queue.shift()?.onComplete?.(false);
  }
  if (!queue?.length) return;
  // Re-entrancy guard. drain() used to be reachable only when nothing was
  // running; it is now also called for a parked run, so a mid-turn call (the
  // capacity re-check, a second message) has to bow out on its own.
  if (isRunning(chatKey) && !isWaiting(chatKey)) return;

  // A parked run is idle with an open stdin, so the cheapest thing to do with
  // the next message is give it to the run that is already up — which also
  // keeps its background work alive, where starting a fresh run would mean
  // ending this one and killing the tasks with it.
  if (isWaiting(chatKey)) {
    const item = queue[0];
    const parkedAgent = allBackends().find((backend) => backend.isWaiting(chatKey))!;
    const targetAgent = item.run?.agent ?? backendFor(chatKey).id;
    const targetSession = item.run?.resumeId ??
      (item.run ? undefined : threadOf(getChat(chatKey), targetAgent).sessionId);
    // A pinned run is never handed to a parked one: the parked run is some
    // other thread's context (or last firing's session), and injecting a
    // scheduled prompt there is exactly the cross-thread leak pinning exists
    // to prevent. Wait the park out and try again.
    if (parkedAgent.id !== targetAgent || !targetSession ||
        jobContext(chatKey).sessionId !== targetSession) {
      setTimeout(() => void drain(chatKey), 60_000);
      return;
    }
    const handOffPreamble = [
      preambleFor(item),
      attachmentPreamble(item.files ?? []),
    ]
      .filter(Boolean)
      .join("\n\n");
    if (
      parkedAgent.handOff(
        chatKey,
        item.body || NO_CAPTION,
        handOffPreamble,
      )
    ) {
      queue.shift();
      const context = jobContext(chatKey);
      const recovery = beginRecovery(chatKey, {
        agent: parkedAgent.id, cwd: context.cwd, session: context.session,
        sessionId: context.sessionId, prompt: item.body,
        pendingUserReply: !item.quiet,
      }, item.recovery);
      activeRecoveries.set(chatKey, recovery.id);
      if (item.onComplete) {
        completionCallbacks.set(chatKey, item.onComplete);
        scheduledRuns.delete(chatKey);
      }
      if (item.quiet) quietTurn.add(chatKey);
      if (!item.run && !item.schedName && !item.quiet) ownThreadRuns.add(chatKey);
      else ownThreadRuns.delete(chatKey);
      deliveryRefs.set(chatKey, item.ref);
      awaitingReply.set(chatKey, !item.wakeup && !item.quiet);
      react(chatKey, item.ref, config.reactions.working);
      // The parked run's onTurn below delivers this reply; there is no second
      // run to start and nothing here to await.
      return;
    }
  }

  if (atCapacity()) {
    // Re-check shortly; global cap bounds worst-case pod memory. Say so once —
    // this chat is next in line but another chat holds the slot.
    if (!queue[0].waiting) {
      queue[0].waiting = true;
      react(chatKey, queue[0].ref, config.reactions.queued);
    }
    setTimeout(() => void drain(chatKey), 3000);
    return;
  }
  startingRuns.add(chatKey);
  drainingRuns.add(chatKey);
  const item = queue.shift()!;
  const { body: message, ref, files, wakeup, run: runOverrides } = item;
  // Resolved once, here, rather than per use: a `!agent` landing mid-run must
  // not move this run's backend out from under it. The next message picks up
  // the new one.
  const agent = runOverrides?.agent ? backendById(runOverrides.agent) : backendFor(chatKey);
  if (!agent) {
    startingRuns.delete(chatKey);
    drainingRuns.delete(chatKey);
    item.onComplete?.(false);
    await sendTo(chatKey, `Cannot resume: backend ${runOverrides?.agent} is not enabled.`);
    return;
  }
  const currentThread = threadOf(getChat(chatKey), agent.id);
  const recovery = beginRecovery(chatKey, {
    agent: agent.id, cwd: runOverrides?.cwd ?? getChat(chatKey).cwd,
    session: runOverrides?.session ?? sessionName(currentThread),
    sessionId: runOverrides?.resumeId ?? (runOverrides?.fresh ? undefined :
      runOverrides?.session ? resumeIdForSlot(currentThread, runOverrides.session) : currentThread.sessionId),
    prompt: item.recovery?.prompt ?? message,
    pendingUserReply: item.recovery?.pendingUserReply ?? !item.quiet,
  }, item.recovery);
  activeRecoveries.set(chatKey, recovery.id);
  const supports = agent.supportsFor(chatKey);
  // Say when the grant lapsed rather than just quietly prompting again — the
  // difference between "auto is off now" and "why is it suddenly asking me?".
  if (autoExpired(getChat(chatKey))) {
    updateChat(chatKey, { auto: false, autoUntil: undefined });
    void sendTo(chatKey, "⏱ auto mode expired — mutations will prompt again")
      .catch((error) => console.warn(`auto expiry notice: ${String(error)}`));
  }
  react(chatKey, ref, config.reactions.working);
  if (item.onComplete) completionCallbacks.set(chatKey, item.onComplete);
  if (item.quiet) quietTurn.add(chatKey);
  deliveryRefs.set(chatKey, ref);
  awaitingReply.set(chatKey, !wakeup && !item.quiet);
  if (item.schedName) scheduledRuns.set(chatKey, item.schedName);
  else scheduledRuns.delete(chatKey);
  if (!runOverrides && !item.schedName && !item.quiet) ownThreadRuns.add(chatKey);
  else ownThreadRuns.delete(chatKey);
  const group = isGroupChat(chatKey);
  // What this run resumes, if anything. A "Prompt is too long" coming back on
  // a resume means THAT thread can no longer be rebuilt — not that this
  // message was too big — and is recoverable by starting over. Pinned runs
  // manage their own slots and sit this out.
  const resumingId = runOverrides
    ? undefined
    : threadOf(getChat(chatKey), agent.id).sessionId;
  let retryFresh = false;
  let stopped = false;
  // No status message in a group: the room did not ask to watch the bot's tool
  // calls, and a group run is restricted to WebFetch/WebSearch anyway, so there
  // is very little to watch. None for maintenance either — a ticker would
  // make the quiet turn loud.
  //
  // And none for a gateway schedule. Its text is held back unless it opts in
  // with the notify marker, but the status message never was — so a silent
  // hourly run still lit the phone with "⏺ working…" and then a "✓ done"
  // receipt under it, which is the notification the silence exists to avoid.
  // A schedule that has something to say says it in the reply.
  let status =
    group || item.quiet || item.schedName ? undefined : createStatus(chatKey);
  if (status) {
    statuses.set(chatKey, status);
  }
  try {
    if (status) await status.begin();
    if (isShuttingDown() || activeRecoveries.get(chatKey) !== recovery.id) return;
    // The attachment preamble goes in front of the group context, so the
    // files are the first thing the run reads about.
    const preamble = [
      preambleFor(item),
      attachmentPreamble(files ?? []),
      group ? takeGroupContext(chatKey) : "",
    ]
      .filter(Boolean)
      .join("\n\n");
    if (!item.recovery) patchRecovery(chatKey, recovery.id, { prompt: [preamble, message].filter(Boolean).join("\n\n") });
    const runningPromise = agent.run(chatKey, message || NO_CAPTION, preamble, {
      onEvent: (ev) => {
        const recoveryId = activeRecoveries.get(chatKey);
        if (recoveryId && ev.session_id && getChat(chatKey).recovery?.sessionId !== ev.session_id)
          patchRecovery(chatKey, recoveryId, { sessionId: ev.session_id });
        // A new turn on a run that already answered once — the CLI woke itself
        // for a finished background task, or was handed a second message. The
        // previous turn's status was collapsed into its receipt, so the
        // continuation needs a live one of its own, below the reply.
        if (
          !group &&
          !quietTurn.has(chatKey) &&
          ev.type === "system" &&
          ev.subtype === "init" &&
          status &&
          !status.active
        ) {
          status = createStatus(chatKey);
          statuses.set(chatKey, status);
          void status.begin();
        }
        status?.onEvent(ev);
      },
      onTurn: async (result, turn, pending) => {
        if (isShuttingDown()) return;
        markSteered(chatKey, result.answered);
        // A resumed thread answering "Prompt is too long" is dead: by the
        // time this text comes back the CLI's own rescue (auto-compact,
        // retry) has already failed, and nothing said to the thread can ever
        // land again. Trade the history for a working chat — drop the
        // pointer, say so, and run the message again from nothing (the
        // unshift after the run). Once by construction: the retry resumes no
        // session, so it cannot take this branch.
        if (
          resumingId &&
          turn === 1 &&
          result.isError &&
          /prompt is too long/i.test(result.text)
        ) {
          retryFresh = true;
          updateChat(chatKey, { sessionId: undefined });
          await sendTo(
            chatKey,
            "⚠ this thread outgrew the context window and can't be resumed " +
              `— starting it fresh (old transcript kept: ${resumingId.slice(0, 8)})`,
          );
          return;
        }
        // The turn's own wake-up request, applied before its reply goes out so
        // "next check at …" in the text is true by the time it is read. Only
        // what THIS turn asked for (WakeupTracker.take) — arming is not
        // re-affirmed turn to turn, so a spent wake-up can't come back.
        if (result.wakeup === "stop") cancelWakeup(chatKey);
        // A pinned run's wake-up inherits the pin (resuming, not fresh — the
        // follow-up continues the session that asked for it), so an intraday
        // "check back in an hour" lands in the schedule's own thread.
        else if (result.wakeup)
          armWakeup(chatKey, {
            ...result.wakeup,
            run: runOverrides && { ...runOverrides, fresh: false },
            schedName: item.schedName,
          });
        // Collapse the status before the answer lands, so the thread reads
        // status-receipt-then-answer rather than answer-then-a-stale-"working…".
        // The receipt says what is still outstanding, which is the difference
        // between an answer and an interim report.
        await status?.finish(
          !result.isError,
          pending.length ? `⏳ ${describeTasks(pending)}` : "",
        );
        // Every turn grows the transcript — wake-ups and hand-offs to parked
        // children most of all, since those are the runs that live for hours.
        // Checked before the quiet-turn return below, so a compact that
        // didn't help (or made things worse) is seen too.
        if (!group && !runOverrides) transcriptHealth(chatKey);
        // The maintenance turn's reply is bookkeeping, not conversation. Its
        // receipt is the health notice already sent; only a failure speaks.
        if (quietTurn.delete(chatKey) && !result.isError) return;
        // A turn with no words and nobody waiting on it — the CLI resuming
        // after a stale task notification ("continue from where you left
        // off") and finding nothing to say — gets no message. A bare banner
        // reading "(no result text)" is noise on a phone. A turn that answers
        // a real message still goes out, so silence never eats a reply.
        const unprompted = !awaitingReply.get(chatKey);
        // An empty intermediate turn has not answered the user. Preserve the
        // reaction and completion acknowledgment until an actual answer lands.
        if (!result.text.trim() && !result.isError) return;
        awaitingReply.set(chatKey, false);
        // A gateway schedule fires on a clock, not because anyone asked, so
        // its text ships only when it says so with the marker. An error still
        // speaks: a run that crashed cannot be trusted to have opted in, and
        // the whole point of the schedule is that a failure is not silent.
        const sched = scheduledRuns.get(chatKey);
        let delivered = result;
        if (sched && unprompted && !result.isError) {
          const marked = takeNotifyMarker(result.text);
          // Marker with nothing after it is silence too — "(no result text)"
          // under a banner is the notification with the news taken out.
          if (!marked.notify || !marked.text) {
            if (result.text)
              console.log(
                `schedule ${sched}: held back ${result.text.length} chars ` +
                  `from ${chatKey} (${marked.notify ? "marker, no text" : "unmarked"})`,
              );
            return;
          }
          delivered = { ...result, text: marked.text };
        }
        await deliver(chatKey, delivered, group, runOverrides);
        const recoveryId = activeRecoveries.get(chatKey);
        if (recoveryId) patchRecovery(chatKey, recoveryId, { pendingUserReply: false });
        completionCallbacks.get(chatKey)?.(!result.isError && Boolean(result.text.trim()));
        completionCallbacks.delete(chatKey);
        // If this turn parked the run and something is queued behind it, the
        // park is a chance to answer it — handleInbound only kicks drain for
        // the first message, so a second one that arrived during the last park
        // would otherwise wait out the whole run.
        if (isWaiting(chatKey) && queues.get(chatKey)?.length)
          void drain(chatKey);
      },
      onIdle: () => { if (queues.get(chatKey)?.length) void drain(chatKey); },
      onSelfWake: () => {
        // The parked child's own ScheduleWakeup timer fired in-process. The
        // gateway's persisted copy of that wake-up is spent — the wake turn's
        // onTurn re-arms if the model schedules another.
        cancelWakeup(chatKey);
      },
      onAbandon: (tasks, reason) => {
        // These die with the process, and nothing else in the thread would
        // ever say so — the last thing the chat heard was "I'll report back".
        void sendTo(
          chatKey,
          `⚠ gave up waiting on ${describeTasks(tasks)} ` +
            (reason === "timeout"
              ? `after ${formatDuration(config.background.waitMs)}`
              : `(${config.background.maxTurns}-turn limit)`) +
            " — it was stopped, not finished. Ask again to pick it back up.",
        );
      },
    }, runOverrides);
    startingRuns.delete(chatKey);
    const final = await runningPromise;
    stopped = Boolean(final.aborted);
    // A run that died mid-turn never reached onTurn, so nothing above has
    // collapsed its status. Left alone, the ticker keeps editing and rolling
    // "working…" messages for a process that is gone — which is what made a
    // !stop look like a run that wouldn't die.
    if (status?.active) await status.finish(false, final.aborted ? "stopped" : "");
    // And nothing has answered the message that started it. Say how it ended,
    // so the thread doesn't just go quiet (the old "claude exited 143").
    if (isShuttingDown()) return;
    if (final.aborted) await deliver(chatKey, final, group, runOverrides);
    else if (awaitingReply.get(chatKey)) await deliver(chatKey, {
      ...final, text: "The agent ended without an answer. Your message was not completed.", isError: true,
    }, group, runOverrides);
    // The dead-resume retry: the pointer is already cleared and the user
    // told, so put the message back at the head and let the finally's drain
    // run it again — this time with no session to resume.
    if (retryFresh) queue.unshift(item);
  } catch (err) {
    await status?.replace(`⚠ gateway error`);
    // Whatever this run still owes a reaction to. Undefined once a turn has
    // been delivered — that message already has its ✅ and is not this error's.
    react(chatKey, deliveryRefs.get(chatKey), config.reactions.error);
    await sendTo(chatKey, `⚠ gateway error: ${String(err)}`);
  } finally {
    if (!isShuttingDown()) {
      const recoveryId = activeRecoveries.get(chatKey);
      if (recoveryId) clearRecovery(chatKey, recoveryId);
    }
    activeRecoveries.delete(chatKey);
    startingRuns.delete(chatKey);
    drainingRuns.delete(chatKey);
    completionCallbacks.get(chatKey)?.(false);
    completionCallbacks.delete(chatKey);
    awaitingReply.delete(chatKey);
    statuses.delete(chatKey);
    deliveryRefs.delete(chatKey);
    scheduledRuns.delete(chatKey);
    // A quiet flag whose turn never ran (child died first) must not survive
    // to swallow some later, real reply.
    quietTurn.delete(chatKey);
    ownThreadRuns.delete(chatKey);
    if (!isShuttingDown()) settleSteered(chatKey, queue, stopped);
    if (queue.length) void drain(chatKey);
  }
}

// Transcript health: compact before a thread outgrows what a cold resume can
// rebuild. The cooldown and the last attempt are in-memory rather than
// persisted — after a restart the worst case is one repeated nudge, or one
// compaction offered to a thread that already had one.
const nudgedAt = new Map<string, number>();
const NUDGE_COOLDOWN_MS = 10 * 60_000;
/** Context tokens at the last compaction this chat was sent, so a thread that
 * compacts and keeps growing can be told apart from one compaction isn't
 * helping. */
const compactedAt = new Map<string, number>();

function transcriptHealth(chatKey: string): void {
  const chat = getChat(chatKey);
  const agent = backendFor(chatKey);
  const sessionId = threadOf(chat, agent.id).sessionId;
  if (!sessionId) return;
  // Zeroes for a backend that exposes no transcript on disk, which reads as
  // healthy — the right answer, since there is nothing this could act on.
  const { bytes, tokens } = agent.resumableSize(chat.cwd, sessionId);
  const { compactTokens, backstopBytes } = config.transcript;
  const overTokens = compactTokens > 0 && tokens >= compactTokens;
  const overBytes = backstopBytes > 0 && bytes >= backstopBytes;
  if (!overTokens && !overBytes) return;
  const last = nudgedAt.get(chatKey) ?? 0;
  if (Date.now() - last < NUDGE_COOLDOWN_MS) return;
  nudgedAt.set(chatKey, Date.now());

  // Always try. The old code declared a thread past saving above a byte cap and
  // only warned from then on, which is why nothing ever compacted twice — and
  // the premise was wrong anyway: those threads were well inside the window. If
  // a compaction genuinely no longer fits, the request fails and we are exactly
  // where warning alone would have left us, so there is nothing to protect by
  // not asking.
  //
  // It goes through the ordinary queue, so it hands off to a parked child —
  // trimming the live thread, where the bloat actually accumulates — or spawns
  // a short resume of its own.
  const previous = compactedAt.get(chatKey);
  compactedAt.set(chatKey, tokens);
  enqueueScheduled(chatKey, { body: "/compact", quiet: true });

  const size = overTokens
    ? `~${Math.round(tokens / 1000)}k tokens`
    : `~${(bytes / 1048576).toFixed(1)}MB of transcript`;
  // A previous compaction that bought nothing — the thread is right back where
  // it was, or higher — means this one probably won't either. Worth saying,
  // because !clear is then the move and the window for it is still open.
  if (previous !== undefined && tokens >= previous * 0.95) {
    void sendTo(
      chatKey,
      `⚠ this thread is at ${size} and the last compaction didn't shrink it. ` +
        "Trying again, but if the next message can't resume it'll start " +
        "fresh — !clear at a good break is the safer exit.",
    );
    return;
  }
  void sendTo(
    chatKey,
    `⚙ thread is at ${size} — compacting in the background to keep it resumable`,
  );
}

/**
 * One turn's answer, out to the chat.
 *
 * Called once per turn rather than once per run: a run that parks on
 * background work answers now ("build started") and again when it wakes, and
 * both are ordinary replies. The ✅ goes on whichever message asked — a
 * wake-up answers nobody's message and reacts to nothing.
 */
async function deliver(
  chatKey: string,
  result: RunResult,
  group: boolean,
  run?: RunOverrides,
): Promise<void> {
  const ref = deliveryRefs.get(chatKey);
  if (ref !== undefined) {
    react(
      chatKey,
      ref,
      result.isError ? config.reactions.error : config.reactions.done,
    );
    // Spent: the next turn is either a wake-up (nobody's message) or a message
    // that will set its own.
    deliveryRefs.set(chatKey, undefined);
  }
  reactSteered(chatKey, result.isError);
  // A group reply is just an answer in a conversation — the cwd/session/auto
  // banner is workspace bookkeeping and means nothing to the other people in
  // the room, so it stays on the 1:1 surface.
  // Only a 1:1 honours a send marker. In a group the members are not on the
  // personal allowlist and claude has no filesystem there anyway — but the
  // marker is parsed from text, and text is the one thing a room can steer.
  const text = result.text.trim() ? result.text : "The agent ended without an answer.";
  const outbound =
    config.attachments.enabled && !group
      ? extractSendMarkers(text)
      : { text, files: [], problems: [] };

  if (group) {
    await sendReply(chatKey, `${result.isError ? "⚠ " : ""}${outbound.text}`);
  } else {
    const chat = getChat(chatKey);
    // A pinned run's banner names ITS thread — cwd, session slot, and the
    // session id the run actually produced — not wherever the chat points.
    const prefix = replyPrefix(
      run?.cwd ?? chat.cwd,
      run ? result.sessionId : chat.sessionId,
      chatMode(chatKey),
      run?.session ?? sessionName(chat),
    );
    await sendReply(
      chatKey,
      `${prefix}${result.isError ? " ⚠" : ""}\n${outbound.text}`,
    );
  }
  // After the text, so the words arrive first on a slow link.
  for (const file of outbound.files) {
    const err = await sendFileTo(chatKey, file);
    if (err) outbound.problems.push(`⚠ couldn't send ${file}: ${err}`);
  }
  if (outbound.problems.length)
    await sendTo(chatKey, outbound.problems.join("\n"));
}

/** The chat's permission stance, for the banner and !status. Empty string is
 * the default one: prompt over chat before anything mutates. */
function chatMode(chatKey: string): string {
  const chat = getChat(chatKey);
  if (chat.plan) return "plan";
  if (!autoActive(chat)) return "";
  // Show what's left, so the banner on every reply is also the countdown.
  return chat.autoUntil
    ? `auto ${formatDuration(chat.autoUntil - Date.now())}`
    : "auto";
}

/** `30m`, `2h`, `90` (minutes). Null when it isn't a duration at all. */
export function parseDuration(arg: string): number | null {
  const m = /^(\d+)\s*(m|min|h|hr|hour)?s?$/i.exec(arg.trim());
  if (!m) return null;
  const n = Number(m[1]);
  if (!n) return null;
  const unit = (m[2] ?? "m").toLowerCase();
  const ms = unit.startsWith("h") ? n * 3_600_000 : n * 60_000;
  // A day of unattended root is not a time box; refuse rather than pretend.
  return ms > 86_400_000 ? null : ms;
}

/** Coarse on purpose — "1h20m left" is what you want to read on a phone. */
export function formatDuration(ms: number): string {
  const mins = Math.max(1, Math.round(ms / 60_000));
  if (mins < 60) return `${mins}m`;
  const h = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem ? `${h}h${rem}m` : `${h}h`;
}

// Returns whatever the last sendTo did — the `return sendTo(...)` shape below
// is how each case says "reply and stop", and the handle it hands back is of no
// interest to the caller.
async function handleCommand(chatKey: string, body: string): Promise<unknown> {
  const [cmd, ...rest] = body.split(/\s+/);
  const arg = rest.join(" ");
  // Everything after the command verbatim — `!bash` needs the original
  // spacing, quoting and newlines, which the split above flattens.
  const rawArg = body.slice(cmd.length).trim();
  const chat = getChat(chatKey);
  // Most commands are about one agent's thread, model, or capabilities, so
  // they all read the same resolved backend rather than each looking it up.
  const agent = backendFor(chatKey);
  // What this agent can actually do for this chat. Two of these (model,
  // effort) depend on what an ACP agent advertised on its last session, so it
  // is a call rather than a field.
  const supports = agent.supportsFor(chatKey);

  // Escalation needs a code entered in the last `unlock.freshMs`, not merely an
  // open session. `!bash` is a shell with no model in the loop and `!auto` is a
  // standing grant to run anything unprompted — both are worth re-asking "are
  // you actually holding the phone?" for, which a window that slid open hours
  // ago does not answer. `!auto off` is exempt: turning a grant OFF is never
  // the thing to gate.
  const escalating =
    cmd === "!bash" || (cmd === "!auto" && arg !== "off" && arg !== "");
  if (escalating && !isFresh(chatKey)) {
    return sendTo(
      chatKey,
      `🔒 ${cmd} needs a fresh code — send your 6 digits, then repeat the command ` +
        `(valid ${Math.round(config.unlock.freshMs / 1000)}s)`,
    );
  }

  switch (cmd) {
    case "!lock":
      // The panic button, and the reason the unlock notice tells you about it:
      // if a 🔓 lands on your phone and it wasn't you, this is the reply.
      lock(chatKey);
      return sendTo(
        chatKey,
        unlockEnabled()
          ? "🔒 locked — the next message needs a code"
          : "unlock is not configured (no TOTP secret), so there is nothing to lock",
      );
    case "!unlock":
      // Bare `!unlock` inside an open session re-stamps freshness, so the
      // shape "code, then !bash" also works as "!unlock, code, !bash".
      return sendTo(
        chatKey,
        !unlockEnabled()
          ? "unlock is not configured (no TOTP secret)"
          : "send your 6-digit code as its own message",
      );
    case "!new":
    case "!clear": {
      forgetRecovery(chatKey);
      // Drops the session pointer, so the next message starts a run with no
      // history. The old transcript stays on the PVC under ~/.claude — this
      // forgets it, it doesn't delete it, and `!resume <id>` can still reach it.
      //
      // A live run dies with the pointer. Left alone, a parked child
      // resurrects the thread — drain() hands the next message to it, full
      // old context — and the clear lands one message late, on the reply that
      // needed that context. A pending wake-up goes too: fired after a clear
      // it would land in a fresh thread with nothing behind its prompt.
      const killed = [
        stop(chatKey) ? "stopped its run" : "",
        cancelWakeup(chatKey) ? "cancelled its wake-up" : "",
      ].filter(Boolean);
      // Only the ACTIVE agent's thread. The others are parked conversations
      // this chat can still switch back to, and clearing them all from a
      // command that says "history cleared" would be a much bigger promise
      // than the one the user made.
      updateChat(
        chatKey,
        threadPatch(chat, agent.id, { sessionId: undefined }),
      );
      return sendTo(
        chatKey,
        `✓ ${agent.label} history cleared` +
          `${killed.length ? ` (${killed.join(", ")})` : ""}` +
          " — next message starts fresh",
      );
    }
    case "!agent": {
      const names = allBackends()
        .map((b) => b.id)
        .join("|");
      if (!arg)
        return sendTo(
          chatKey,
          `agent: ${agent.label} (${agent.id})\n` +
            `usage: !agent ${names}\n` +
            "each keeps its own thread — switching back resumes where you left off",
        );
      const next = backendById(arg);
      if (!next) return sendTo(chatKey, `unknown agent — try !agent ${names}`);
      if (next.id === agent.id)
        return sendTo(chatKey, `already on ${next.label}`);
      // A run belonging to the OLD agent is stopped rather than orphaned: its
      // replies would arrive in a chat that has moved on, and its permission
      // prompts would be answered against the wrong conversation.
      const stopped = stop(chatKey) ? " (stopped the run in flight)" : "";
      updateChat(chatKey, { backend: next.id });
      const t = threadOf(getChat(chatKey), next.id);
      return sendTo(
        chatKey,
        `✓ ${next.label}${stopped} — ` +
          (t.sessionId ? "resuming your thread" : "starting fresh"),
      );
    }
    case "!model": {
      // The guard that was missing, and whose absence made this whole command
      // a lie on the ACP backends: it wrote the value, said "applies to the
      // next message", and nothing ever read it back.
      if (!supports.model)
        return sendTo(
          chatKey,
          `${agent.label} does not offer a model choice over ACP — it runs ` +
            "whatever its own config selects.",
        );
      const fallback = agent.defaultModel;
      const current = threadOf(chat, agent.id).model ?? fallback;
      // What the AGENT says it accepts, asked at its last session. Empty means
      // we have not seen one yet (or, for muse, that it has not refreshed its
      // catalogue from the host because nothing has logged in) — in which case
      // a value is taken on trust and the next run is the judge.
      const { values: choices } = agent.choicesFor(chatKey, "model");
      const known = choices.map((c) => c.value);

      if (!arg) {
        const list = choices.length
          ? choices
              .map(
                (c) =>
                  `${c.value === current ? "▸" : " "} ${c.value}` +
                  (c.name && c.name !== c.value ? ` — ${c.name}` : ""),
              )
              .join("\n")
          : Object.keys(agent.models).length
            ? Object.entries(agent.models)
                .map(([alias, id]) => `${alias} — ${id}`)
                .join("\n") + "\nusage: !model <alias>|<model-id>|default"
            : `usage: !model <model-id>|default\n` +
              "(this agent's list appears after its first message)";
        return sendTo(
          chatKey,
          `model: ${current} (${agent.label} default ${fallback})\n${list}`,
        );
      }
      if (arg === "default") {
        updateChat(chatKey, threadPatch(chat, agent.id, { model: undefined }));
        return sendTo(chatKey, `✓ model back to default (${fallback})`);
      }
      // Aliases are the active agent's — "opus" means nothing to codex. claude
      // keeps a small alias map; an ACP agent has none, because it tells us its
      // real catalogue instead.
      const model = agent.models[arg] ?? arg;
      // Rejected HERE when we know the list, rather than at the next run, so
      // the answer arrives while you are still looking at the phone. Unknown
      // list ⇒ accept; the run validates and fails loudly if it was wrong.
      if (known.length && !known.includes(model))
        return sendTo(
          chatKey,
          `${agent.label} does not offer ${model}. Available:\n` +
            known.map((v) => `· ${v}`).join("\n"),
        );
      updateChat(chatKey, threadPatch(chat, agent.id, { model }));
      return sendTo(
        chatKey,
        `✓ ${agent.label} model ${model} (applies to the next message)`,
      );
    }
    case "!effort": {
      if (!supports.effort)
        return sendTo(
          chatKey,
          `${agent.label} offers no reasoning-effort setting here.\n` +
            "!agent claude to use it.",
        );
      // Not Claude-only any more: muse advertises a `thought_level` config
      // option (none…ultra), so the levels on offer are the agent's, and
      // claude's fixed list is the fallback for the one backend with a flag
      // instead of a catalogue.
      const { values: offered } = agent.choicesFor(chatKey, "effort");
      const levels = offered.length ? offered.map((o) => o.value) : EFFORT_LEVELS;
      if (!arg)
        return sendTo(
          chatKey,
          `effort: ${chat.effort ?? config.effort} (default ${config.effort})\n` +
            `usage: !effort ${levels.join("|")}|default`,
        );
      if (arg === "default") {
        updateChat(chatKey, { effort: undefined });
        return sendTo(chatKey, `✓ effort back to default (${config.effort})`);
      }
      if (!levels.includes(arg))
        return sendTo(chatKey, `usage: !effort ${levels.join("|")}`);
      updateChat(chatKey, { effort: arg });
      return sendTo(chatKey, `✓ ${agent.label} effort ${arg}`);
    }
    case "!verbose":
    case "!verbosity": {
      // How much of the run you want to watch. Takes effect on the next
      // message: the status message of a run already going was paced when it
      // was sent, and re-pacing it mid-run would spend its edit budget faster
      // than the message it is written on can afford.
      const current = chat.verbosity ?? config.progress.verbosity;
      const usage = `usage: !verbose ${VERBOSITY_LEVELS.join("|")}|default`;
      if (!arg)
        return sendTo(
          chatKey,
          `verbosity: ${current} — ${describeVerbosity(current)} ` +
            `(default ${config.progress.verbosity})\n` +
            usage,
        );
      if (arg === "default") {
        updateChat(chatKey, { verbosity: undefined });
        return sendTo(
          chatKey,
          `✓ verbosity back to default (${config.progress.verbosity} — ` +
            `${describeVerbosity(config.progress.verbosity)})`,
        );
      }
      if (!VERBOSITY_LEVELS.includes(arg)) return sendTo(chatKey, usage);
      updateChat(chatKey, { verbosity: arg });
      return sendTo(
        chatKey,
        `✓ verbosity ${arg} — ${describeVerbosity(arg)} ` +
          `(applies to the next message)`,
      );
    }
    case "!resume": {
      // With no id: the newest session THIS agent left on disk for this cwd —
      // the cross-surface handoff from a /term or Happy session. An agent that
      // keeps no discoverable transcript says so rather than silently finding
      // claude's.
      const id = arg || agent.latestSessionId(chat.cwd);
      if (!id)
        return sendTo(
          chatKey,
          `no ${agent.label} sessions found for ${chat.cwd}` +
            (arg ? "" : " — pass an id, or !agent to switch"),
        );
      updateChat(chatKey, threadPatch(chat, agent.id, { sessionId: id }));
      return sendTo(
        chatKey,
        `✓ resuming ${id.slice(0, 8)} in ${chat.cwd} (${agent.label})`,
      );
    }
    case "!cwd": {
      if (!arg) return sendTo(chatKey, `cwd: ${chat.cwd}`);
      const target = path.resolve(
        arg.startsWith("/") ? arg : path.join(config.codeRoot, arg),
      );
      // Containment before existence: a scoped instance should say the same
      // thing about /etc/shadow whether or not it is there.
      if (!isWithinCwdRoots(target))
        return sendTo(
          chatKey,
          `⚠ ${target} is outside this instance's allowed directories ` +
            `(${config.cwdRoots.join(", ")})`,
        );
      if (!fs.existsSync(target))
        return sendTo(chatKey, `⚠ no such directory: ${target}`);
      // Every agent's pointer goes, not just the active one: a session id is
      // bound to the directory it ran in, so a parked codex thread resumed
      // after a !cwd would be resuming somewhere else entirely.
      updateChat(chatKey, {
        cwd: target,
        sessionId: undefined,
        backends: Object.fromEntries(
          Object.entries(chat.backends ?? {}).map(([id, t]) => [
            id,
            { ...t, sessionId: undefined },
          ]),
        ),
      });
      return sendTo(chatKey, `✓ cwd ${target} (sessions cleared)`);
    }
    case "!auto": {
      // Disabled instances refuse even `!auto off`, so the reply never implies
      // the mode exists here and is merely currently unset.
      if (!config.autoEnabled)
        return sendTo(
          chatKey,
          "⚠ auto mode is disabled on this instance — mutations always prompt",
        );
      if (arg === "off") {
        updateChat(chatKey, { auto: false, autoUntil: undefined });
        return sendTo(chatKey, "✓ auto mode off — mutations will prompt");
      }
      // A duration is the recommended form. This pod is cluster-admin with
      // root on every node, and `!auto on` is a standing grant that outlives
      // the reason it was given — a phone left unlocked inherits it.
      const ms = arg === "on" ? 0 : parseDuration(arg);
      if (ms === null)
        return sendTo(
          chatKey,
          "usage: !auto <30m|2h> · !auto on (no expiry) · !auto off",
        );
      const autoUntil = ms ? Date.now() + ms : undefined;
      // Auto and plan are opposite answers to the same question, so setting
      // one clears the other (see !plan).
      updateChat(chatKey, { auto: true, autoUntil, plan: false });
      return sendTo(
        chatKey,
        `⚡ auto mode ON — tools run without asking, ` +
          (autoUntil ? `for ${formatDuration(ms)}` : "until !auto off") +
          (chat.plan ? " (plan off)" : ""),
      );
    }
    case "!plan": {
      // Bare `!plan` turns it on: on a phone the whole value is typing four
      // characters before a question you don't want acted on.
      const on = arg === "" || arg === "on";
      if (!on && arg !== "off") return sendTo(chatKey, "usage: !plan [on|off]");
      // Plan mode is `--permission-mode plan`, a Claude Code flag. Over ACP
      // there is no equivalent, and pretending otherwise would leave a chat
      // believing edits were off while the agent made them.
      if (on && !supports.plan)
        return sendTo(
          chatKey,
          `plan mode is a Claude Code flag — ${agent.label} has no equivalent here.\n` +
            "!agent claude to use it.",
        );
      // Clearing auto is the point, not a side effect — "don't touch anything"
      // and "don't ask before touching" cannot both be the rule.
      updateChat(chatKey, { plan: on, auto: on ? false : chat.auto });
      return sendTo(
        chatKey,
        on
          ? "📋 plan mode ON — claude researches and proposes, no edits" +
              (chat.auto ? " (auto off)" : "")
          : "✓ plan mode off",
      );
    }
    case "!bash": {
      if (!config.bash.enabled)
        return sendTo(chatKey, "⚠ !bash is disabled (messaging.bash.enabled)");
      // Not in a group, for the same reason approvals aren't: the room reads
      // every byte, and the room's members are not on the personal allowlist.
      if (isGroupChat(chatKey))
        return sendTo(chatKey, "⚠ !bash is not available in group chats");
      if (!rawArg) return sendTo(chatKey, "usage: !bash <command>");
      if (isBashRunning(chatKey))
        return sendTo(chatKey, "⚠ a !bash is already running — !stop to kill");
      const result = await runBash(chatKey, rawArg, chat.cwd);
      const status =
        result.code === 0 ? "" : ` (exit ${result.code ?? "killed"})`;
      return sendReply(chatKey, `$ ${rawArg}${status}\n${result.text}`);
    }
    case "!usage": {
      // Counted by reading ~/.claude/projects transcripts, because nothing else
      // counts a subscription's spend. The other agents keep no equivalent this
      // can read, so the number would silently be claude's alone.
      if (!supports.usage)
        return sendTo(
          chatKey,
          `!usage reads Claude Code's transcripts — there is no ${agent.label} ` +
            "equivalent to count. !agent claude for claude's spend.",
        );
      const days = Number(arg);
      const window =
        Number.isFinite(days) && days > 0 ? Math.min(days, 90) : config.usageDays;
      // Scanning transcripts takes a moment on a busy workspace; say so rather
      // than leave the chat silent.
      await sendTo(chatKey, `reading usage for the last ${window}d…`);
      return sendTo(chatKey, await usageReport(window));
    }
    case "!stop": {
      // `!stop <lane>` is the only way to reach a schedule's run from here —
      // a bare !stop is about this chat's own thread and leaves it alone.
      const lanes = lanesFor(chatKey);
      if (arg) {
        if (!lanes.includes(arg))
          return sendTo(
            chatKey,
            lanes.length
              ? `no schedule lane "${arg}" — try ${lanes.join(", ")}`
              : "usage: !stop (no schedules report here)",
          );
        const key = laneKey(chatKey, arg);
        forgetRecovery(key);
        const killed = [
          stop(key) ? `${arg} run` : "",
          cancelWakeup(key) ? `${arg} wake-up` : "",
        ].filter(Boolean);
        return sendTo(
          chatKey,
          killed.length
            ? `✓ stopped ${killed.join(" + ")} (the schedule itself stays armed)`
            : `nothing running in ${arg}`,
        );
      }
      // Also the no-model lever on a wake-up loop: the polite way out is the
      // model calling ScheduleWakeup with stop, but the impolite way must not
      // require a model that is misbehaving to cooperate.
      forgetRecovery(chatKey);
      const killed = [
        stop(chatKey) ? agent.label.toLowerCase() : "",
        stopBash(chatKey) ? "bash" : "",
        cancelWakeup(chatKey) ? "scheduled wake-up" : "",
      ].filter(Boolean);
      const busy = lanes.filter((l) => isRunning(laneKey(chatKey, l)));
      return sendTo(
        chatKey,
        (killed.length ? `✓ stopped ${killed.join(" + ")}` : "nothing running") +
          (busy.length
            ? ` (left ${busy.join(", ")} alone — !stop ${busy[0]} to stop it)`
            : ""),
      );
    }
    case "!use": {
      if (!arg)
        return sendTo(
          chatKey,
          `session: ${sessionName(threadOf(chat, agent.id))} (${agent.label})\n` +
            "usage: !use <name> — switch or start a thread",
        );
      // One word, so a name can't be confused with the rest of a command.
      const name = arg.split(/\s+/)[0];
      if (!/^[\w-]{1,24}$/.test(name))
        return sendTo(chatKey, "usage: !use <name> (letters, digits, - or _)");
      // Threads are per agent, so "api" under codex is not "api" under claude.
      const { resumed } = switchSession(chatKey, agent.id, name);
      return sendTo(
        chatKey,
        resumed
          ? `✓ back on "${name}" — it picks up where it left off`
          : `✓ started "${name}" — a fresh thread; the old one is parked`,
      );
    }
    case "!sessions": {
      const lines = listSessions(threadOf(chat, agent.id)).map(
        (s) =>
          `${s.current ? "▸" : " "} ${s.name}` +
          (s.sessionId ? ` · ${s.sessionId.slice(0, 6)}` : " · (new)"),
      );
      return sendTo(
        chatKey,
        [
          `${agent.label} threads:`,
          ...lines,
          "!use <name> to switch or start one",
        ].join("\n"),
      );
    }
    case "!more": {
      const rest = takeOverflow(chatKey);
      if (!rest) return sendTo(chatKey, "nothing more to show");
      // Back through sendReply, so a remainder that is itself too long leaves
      // its own remainder and !more just keeps working.
      return sendReply(chatKey, rest);
    }
    case "!jobs":
      return sendTo(chatKey, jobsFor(chatKey).slice(0, 20).map(describeJob).join("\n") || "no tracked jobs");
    case "!tasks": {
      const tasks = nativeTasksFor(chatKey);
      const active = tasks.filter(isActiveTask);
      const recent = tasks.filter((task) => !isActiveTask(task));
      const shown = arg === "all" ? tasks.slice(0, 30) : [...active, ...recent.slice(0, 5)];
      return sendReply(chatKey, shown.length
        ? `${active.length} active · ${recent.length} finished/interrupted\n` +
          shown.map(describeNativeTask).join("\n") + "\n!task @id for details · !tasks all for history"
        : "no recorded CLI tasks");
    }
    case "!task": {
      const [id, action] = arg.split(/\s+/);
      try {
        const task = findNativeTask(chatKey, id ?? "");
        if (!action) return sendReply(chatKey, taskDetails(task));
        if (action !== "cancel" && action !== "resume") return sendTo(chatKey, "usage: !task @id [cancel|resume]");
        if (action === "resume" && isActiveTask(task)) return sendTo(chatKey, "Task is still active; resuming it would duplicate work.\n" + describeNativeTask(task));
        if (action === "cancel" && !isActiveTask(task)) return sendTo(chatKey, "Task is already stopped.\n" + describeNativeTask(task));
        if (!task.cwd) return sendTo(chatKey, "This older task record has no originating directory; open its conversation before resuming it.");
        enqueueScheduled(task.chatKey, { body: taskActionPrompt(task, action), source: "task",
          run: { agent: "claude", cwd: task.cwd, session: task.session, resumeId: task.sessionId } });
        return sendTo(chatKey, `${action === "cancel" ? "Cancellation" : "Resume"} request queued for @${id.replace(/^@/, "")} in its originating conversation.`);
      } catch (error) { return sendTo(chatKey, String(error)); }
    }
    case "!job": {
      const [id, action] = arg.split(/\s+/);
      try {
        const job = findJob(chatKey, id);
        if (action === "cancel") {
          cancelJob(job);
          return sendTo(chatKey, `Cancellation requested for ${job.id.slice(0, 8)}; !job ${job.id.slice(0, 8)} shows the outcome.`);
        }
        if (action === "report") {
          retryJobReport(job);
          return sendTo(chatKey, `Report queued for ${job.id.slice(0, 8)}; the command will not be rerun.`);
        }
        if (action) return sendTo(chatKey, "usage: !job <id> [cancel|report]");
        return sendReply(chatKey, `${describeJob(job)}\ncwd: ${job.cwd}\n${jobLog(job) || "(no output yet)"}`);
      } catch (error) { return sendTo(chatKey, String(error)); }
    }
    case "!status": {
      const q = queues.get(chatKey)?.length ?? 0;
      const wake = pendingWakeup(chatKey);
      return sendTo(
        chatKey,
        [
          ...(wake
            ? [`wake-up: in ${formatDuration(wake.at - Date.now())} (!stop cancels)`]
            : []),
          ...scheduleStatus().map(
            (s) =>
              `schedule ${s.name}: ` +
              (s.next ? `next in ${formatDuration(s.next.getTime() - Date.now())}` : "never"),
          ),
          // Schedules run in lanes of their own, so this chat's state line
          // below never describes them. Only a lane with something going on
          // is worth a line.
          ...lanesFor(chatKey).flatMap((lane) => {
            const key = laneKey(chatKey, lane);
            const laneWake = pendingWakeup(key);
            const laneQ = queues.get(key)?.length ?? 0;
            const parts = [
              isWaiting(key) ? "parked" : isRunning(key) ? "running" : "",
              laneWake
                ? `wake-up in ${formatDuration(laneWake.at - Date.now())}`
                : "",
              laneQ ? `${laneQ} queued` : "",
            ].filter(Boolean);
            return parts.length
              ? [`lane ${lane}: ${parts.join(", ")} (!stop ${lane})`]
              : [];
          }),
          ...nativeTasksFor(chatKey).filter(isActiveTask).map(describeNativeTask),
          `jobs: ${jobsFor(chatKey).length} tracked (!jobs; !job <id> [cancel])`,
          `cwd: ${chat.cwd}`,
          `agent: ${agent.label}${
            allBackends().length > 1 ? " (!agent to switch)" : ""
          }`,
          `session: ${sessionName(threadOf(chat, agent.id))} · ${
            threadOf(chat, agent.id).sessionId ?? "(none)"
          }`,
          `model: ${threadOf(chat, agent.id).model ?? agent.defaultModel}` +
            (supports.effort
              ? ` · effort: ${chat.effort ?? config.effort}`
              : ""),
          `verbosity: ${chat.verbosity ?? config.progress.verbosity} (${describeVerbosity(
            chat.verbosity ?? config.progress.verbosity,
          )})`,
          isGroupChat(chatKey)
            ? `group: tools limited to ${config.groups.allowedTools}`
            : `mode: ${chatMode(chatKey) || "prompt on mutations"}`,
          ...(isGroupChat(chatKey) ? [] : [unlockSummary(chatKey)]),
          // "running" and "parked" are different answers to "why am I
          // waiting?" — parked means it already replied and is holding an
          // open process for a background task to report.
          `state: ${
            isWaiting(chatKey)
              ? `parked on ${describeTasks(waitingOn(chatKey))}`
              : isRunning(chatKey)
                ? "running"
                : "idle"
          }${q ? `, ${q} queued` : ""}` +
            (isBashRunning(chatKey) ? ", bash running" : "") +
            (overflowSize(chatKey) ? `, ${overflowSize(chatKey)} chars unsent (!more)` : ""),
        ].join("\n"),
      );
    }
    case "!help":
      return sendTo(
        chatKey,
        "!new/!clear · !resume [id] · !cwd <repo|path> · !auto on|off · " +
          "!plan [on|off] · !model <name> · !effort <level> · !stop · !status\n" +
          "Schedules run in their own lanes — !stop and !clear don't touch " +
          "them; !stop <lane> does (!status names them)\n" +
          `!agent ${allBackends()
            .map((b) => b.id)
            .join("|")} — switch coding agent; each keeps its own thread\n` +
          "!auto takes a duration too: !auto 30m, !auto 2h\n" +
          `!verbose ${VERBOSITY_LEVELS.join("|")} — how often the status ` +
          "message redraws while a run is going (quiet sends none)\n" +
          "!more shows the rest of a reply that was cut short\n" +
          "!use <name> / !sessions — several threads in one chat\n" +
          "!bash <cmd> shell in the current cwd, no model · !usage [days] tokens\n" +
          "!jobs / !job <id> [cancel] — durable jobs, logs, and explicit cancellation. !stop stops the conversation, not these jobs.\n" +
          "!tasks [all] / !task @id [cancel|resume] — agent progress, details and recovery\n" +
          "!lock locks the chat now; a 6-digit code unlocks it. !bash and !auto " +
          "need a code from the last few minutes\n" +
          "During a permission prompt: 1 allow · 2 deny · 3 allow all like it\n" +
          "A ❓ question takes a number or your own words · a 📋 plan takes " +
          "1 to approve, or say what to change",
      );
    default:
      return sendTo(chatKey, `unknown command ${cmd} — try !help`);
  }
}

/**
 * Allowlist gate. Logs (rate-limited) and drops anything unknown.
 *
 * Takes several identifiers because one sender can arrive under more than one —
 * but the callers pass only the ones that AUTHENTICATE (identity.ts): a Signal
 * ACI, or the WhatsApp JID the session is with. Phone numbers and the server's
 * alias fields are filtered out before they get here, because a match on ANY
 * identifier admits the sender and the weakest id would otherwise be the gate.
 */
export function matchesAllowlist(
  sender: string | string[],
  allowed: string[],
): boolean {
  const ids = (Array.isArray(sender) ? sender : [sender]).filter(Boolean);
  return ids.some((id) => allowed.includes(id));
}

/**
 * `logIds` is what gets printed on a drop — everything the envelope said about
 * the sender, including the identifiers that are not allowed to authenticate.
 * Without it, "dropped message from" for a sender who sent only a phone number
 * would print nothing at all.
 */
export function isAllowed(
  sender: string | string[],
  allowed: string[],
  logIds?: string[],
): boolean {
  const ids = (Array.isArray(sender) ? sender : [sender]).filter(Boolean);
  if (matchesAllowlist(ids, allowed)) return true;
  if (droppedLog++ % 20 === 0)
    console.warn(
      `dropped message from non-allowlisted sender ` +
        `${(logIds ?? ids).join(" / ") || "(unidentified)"}`,
    );
  return false;
}
