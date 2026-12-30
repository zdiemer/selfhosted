import os from "node:os";
import path from "node:path";

function envList(name: string): string[] {
  return (process.env[name] ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function envInt(name: string, fallback: number): number {
  const n = Number(process.env[name]);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

/** One of a fixed set, or the fallback. A typo in a chart value should cost the
 * setting and say so, not take the gateway down or silently mean something. */
function envEnum(name: string, allowed: string[], fallback: string): string {
  const v = (process.env[name] ?? "").trim();
  if (!v) return fallback;
  if (!allowed.includes(v)) {
    console.error(
      `config: ${name}=${v} is not one of ${allowed.join("|")}; using ${fallback}`,
    );
    return fallback;
  }
  return v;
}

/** Like envInt, but 0 is a meaningful value ("off") rather than a typo. */
function envIntOrZero(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;
  const n = Number(raw);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
}

const home = process.env.HOME ?? os.homedir();

/** One recurring gateway-fired run (values.yaml messaging.schedules). The
 * gateway owns the timer, so unlike a ScheduleWakeup chain nothing depends on
 * the model remembering to re-arm and nothing dies with a redeploy. */
export interface ScheduleSpec {
  name: string;
  /** Five-field cron, evaluated in `timezone`. */
  cron: string;
  timezone?: string;
  /** Which transport's owner 1:1 the run belongs to (reply, approvals,
   * banner). The owner is the first configured allowed sender. */
  surface?: "signal" | "whatsapp";
  /** Working directory for the run; defaults to the chat's current cwd. */
  cwd?: string;
  /** Named session slot the run is pinned to. The run resumes THIS session
   * (not whatever the chat currently points at) and its new session ids land
   * back in the same slot — a schedule never hijacks the thread you are
   * typing in. */
  session?: string;
  /** Start a fresh session every firing instead of resuming the slot. The
   * newest id still lands in the slot, so `!use <session>` reaches it. */
  fresh?: boolean;
  prompt: string;
  model?: string;
  effort?: string;
}

/** Exported for tests. Invalid entries are dropped loudly rather than taking
 * the gateway down: a bad schedule in values.yaml should cost that schedule,
 * not the whole messaging surface. */
export function parseSchedules(raw: string | undefined): ScheduleSpec[] {
  if (!raw?.trim()) return [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    console.error("config: GW_SCHEDULES is not valid JSON; ignoring");
    return [];
  }
  if (!Array.isArray(parsed)) {
    console.error("config: GW_SCHEDULES must be a JSON array; ignoring");
    return [];
  }
  const out: ScheduleSpec[] = [];
  for (const entry of parsed) {
    const s = entry as Partial<ScheduleSpec>;
    if (
      typeof s.name !== "string" ||
      typeof s.cron !== "string" ||
      typeof s.prompt !== "string" ||
      !s.name.trim() ||
      !s.cron.trim() ||
      !s.prompt.trim()
    ) {
      console.error(
        `config: schedule entry missing name/cron/prompt, dropped: ${JSON.stringify(entry)}`,
      );
      continue;
    }
    if (out.some((o) => o.name === s.name)) {
      console.error(`config: duplicate schedule name ${s.name}, dropped`);
      continue;
    }
    out.push(s as ScheduleSpec);
  }
  return out;
}

// Appended to Claude Code's own system prompt (--append-system-prompt), not a
// replacement — the default one is what teaches it the tools it has.
/** Claude-only: the gateway parks a claude run on its background tasks and
 * wakes it when they report. Nothing does that for an ACP agent, so acpSystemPrompt()
 * swaps this paragraph for ACP_FOREGROUND. */
export const BACKGROUND_PARAGRAPH = `For long shell jobs (builds, tests, migrations), use mcp__gw__job_start rather than Bash run_in_background. The gateway gives the job a persistent ID, logs, explicit cancellation, and a completion event back to this conversation. You may end your turn after reporting its ID. The detached worker survives your conversation ending; a container restart marks it interrupted, not successful, and never reruns it automatically. Supply a checkpoint file path when useful and make the command maintain progress and safe resume instructions there. Inspect job_read and the checkpoint before resuming interrupted work. The user can inspect !jobs and !job <id> [cancel]. CLI-managed subagents still depend on this process: instruct each to save a checkpoint (files changed, tests run, next steps) and report its transcript/agent ID. !tasks lists short task aliases and progress; !task @alias shows details and supports cancel/resume. Use mcp__gw__task_list and mcp__gw__task_read to inspect persisted task status and checkpoints. Resume an interrupted agent only after inspecting its checkpoint and verifying no original worker is still running. Don't background something that takes seconds.`;

/** The ACP replacement. Written as an instruction to WAIT, not merely the
 * absence of a promise: codex's exec_command yields long commands back to the
 * model by design, and told nothing it says "running in the background, I'll
 * report back" and ends the turn — at which point the gateway kills codex-acp
 * and the job with it, and the report never comes. */
export const ACP_FOREGROUND = `Nothing wakes you after your turn ends, and any command still running when you end it is killed. So never end a turn with work in progress: when a command yields before it finishes, keep polling it until it exits, then reply with the result. Never say you will report back later — the reply you end the turn with is the last thing sent until they write again.`;

const DEFAULT_SYSTEM_PROMPT = `You are reachable over Signal and WhatsApp rather than a terminal. Your reply is delivered as chat messages on a phone, often on a slow or intermittent connection.

Write plain text. Markdown is not rendered here: asterisks, backticks, and pound signs arrive as literal characters, so skip bold, italics, headers, code fences, and bullet syntax. For a list, use short lines. For a command or path, write it inline.

Lead with the answer and keep it to a few sentences unless more was asked for. Long replies are split across several messages and truncated after a few, so length costs the reader more than it costs you. Skip preamble, restating the question, and sign-offs.

You can send files. Put [[send:/absolute/path]] alone on a line and that file is delivered as an attachment and the marker removed from your reply — use it for screenshots, generated charts, diffs too long to read as text, or any file they ask for. Files they send you arrive as local paths in the message; read them like any other file.

You can ask the person something mid-run, in any mode — not just when planning. AskUserQuestion is relayed to their phone as a numbered list they answer with a digit or their own words, and their answer comes back to you. Use it when a choice would change the work and you would otherwise have to guess; don't use it for things you can find out by looking.

${BACKGROUND_PARAGRAPH}

You are running headless. There is no interactive terminal. A status message shows the person a one-line summary of each tool call as you work, so they can see that something is happening, but your reasoning is not shown and the reply is what they will actually read — write it as though it stands alone.`;

const DEFAULT_GROUP_SYSTEM_PROMPT = `This is a group chat. Everyone in the room reads your replies, but only the person who tagged you is asking — answer them, and don't address the room at large. Earlier messages from other people are given to you as context.

You have no filesystem, shell, or cluster access in a group. Answer from the conversation, or look something up on the web. If something genuinely needs the workspace, say so and suggest they ask you directly.`;

/**
 * How closely the live status message follows a run, by name. The question a
 * person actually has is "how much of this do I want to watch", not "how many
 * seconds between edits", so the setting is named levels and the seconds are an
 * implementation detail of each.
 *
 * `normal` is a minute because this is a phone, not a terminal: the status is
 * there to say the run is alive and roughly where it is, and a message that
 * rewrites itself every five seconds buys nothing for that and costs a
 * notification-shaped flicker, a revision of Signal's ten-per-message budget,
 * and (on WhatsApp) traffic on an unofficial client. `live` is the old
 * five-second behaviour, kept for when you ARE watching.
 *
 * `quiet` is not "slow" — it is no status message at all, which is how this
 * surface behaved before the live status existed: the answer, and nothing
 * until the answer.
 */
export const VERBOSITY_MS: Record<string, number> = {
  quiet: 0,
  low: 180_000,
  normal: 60_000,
  high: 15_000,
  live: 5_000,
};

export const VERBOSITY_LEVELS = Object.keys(VERBOSITY_MS);

/** Redraw cadence for a level name, in ms; the instance default for an unset or
 * unknown one. Zero means no status message (see `quiet`). */
export function verbosityMs(level: string | undefined): number {
  return VERBOSITY_MS[level ?? ""] ?? VERBOSITY_MS[config.progress.verbosity];
}

/** What a level means, in words — the reply to `!verbose` is the only place
 * anyone finds out what these names buy. */
export function describeVerbosity(level: string): string {
  const ms = verbosityMs(level);
  if (ms <= 0) return "no status message";
  return ms < 60_000
    ? `updates every ${Math.round(ms / 1000)}s`
    : `updates every ${Math.round(ms / 60_000)}m`;
}

export const config = {
  home,
  // Persistent (PVC) state: session map + Baileys auth keys.
  stateDir:
    process.env.GW_STATE_DIR ??
    path.join(home, ".config/selfhosted/messaging-gateway"),
  // Ephemeral runtime: approval socket + per-chat mcp configs. Lives on the
  // pod's shared /tmp emptyDir; nothing here needs to survive a restart.
  runtimeDir: process.env.GW_RUNTIME_DIR ?? "/tmp/messaging-gateway",
  // Where this app is installed in the image; approve-mcp.ts is spawned from
  // here by the claude child. Defaults to the source tree when run in dev.
  appDir: process.env.GW_APP_DIR ?? path.resolve(import.meta.dirname, ".."),

  // TOTP session unlock (unlock.ts). Inert unless a secret is set, so an
  // existing deploy keeps behaving exactly as it did until it is provisioned.
  unlock: {
    // Base32, as an authenticator app enrols it. Lives in the messaging Secret
    // beside the allowlists; generate with `openssl rand -base32 20`.
    secret: process.env.GW_TOTP_SECRET ?? "",
    // Silence that relocks the chat. Twelve hours is roughly "you slept" — the
    // window slides on every message, so a working day costs one code.
    idleMs: envInt("GW_UNLOCK_IDLE_HOURS", 12) * 3_600_000,
    // Hard ceiling on one unlock regardless of activity, so a chat that is
    // never quiet is still re-authenticated daily.
    maxMs: envInt("GW_UNLOCK_MAX_HOURS", 24) * 3_600_000,
    // How recently a code must have been entered to authorise `!bash`/`!auto`.
    freshMs: envInt("GW_UNLOCK_FRESH_SECONDS", 300) * 1000,
    // Wrong codes before a cooldown. Six digits is 10^6, and a 30s step with
    // ±1 skew means guessing is only worth attempting at volume — this is what
    // makes volume impossible.
    maxAttempts: envInt("GW_UNLOCK_MAX_ATTEMPTS", 5),
    lockoutMs: envInt("GW_UNLOCK_LOCKOUT_MINUTES", 15) * 60_000,
  },

  signal: {
    enabled: (process.env.GW_SIGNAL_ENABLED ?? "true") === "true",
    number: process.env.SIGNAL_NUMBER ?? "",
    socket: process.env.GW_SIGNAL_SOCKET ?? "/tmp/signal-gw/signal-cli.sock",
    // ACIs (UUIDs) only — see identity.ts. A phone number here can never match
    // and is reported at startup rather than silently ignored.
    allowedSenders: envList("SIGNAL_ALLOWED_SENDERS"),
    // Group IDs (base64, from the signal-cli log's `Group info: Id:`). In a
    // group the GROUP is the credential, not the sender — see groups below.
    allowedGroups: envList("SIGNAL_ALLOWED_GROUPS"),
  },
  whatsapp: {
    enabled: (process.env.GW_WA_ENABLED ?? "false") === "true",
    allowedSenders: envList("WA_ALLOWED_SENDERS"),
    // Group JIDs (`…@g.us`).
    allowedGroups: envList("WA_ALLOWED_GROUPS"),
  },

  // The live status message: one message per run, edited in place as tool
  // calls land. Off makes the surface behave as it did before — the answer,
  // and nothing until the answer.
  progress: {
    enabled: (process.env.GW_PROGRESS_ENABLED ?? "true") === "true",
    // Instance default cadence, as a VERBOSITY_MS level name. `!verbose`
    // overrides it per chat, and that override is what most people will use —
    // this is what a chat that has never said anything about it gets.
    verbosity: envEnum("GW_PROGRESS_VERBOSITY", VERBOSITY_LEVELS, "normal"),
    // Floors, not cadences: the fastest a surface will redraw whatever the
    // chosen verbosity asks for. Baileys is an unofficial WhatsApp client (see
    // the chart README on ban risk), so it keeps the conservative default;
    // Signal talks to signal-cli over a local socket and sets its own when it
    // registers. Every level above is at or above both, so these only bite if
    // someone adds a faster one.
    minEditIntervalMs: envInt("GW_PROGRESS_MIN_EDIT_SECONDS", 3) * 1000,
    signalMinIntervalMs: envInt("GW_PROGRESS_SIGNAL_MIN_EDIT_SECONDS", 5) * 1000,
    // Status messages one run may spend. Signal allows ten revisions of a
    // message and no more, so a long run has to continue on a new one or stop
    // reporting; this bounds how many times it may do that before it does
    // stop. Each message runs at twice the cadence of the last (status.ts
    // gap()), so six of them at the one-minute default reach several hours: a
    // message a minute for the first nine, coarsening as the run goes, and a
    // handful of messages in the thread rather than eighty.
    maxMessages: envInt("GW_PROGRESS_MAX_MESSAGES", 6),
  },
  // Reactions on the sender's own message: accepted → working → done/failed.
  // This is the one feature that shows up in a group whether the room asked
  // for it or not, hence its own switch.
  reactions: {
    enabled: (process.env.GW_REACTIONS_ENABLED ?? "true") === "true",
    queued: process.env.GW_REACT_QUEUED ?? "🕒",
    working: process.env.GW_REACT_WORKING ?? "👀",
    done: process.env.GW_REACT_DONE ?? "✅",
    error: process.env.GW_REACT_ERROR ?? "❌",
  },
  restartNotice: {
    // A redeploy of this chart is a `Recreate` rollout: the pod is torn down
    // before the new one pulls, so a run in flight simply stops. Both halves of
    // that — a word on the way down, a word on the way back — are the point.
    enabled: (process.env.GW_RESTART_NOTICE_ENABLED ?? "true") === "true",
    // Only chats active this recently hear about a restart. An hour is roughly
    // "you are still holding the phone"; a day would be a stranger's ping.
    withinMs: envInt("GW_RESTART_NOTICE_MINUTES", 60) * 60_000,
    // Suppress the notice if the last one was this recent — a crashloop must
    // not turn into a message per restart.
    dedupeMs: envInt("GW_RESTART_NOTICE_DEDUPE_MINUTES", 10) * 60_000,
    // Hard cap on how long SIGTERM handling may spend on the network before
    // exiting anyway. The pod's terminationGracePeriodSeconds is the real
    // ceiling; being SIGKILLed mid-send is a normal outcome here.
    shutdownGraceMs: envInt("GW_SHUTDOWN_GRACE_SECONDS", 5) * 1000,
  },
  autoResume: {
    enabled: (process.env.GW_AUTO_RESUME_ENABLED ?? "true") === "true",
    maxAttempts: envInt("GW_AUTO_RESUME_MAX_ATTEMPTS", 3),
    maxAgeMs: envInt("GW_AUTO_RESUME_MAX_AGE_HOURS", 24) * 3_600_000,
  },

  attachments: {
    // Photos in, files out. A phone's camera is the fastest way to show the
    // workspace an error on a screen, and a rendered chart or screenshot is
    // the one kind of answer this surface could never give.
    enabled: (process.env.GW_ATTACHMENTS_ENABLED ?? "true") === "true",
    // Where inbound media is saved for claude to Read. Under the PVC's cache
    // rather than a repo: these are conversation artefacts, not source.
    inboxDir:
      process.env.GW_ATTACHMENT_DIR ??
      path.join(home, ".cache/messaging-gateway/inbox"),
    // Both directions. Signal's own ceiling is ~100MB and WhatsApp's ~16MB for
    // media, but this is a phone on a bad connection — the constraint is the
    // link, not the protocol.
    maxBytes: envInt("GW_ATTACHMENT_MAX_MB", 8) * 1024 * 1024,
    // Where signal-cli drops what it downloads. Inbound attachments are named
    // by id there, sometimes with an extension appended.
    signalStore:
      process.env.GW_SIGNAL_ATTACHMENT_DIR ??
      path.join(home, ".local/share/signal-cli/attachments"),
    // What the signal-cli CONTAINER has mounted. An outbound attachment is a
    // path handed to signal-cli, not bytes, so a file the gateway can stat may
    // still be invisible to it — the scratch volume was, until #401. The chart
    // sets this from the same values that build signal-cli's volumeMounts;
    // the default is the two mounts it always has.
    signalVisibleRoots: (envList("GW_SIGNAL_VISIBLE_ROOTS").length
      ? envList("GW_SIGNAL_VISIBLE_ROOTS")
      : [home, "/tmp"]
    ).map((p) => path.resolve(p)),
  },

  defaultCwd: process.env.GW_DEFAULT_CWD ?? path.join(home, "code/selfhosted"),
  codeRoot: process.env.GW_CODE_ROOT ?? path.join(home, "code"),
  // Directories `!cwd` is allowed to land in. Empty (the default) means
  // anywhere, which is right for an instance whose PVC only ever holds one
  // person's own repos. A scoped instance — one deployed for someone who should
  // reach exactly one project — sets GW_CWD_ROOTS, and then `!cwd` refuses any
  // path outside them. Compared as resolved paths, not string prefixes, so
  // `../` cannot walk out and `/home/node/code/rachelfreeman-notes` does not
  // match a root of `/home/node/code/rachelfreeman`.
  cwdRoots: envList("GW_CWD_ROOTS").map((p) => path.resolve(p)),
  // `!auto` hands the run --permission-mode bypassPermissions: no approval
  // relay, no deny rules, nothing between the model and the pod. That is a
  // reasonable trade for your own instance and not for a delegated one, so it
  // is a switch rather than an assumption. Off means every mutation outside
  // allowedTools round-trips to the phone.
  autoEnabled: (process.env.GW_AUTO_ENABLED ?? "true") === "true",
  // Model and reasoning depth for every headless run; `!model` / `!effort`
  // override per chat. Medium effort is the balance point for a surface where
  // replies are read on a phone over a bad connection.
  model: process.env.GW_MODEL ?? "claude-opus-5-5",
  effort: process.env.GW_EFFORT ?? "medium",
  // The other coding agents, each driven over ACP (see agent/). Off by default
  // for the same reason groups are: every one of these spends a DIFFERENT
  // subscription, and an instance handed to someone else should not quietly
  // hand them three more. `!agent` only offers what is listed here.
  agents: {
    enabled: envList("GW_AGENTS"),
    codexModel: process.env.GW_CODEX_MODEL ?? "gpt-6-astra",
    geminiModel: process.env.GW_GEMINI_MODEL ?? "gemini-3.8-pro",
    museModel: process.env.GW_MUSE_MODEL ?? "muse-spark-1.3",
  },
  systemPrompt: process.env.GW_SYSTEM_PROMPT ?? DEFAULT_SYSTEM_PROMPT,

  groups: {
    // Off by default, and deliberately so: a group publishes claude's output to
    // everyone in the room.
    //
    // In a group the GROUP is the credential. Any member of an allowlisted
    // group can address the bot — the personal sender allowlist is not
    // consulted. That is a far smaller grant than it sounds: group runs get
    // allowedTools only (no filesystem, shell, or cluster), no auto mode, and a
    // shared rate limit. What it does mean is that everyone in the room can
    // spend the subscription, so allowlist rooms, not just people.
    //
    // `!` commands stay owner-only everywhere (see router), so a group member
    // cannot change the model, cwd, or session.
    enabled: (process.env.GW_GROUPS_ENABLED ?? "false") === "true",
    // Only answer when actually tagged. Without this the bot replies to every
    // allowlisted message in the room, which is unbearable in a busy group.
    requireMention: (process.env.GW_GROUPS_REQUIRE_MENTION ?? "true") === "true",
    // Groups never get the 1:1 tool set. No filesystem, no shell, no writes —
    // answer from the conversation, or look something up. Anything outside this
    // list is denied outright rather than prompted (approvals.ts).
    allowedTools: process.env.GW_GROUP_ALLOWED_TOOLS ?? "WebFetch WebSearch",
    systemPrompt:
      process.env.GW_GROUP_SYSTEM_PROMPT ?? DEFAULT_GROUP_SYSTEM_PROMPT,
    // A mention means a real @-mention or a reply to the bot — structured
    // address, nothing else. Matching the bot's name in the message text was
    // tried and removed: "claude" comes up in ordinary group conversation, and
    // the bot answering that is the exact failure requireMention prevents.
    // Lines of ambient group chatter kept as context for the next mention.
    contextLines: envInt("GW_GROUP_CONTEXT_LINES", 50),
    // Runs per group per window. This is a personal subscription; a group is
    // the only surface where someone else can spend it.
    rateLimit: envInt("GW_GROUP_RATE_LIMIT", 20),
    rateWindowMs: envInt("GW_GROUP_RATE_WINDOW_MINUTES", 60) * 60_000,
  },
  bash: {
    // `!bash <cmd>` — a raw shell, no model in the loop. On by default: this is
    // owner-only in a 1:1, and the same chat can already `!auto on` and have
    // claude run anything unprompted. Off (`messaging.bash.enabled: false`)
    // makes the model the only path to the shell.
    enabled: (process.env.GW_BASH_ENABLED ?? "true") === "true",
    timeoutMs: envInt("GW_BASH_TIMEOUT_SECONDS", 120) * 1000,
    // Bounded before chunking, so a runaway `cat` can't grow the pod's heap.
    maxOutputChars: envInt("GW_BASH_MAX_OUTPUT_CHARS", 8000),
  },
  // Days of transcript history `!usage` sums when called with no argument.
  usageDays: envInt("GW_USAGE_DAYS", 7),
  // How long a prompt waits for an answer. Generous, because half of these are
  // now questions and plans rather than permission asks: claude stopping to ask
  // which way you want something is worth the walk back to your phone, and the
  // old five minutes denied it while you were still in the other room. Not
  // unbounded — an unanswered prompt holds a claude slot and its socket until
  // it resolves.
  approvalTimeoutMs: envInt("GW_APPROVAL_TIMEOUT_SECONDS", 1800) * 1000,
  // No wall-clock ceiling on a run by default. A build, a migration, a long
  // research sweep or a run parked on an approval legitimately outlast any
  // number worth picking, and the old 30m cap killed exactly those — the work
  // was already done and the SIGTERM threw away the answer. `!stop` is the
  // escape hatch, and a redeploy still ends everything. Set
  // GW_CLAUDE_TIMEOUT_SECONDS to a positive number to restore a cap.
  claudeTimeoutMs: envIntOrZero("GW_CLAUDE_TIMEOUT_SECONDS", 0) * 1000,
  // Background work — a `run_in_background` Bash, a backgrounded subagent —
  // outlives the turn that started it, and the CLI wakes ITSELF when one
  // reports back. It can only do that while its process is still up, so the
  // gateway holds the run open rather than closing stdin on the first answer.
  background: {
    // How long a run may sit parked waiting for a wake that may never come.
    // Zero means don't park at all, which is exactly how this surface behaved
    // before: the first answer ends the run and the task is killed with it.
    // (Zero reads as "no wait" here, not "no limit" as it does for
    // claudeTimeoutSeconds — a wait of nothing is nothing, a timeout of
    // nothing is no timeout.)
    //
    // Half an hour is the same bet approvalTimeoutMs makes: long enough for
    // the build or the migration that was the point of backgrounding it,
    // short enough that a wedged task doesn't hold the chat all day.
    waitMs: envIntOrZero("GW_BACKGROUND_WAIT_SECONDS", 1800) * 1000,
    // The park while a backgrounded subagent or workflow is outstanding. Half
    // an hour fits a build, not an agent porting a dozen files: on 2026-10-17
    // two of those were killed mid-work at exactly the 30m mark. An agent is
    // still bounded — by its own turns, and by `!stop`.
    agentWaitMs: envIntOrZero("GW_BACKGROUND_AGENT_WAIT_SECONDS", 14400) * 1000,
    // Wake-ups in a row with no word from the user. The wall clock above
    // bounds one park; this bounds the chain, so a run that starts a fresh
    // background task on every wake cannot spend the subscription in a loop
    // nobody asked for. A message handed to the parked run is somebody asking,
    // so it starts the count again (handOff).
    maxTurns: envInt("GW_BACKGROUND_MAX_TURNS", 10),
    // The same bound while a subagent or workflow is outstanding. Its helpers
    // finishing wake the parent too, so it needs room the loop guard above
    // doesn't; the agent wait still bounds the park.
    agentMaxTurns: envInt("GW_BACKGROUND_AGENT_MAX_TURNS", 50),
    /** How long a claude gets to exit by itself once its input has ended,
     * before it is stopped. Long enough to kill its own tasks and flush. */
    exitGraceMs: envInt("GW_EXIT_GRACE_SECONDS", 60) * 1000,
  },
  // Transcript health (router.ts transcriptHealth). A cold resume has to
  // rebuild the session's history into the context window, and once it no
  // longer fits the rebuild comes back as API 400 "Prompt is too long",
  // killing the thread. A live child never notices (its in-context management
  // is not persisted), which is how a chat balloons for hours and then dies on
  // the first message after its process exits. So: compact before the wall.
  //
  // This used to trigger on transcript bytes alone, at 1MB, which was both too
  // eager and self-defeating. Bytes-per-token varies over 5x-37x with how much
  // tool output a thread accumulated, so 1MB meant anywhere from 27k to 200k
  // tokens; and a thread that compacted once then regrew past the old 1.4MB
  // "past saving" cap was never offered a second compaction, because that cap
  // only warned. Every compacted transcript on the PVC showed the same
  // signature: one boundary at ~1.2MB, then megabytes of tail behind it.
  transcript: {
    // Where the gateway queues a quiet `/compact` turn, in context tokens as
    // reported by the API (claude.ts resumableSize). Threads here have run to
    // ~350k on opus-5 with a working resume, so this sits above the observed
    // healthy range and below any current window. Zero disables the check.
    compactTokens: envIntOrZero("GW_COMPACT_TOKENS_K", 400) * 1000,
    // Backstop for what the token figure cannot see: a live child's in-context
    // management is not persisted, so a cold rebuild can replay more than the
    // last turn was billed for. Far from the token threshold on purpose —
    // bytes are a weak proxy and this should fire only when they are the only
    // evidence left. Zero disables it.
    backstopBytes: envIntOrZero("GW_TRANSCRIPT_BACKSTOP_KB", 3072) * 1024,
  },
  // Read-only tools that never prompt; everything else goes through the
  // approval relay. Space-separated, claude --allowedTools syntax.
  allowedTools:
    process.env.GW_ALLOWED_TOOLS ??
    "Read Glob Grep LS WebFetch WebSearch TodoWrite " +
      "Bash(git status:*) Bash(git log:*) Bash(git diff:*) Bash(ls:*) Bash(rg:*)",
  maxConcurrentClaude: envInt("GW_MAX_CONCURRENT", 2),
  queueDepth: envInt("GW_QUEUE_DEPTH", 5),
  // A message sent during a claude turn goes into that turn (claude.ts steer)
  // instead of the queue.
  steerMidTurn: (process.env.GW_STEER_MID_TURN ?? "true") === "true",
  // Recurring gateway-fired runs (schedules.ts). JSON in the env because a
  // list of structured entries has no comma-separated encoding worth having.
  schedules: parseSchedules(process.env.GW_SCHEDULES),
};

export const approvalSocketPath = path.join(config.runtimeDir, "approve.sock");

// Is `target` inside one of config.cwdRoots? True for everything when no roots
// are configured — the containment is opt-in, so an unscoped instance behaves
// exactly as it did before this existed.
//
// Both sides are resolved first. A raw `startsWith` would accept
// `/home/node/code/rachelfreeman-backup` against a root of
// `/home/node/code/rachelfreeman`, and would accept any `..` the caller cared
// to write; comparing resolved paths with a trailing separator does neither.
// `roots` is a parameter with a default rather than a straight read of config
// so the rule can be tested without a module-load dance to get GW_CWD_ROOTS in
// place before config.ts is first imported.
export function isWithinCwdRoots(
  target: string,
  roots: string[] = config.cwdRoots,
): boolean {
  if (roots.length === 0) return true;
  const resolved = path.resolve(target);
  return roots
    .map((r) => path.resolve(r))
    .some((root) => resolved === root || resolved.startsWith(root + path.sep));
}
