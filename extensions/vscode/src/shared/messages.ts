/**
 * Messages between the chat webview and the extension host (`postMessage` in both directions).
 *
 *     webview                         extension host                       calu ide
 *     ready ------------------------>  reset {state}, settings back
 *     send/decide/interrupt/... ---->  bridge.session(...)  ------------->  session.call
 *     attach/newSession/switch... -->  QuickPick, ide.attach / ide.start
 *                       <------------  event {event}  <--------------------  session.event, ide.link
 *     openFile/openDiff/openLink --->  opens editors
 *     honestyGraphGet -------------->  bridge.session("honesty.graph")
 *                       <------------  honestyGraph {graph}
 *
 * The extension validates every incoming message with `parseWebviewMessage` and drops invalid
 * ones; the webview is treated as untrusted input. `WEBVIEW_CONTRACT.md` describes what the
 * host does for each message.
 *
 * In VSCode these messages travel between a frame of the shell and the host, wrapped in the
 * shell's own messages (`ShellMessage`, `ShellHostMessage`, `parseShellMessage`, at the end of
 * this file).
 */

import type { HonestyGraphResult } from '../protocol.generated';
import type { FolderTab } from './folderTabs';
import type { ItemActionId } from './itemMenu';
import { LEVEL_IDS, PERMISSION_MODES, type LevelId, type PermissionModeId } from './levels';
import type { ViewEvent, ViewState } from './viewState';

/** Raster formats an attached image may have (an SVG can carry scripts and is refused). */
export const IMAGE_MEDIA_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'] as const;
/** Media type of an attached image. */
export type ImageMediaType = (typeof IMAGE_MEDIA_TYPES)[number];

/** Most images per chat message (limit of `chat.send`). */
export const MAX_IMAGES = 4;
/**
 * Largest base64 text of one attached image: what calu's sessions accept (5 MiB of image data,
 * `MAX_IMAGE_BYTES` in `calu.protocol.messages`; base64 needs 4 characters per 3 bytes). A
 * larger image is refused in the composer, before anything is sent.
 */
export const MAX_IMAGE_BASE64 = Math.ceil((5 * 1024 * 1024) / 3) * 4;
/** Longest chat message, side question, note or answer the host accepts, in characters. */
export const MAX_TEXT = 200_000;

/** An image attached to a chat message. */
export interface OutgoingImage {
  /** The image file, base64 without a `data:` prefix. */
  data: string;
  mediaType: ImageMediaType;
}

/** Messages from the webview to the extension host. */
export type WebviewMessage =
  /** The webview loaded its script; the host answers with `reset` and `settings`. */
  | { type: 'ready' }
  /**
   * A chat message. `delivery` "queued": for the next turn; "inject": into the running turn.
   * `to`: "main" or the `agent_id` of a running background subagent. `images`: main agent
   * only. `text` may be empty only if there is an image.
   */
  | { type: 'send'; text: string; delivery: 'queued' | 'inject'; to: string; images: OutgoingImage[] }
  /**
   * "Send now" on a queued message that calu still holds (`QueuedView.held`): send it at once
   * (`chat.send_now`, D283). The session stops the running turn for that, unless a background
   * subagent runs (requirement 91).
   */
  | { type: 'sendQueuedNow'; id: string }
  /**
   * "Retract" on a queued message that calu still holds: take it out of the queue
   * (`chat.retract`); the host answers with `retracted`.
   */
  | { type: 'retractQueued'; id: string }
  /**
   * The user's decision on an open escalation (`escalationId` is `EscalationView.key`). With
   * `answer` (questions of the agent) the decision is ignored by calu and may be "allow".
   */
  | {
      type: 'decide';
      escalationId: string;
      decision: 'allow' | 'deny';
      note?: string;
      answer?: string;
      /**
       * A temporary rule (design section 5). `ChatHost.handle` adds it with `ide.rules.add`
       * before it sends the decision; a failure is shown and the decision is sent anyway.
       */
      rule?: { text: string; duration: string; scope: 'session' | 'project' | 'global' };
    }
  /** "Why?" on an escalation: open its stored context as a read-only document. */
  | { type: 'why'; escalationId: string }
  /** A question beside the running work (`side.ask`); the answer arrives as `ui.sideAnswer`. */
  | { type: 'sideAsk'; question: string }
  /**
   * `/rule`: add a temporary rule for the checkers (`ide.rules.add`). `command` holds the
   * arguments as typed: `[duration] [--session | --project | --global] text`.
   */
  | { type: 'ruleAdd'; command: string }
  /** `/rules`: list the active temporary rules in the chat (`ide.rules.list`). */
  | { type: 'rulesList' }
  /** `/rule-remove <id>`: end a temporary rule before it expires (`ide.rules.remove`). */
  | { type: 'ruleRemove'; id: number }
  /** Open the session QuickPick (attach, new, resume, fork). */
  | { type: 'attach' }
  /**
   * Start a new session. If calu's settings leave a choice, the host asks which coding agent
   * and model it runs on.
   */
  | { type: 'newSession' }
  /** Attach to the running session `sessionId` (an entry of `state.sessions.list`). */
  | { type: 'switchSession'; sessionId: string }
  /** Ask for a new name of the session `sessionId`, then rename it. */
  | { type: 'renameSession'; sessionId: string }
  /** Load the list of running sessions again. */
  | { type: 'refreshSessions' }
  /** Detach from the attached session (it keeps running). */
  | { type: 'detach' }
  /** Open a terminal with the server command (`state.serverHelp.command`). */
  | { type: 'startServer' }
  /** After "The calu server stopped": look for the server again and attach if it runs. */
  | { type: 'retryServer' }
  /**
   * "Restart it" on the "reattach-failed" card: attach the remembered session again; the
   * bridge resumes it in a new session through a running server (requirement 88).
   */
  | { type: 'reattach' }
  /** Copy the server command to the clipboard. */
  | { type: 'copyServerCommand' }
  /** Install calu (and uv if missing) after a confirmation. */
  | { type: 'install' }
  /** Stop and start the bridge process. */
  | { type: 'restartBridge' }
  /** Open the settings dialog. */
  | { type: 'openSettings' }
  /**
   * Open a checker's instructions: by `name`, or the checker(s) of `route` (a QuickPick if
   * several), or a QuickPick of all checkers if neither is given.
   */
  | { type: 'editChecker'; name?: string; route?: string }
  /** Open the read-only checker context document. */
  | { type: 'showContext' }
  /** Change the model of the running session (`model.set`); "default" = Claude Code's default. */
  | { type: 'setModel'; model: string }
  /**
   * Change the effort of the attached conversation (`conversation_settings.set`
   * `<harness>.effort`); it applies from the conversation's next resume or fork.
   */
  | { type: 'setEffort'; effort: ClaudeEffort }
  /**
   * Change how much the agent reports in the attached conversation
   * (`conversation_settings.set` `<harness>.report_verbosity`); the running agent hears
   * of it with its next tool call, and an idle one stays idle.
   */
  | { type: 'setReportVerbosity'; level: ReportVerbosity }
  /** Change the supervision level (`auto_escalate.set`). */
  | { type: 'setLevel'; level: LevelId }
  /** Switch Claude Code's permission mode of the running session (`permission_mode.set`). */
  | { type: 'setPermissionMode'; mode: PermissionModeId }
  /** Ask the session for its usage (`usage.get`); the answer arrives as `ui.usage`. */
  | { type: 'refreshUsage' }
  /** Open the usage panel: ask the session `usage.panel`; the answer arrives as `ui.usagePanel`. */
  | { type: 'usagePanel' }
  /** Interrupt the running turn. */
  | { type: 'interrupt' }
  /** Pause the session, or end its pause (`pause.set`): approved checked steps wait meanwhile. */
  | { type: 'setPause'; paused: boolean }
  /**
   * Change the session's status bar (`statusbar.set`): `command` is the text after
   * `/statusbar` ("on", "off", "<N> text", "<N>m text", "<N>s text", "text"; "" changes
   * nothing). The session parses it; the host shows the new settings as a notice.
   */
  | { type: 'setStatusbar'; command: string }
  /**
   * An ARC command for the attached session's conversation (`arc.command`): `command` is the
   * text after `/arc` ("join #ch [as nick] [wake ...]", "part #ch", "wake #ch value",
   * "nick #ch nick", "list", "who #ch", "#ch text"). The session carries it out; the host
   * shows its answer as a notice.
   */
  | { type: 'arcCommand'; command: string }
  /**
   * Open a file by absolute path; the host accepts only paths it knows from tool file links.
   * `line` (1-based) puts the cursor there.
   */
  | { type: 'openFile'; path: string; line?: number }
  /** Open the diff editor for the edit of tool call `toolUseId`. */
  | { type: 'openDiff'; toolUseId: string }
  /**
   * Open file link `index` of a tool call (`ToolView.files`); the host looks the path up.
   * `line` (1-based) puts the cursor there.
   */
  | { type: 'openToolFile'; toolUseId: string; index: number; line?: number }
  /** A link in rendered Markdown: https links open in the browser, relative ones as files. */
  | { type: 'openLink'; href: string }
  /** A context-menu action of a tool item (see `itemMenu.ts`). */
  | { type: 'itemAction'; toolUseId: string; action: ItemActionId }
  /** Show the extension's log (the "calu" output channel). */
  | { type: 'showLog' }
  /** Ask the calu user password now (the "Unlock" button of the locked state). */
  | { type: 'unlock' }
  /**
   * Undo: after a confirmation, start a new session that continues the conversation from before
   * turn `turn` (`UserItem.turn`); `uuid` (`UserItem.uuid`) lets the host look the turn up in
   * the recorded history. Files are not reverted. The message's text is put back into the input.
   */
  | { type: 'rewindBefore'; turn: number; uuid?: string }
  /** Fork: like `rewindBefore` without the confirmation and without restoring the input. */
  | { type: 'forkBefore'; turn: number; uuid?: string }
  /** Start a new session from a copy of the whole attached conversation. */
  | { type: 'forkConversation' }
  /**
   * `/start [conversation id]`: take a conversation up again in a new session in this folder
   * (`ide.start {kind: "resume"}`), as `/start` of the terminal clients does. Without
   * `claudeSessionId` it is the conversation of this chat.
   */
  | { type: 'startConversation'; claudeSessionId?: string }
  /** Take back the session request that waits for the server (`state.starting`). */
  | { type: 'cancelStart' }
  /** Change `honesty.mode` of the attached conversation (`conversation_settings.set`). */
  | { type: 'setHonestyMode'; mode: HonestyMode }
  /** Change `honesty.judging` of the attached conversation (`conversation_settings.set`). */
  | { type: 'setHonestyJudging'; judging: HonestyJudging }
  /** Change calu's setting `honesty.check_human_edits`: check the user's own saves for honesty. */
  | { type: 'setCheckHumanEdits'; value: boolean }
  /** Run an honesty review of the attached session now (`honesty.review`). */
  | { type: 'honestyReview' }
  /** Stop the honesty reviews of the attached session that run now (`honesty.review.stop`). */
  | { type: 'honestyReviewStop' }
  /**
   * Certify a commit or one file's present content as honest (`honesty.trust`), after a
   * confirmation. Without fields: the workspace's git HEAD. `rev` (commit id, branch, tag) and
   * `checkout` (a worktree name, as `calu attach`'s `/trust WT REV`) name a commit; `path` (relative
   * to the workspace) names a file. `ask` makes the host ask for the commit or the file first.
   */
  | { type: 'honestyTrust'; rev?: string; checkout?: string; path?: string; ask?: 'rev' | 'file' }
  /** Close one open honesty mark by hand (`honesty.clear`). */
  | { type: 'honestyClear'; markId: number }
  /**
   * Ask the attached session for its honesty graph (`honesty.graph`); the host answers with
   * `honestyGraph`. The webview sends it only while it shows the graph.
   */
  | { type: 'honestyGraphGet' }
  /**
   * Record a unit as dishonest by hand (`honesty.mark`); the host asks for the reason first.
   * `path` is relative to the workspace. `symbol` is the dotted name of the unit, "" for the
   * whole file.
   */
  | { type: 'honestyMark'; path: string; symbol: string }
  /** Drop entries of the code to judge again by hand (`honesty.dismiss`). */
  | { type: 'honestyDismiss'; recheckIds: number[] }
  /** Answer to `reportState` (tests): the webview's own copy of the state. */
  | { type: 'stateReport'; requestId: number; state: unknown };

/** Messages from the extension host to the webview. */
export type HostMessage =
  /** Replace the whole state (after `ready`, after an attach). */
  | { type: 'reset'; state: ViewState }
  /** Apply one event with `applyEvent`. */
  | { type: 'event'; event: ViewEvent }
  /** Answer with `stateReport {requestId, state}`. */
  | { type: 'reportState'; requestId: number }
  /** The display settings changed (also sent after `ready`). */
  | { type: 'settings'; settings: ChatSettings }
  /** A new escalation arrived: play the chime (sent only when `escalationSound` is on). */
  | { type: 'bell' }
  /** Put text into the input field (e.g. after a failed send, so nothing typed is lost). */
  | { type: 'restoreInput'; text: string }
  /**
   * A queued message was retracted (`retractQueued`): its text goes into the input field if
   * the field is empty, and is discarded otherwise, so that nothing the user typed since is
   * overwritten or mixed with it.
   */
  | { type: 'retracted'; text: string }
  /**
   * The answer to `honestyGraphGet`. `sessionId` is the session that was asked (`null` if none
   * was attached). `graph` is the result of `honesty.graph`, or `null` if the request failed;
   * `error` then says why.
   */
  | { type: 'honestyGraph'; sessionId: string | null; graph: HonestyGraphResult | null; error?: string };

/** Longest path or dotted name of a unit in an honesty message, in characters. */
export const MAX_UNIT_TEXT = 1000;
/** Most entries of `honestyDismiss.recheckIds`. */
export const MAX_RECHECK_IDS = 1000;
/** Longest `setStatusbar.command`, in characters (`StatusbarSetParams.command` of the protocol). */
export const STATUSBAR_COMMAND_MAX = 4000;
/** Longest `arcCommand.command`, in characters (`ArcCommandParams.command` of the protocol). */
export const ARC_COMMAND_MAX = 2000;

/** Display settings of the chat view (from the `calu.chat.*` settings). */
export interface ChatSettings {
  /** Show Claude's thinking items (`calu.chat.showThinking`). */
  showThinking: boolean;
  /** Play a chime for new escalations (`calu.chat.escalationSound`). */
  escalationSound: boolean;
}

/**
 * Claude Code model aliases offered in the header; Claude Code resolves each to its latest
 * version. "default" switches back to Claude Code's own default. Any other model id that the
 * session reports is shown as it is.
 */
export const CLAUDE_MODELS = ['default', 'fable', 'opus', 'sonnet', 'haiku'] as const;
/** Effort levels of `claude.effort`; "default" is Claude Code's own default. */
export const CLAUDE_EFFORTS = ['default', 'low', 'medium', 'high', 'xhigh', 'max'] as const;
/** An effort level. */
export type ClaudeEffort = (typeof CLAUDE_EFFORTS)[number];
/**
 * Levels of `claude.report_verbosity`, each with the reader Claude reports to: "default" (a
 * product owner; no instruction), "technical" (a tech lead), "detailed" (a pair programmer).
 */
export const REPORT_VERBOSITIES = ['default', 'technical', 'detailed'] as const;
/** A reporting level. */
export type ReportVerbosity = (typeof REPORT_VERBOSITIES)[number];

/** Values of calu's setting `honesty.mode`. */
export const HONESTY_MODES = ['off', 'track', 'enforce-commit', 'enforce'] as const;
/** A code honesty mode. */
export type HonestyMode = (typeof HONESTY_MODES)[number];
/**
 * Values of calu's setting `honesty.judging`: "edits" judges a batch of changed files in one
 * request; "units" judges each changed unit by its own text, which needs calu's codalu
 * program to find the units (without it, and in a language it does not read, a file is
 * judged whole).
 */
export const HONESTY_JUDGINGS = ['units', 'edits'] as const;
/** A way of judging honesty. */
export type HonestyJudging = (typeof HONESTY_JUDGINGS)[number];

/** All context-menu actions the host accepts (see `itemMenu.ts`). */
const ITEM_ACTIONS: readonly ItemActionId[] = [
  'openFile',
  'openFileAtEdit',
  'showUncommittedChanges',
  'showEdit',
  'copyPath',
  'copyCommand',
];

/** Message types without fields. */
const BARE_TYPES = [
  'ready',
  'attach',
  'newSession',
  'refreshSessions',
  'detach',
  'startServer',
  'retryServer',
  'reattach',
  'copyServerCommand',
  'install',
  'restartBridge',
  'openSettings',
  'showContext',
  'refreshUsage',
  'usagePanel',
  'interrupt',
  'showLog',
  'unlock',
  'forkConversation',
  'honestyReview',
  'honestyReviewStop',
  'honestyGraphGet',
  'cancelStart',
] as const;

/**
 * Tell whether a value is a Claude Code conversation id, a UUID, as `calu serve` accepts it
 * for a resume.
 *
 * @param value Any value.
 * @returns True for a string of the form 8-4-4-4-12 hexadecimal digits.
 */
export function isConversationId(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/.test(value);
}

/**
 * Validate the `images` member of a `send` message.
 *
 * @param raw Any JSON value.
 * @returns The images, or `undefined` if `raw` is neither missing nor an array of at most
 *   `MAX_IMAGES` objects with an allowed `mediaType` and non-empty base64 `data` of at most
 *   `MAX_IMAGE_BASE64` characters.
 */
function parseImages(raw: unknown): OutgoingImage[] | undefined {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw) || raw.length > MAX_IMAGES) return undefined;
  const out: OutgoingImage[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') return undefined;
    const { data, mediaType } = entry as Record<string, unknown>;
    if (typeof data !== 'string' || !data || data.length > MAX_IMAGE_BASE64) return undefined;
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(data)) return undefined;
    if (!IMAGE_MEDIA_TYPES.includes(mediaType as ImageMediaType)) return undefined;
    out.push({ data, mediaType: mediaType as ImageMediaType });
  }
  return out;
}

/**
 * Read the temporary rule a decision carries.
 *
 * @param raw The `rule` member of a `decide` message.
 * @returns `{text, duration, scope}` for a non-blank text of at most 1000 characters, a
 *   duration like "30m", "1h" or "3d" and a known scope; `undefined` otherwise (the decision
 *   is then sent without a rule).
 */
function decideRule(raw: unknown): { text: string; duration: string; scope: 'session' | 'project' | 'global' } | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const r = raw as Record<string, unknown>;
  const scope = (['session', 'project', 'global'] as const).find((s) => s === r.scope);
  if (typeof r.text !== 'string' || !r.text.trim() || r.text.length > 1000 || !scope) return undefined;
  if (typeof r.duration !== 'string' || !/^\d{1,6}[mhd]$/.test(r.duration)) return undefined;
  return { text: r.text.trim(), duration: r.duration, scope };
}

/**
 * Validate a message received from the webview.
 *
 * @param raw The value passed to `onDidReceiveMessage` (any JSON value).
 * @returns The typed message with only the known fields, or `undefined` if the type is unknown
 *   or a field has the wrong type, is empty where text is required, or exceeds a size limit.
 *   Some optional fields are left out instead when they are invalid, and the message is still
 *   accepted: `note`, `answer` and `rule` of `decide`, `line` of `openFile` and
 *   `openToolFile`, `uuid` of `rewindBefore` and `forkBefore`. Never throws.
 */
export function parseWebviewMessage(raw: unknown): WebviewMessage | undefined {
  if (typeof raw !== 'object' || raw === null) return undefined;
  const m = raw as Record<string, unknown>;
  const str = (v: unknown): v is string => typeof v === 'string' && v.length <= MAX_TEXT;
  const text = (v: unknown): v is string => str(v) && v.trim() !== '';
  const optional = (v: unknown): string | undefined => (text(v) ? v.trim() : undefined);
  const positive = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 1;
  const line = (v: unknown): { line?: number } => (positive(v) ? { line: v } : {});
  if ((BARE_TYPES as readonly unknown[]).includes(m.type)) return { type: m.type as (typeof BARE_TYPES)[number] };
  switch (m.type) {
    case 'send': {
      const images = parseImages(m.images);
      if (!str(m.text) || !text(m.to) || !images) return undefined;
      if (m.delivery !== 'queued' && m.delivery !== 'inject') return undefined;
      if (!m.text.trim() && images.length === 0) return undefined;
      if (images.length > 0 && m.to !== 'main') return undefined;
      return { type: 'send', text: m.text, delivery: m.delivery, to: m.to, images };
    }
    case 'decide': {
      if (!text(m.escalationId)) return undefined;
      if (m.decision !== 'allow' && m.decision !== 'deny') return undefined;
      const note = optional(m.note);
      const answer = optional(m.answer);
      const rule = decideRule(m.rule);
      return {
        type: 'decide',
        escalationId: m.escalationId,
        decision: m.decision,
        ...(note !== undefined ? { note } : {}),
        ...(answer !== undefined ? { answer } : {}),
        ...(rule ? { rule } : {}),
      };
    }
    case 'sendQueuedNow':
    case 'retractQueued':
      return text(m.id) ? { type: m.type, id: m.id } : undefined;
    case 'why':
      return text(m.escalationId) ? { type: 'why', escalationId: m.escalationId } : undefined;
    case 'sideAsk':
      return text(m.question) ? { type: 'sideAsk', question: m.question.trim() } : undefined;
    case 'ruleAdd':
      return text(m.command) ? { type: 'ruleAdd', command: m.command } : undefined;
    case 'rulesList':
      return { type: 'rulesList' };
    case 'ruleRemove':
      if (!Number.isSafeInteger(m.id) || (m.id as number) < 1) return undefined;
      return { type: 'ruleRemove', id: m.id as number };
    case 'switchSession':
    case 'renameSession':
      return text(m.sessionId) ? { type: m.type, sessionId: m.sessionId } : undefined;
    case 'startConversation':
      if (m.claudeSessionId === undefined) return { type: 'startConversation' };
      return isConversationId(m.claudeSessionId) ? { type: 'startConversation', claudeSessionId: m.claudeSessionId } : undefined;
    case 'editChecker': {
      const name = optional(m.name);
      const route = optional(m.route);
      if ((m.name !== undefined && name === undefined) || (m.route !== undefined && route === undefined)) return undefined;
      return { type: 'editChecker', ...(name !== undefined ? { name } : {}), ...(route !== undefined ? { route } : {}) };
    }
    case 'setModel':
      return text(m.model) && m.model.length <= 100 ? { type: 'setModel', model: m.model.trim() } : undefined;
    case 'setEffort':
      return CLAUDE_EFFORTS.includes(m.effort as ClaudeEffort) ? { type: 'setEffort', effort: m.effort as ClaudeEffort } : undefined;
    case 'setReportVerbosity':
      return REPORT_VERBOSITIES.includes(m.level as ReportVerbosity) ? { type: 'setReportVerbosity', level: m.level as ReportVerbosity } : undefined;
    case 'setLevel':
      return LEVEL_IDS.includes(m.level as LevelId) ? { type: 'setLevel', level: m.level as LevelId } : undefined;
    case 'setPause':
      return typeof m.paused === 'boolean' ? { type: 'setPause', paused: m.paused } : undefined;
    case 'setStatusbar':
      return typeof m.command === 'string' && m.command.length <= STATUSBAR_COMMAND_MAX
        ? { type: 'setStatusbar', command: m.command.trim() }
        : undefined;
    case 'arcCommand':
      return typeof m.command === 'string' && m.command.trim() !== '' && m.command.length <= ARC_COMMAND_MAX
        ? { type: 'arcCommand', command: m.command.trim() }
        : undefined;
    case 'setPermissionMode':
      return PERMISSION_MODES.includes(m.mode as PermissionModeId)
        ? { type: 'setPermissionMode', mode: m.mode as PermissionModeId }
        : undefined;
    case 'openFile':
      return text(m.path) ? { type: 'openFile', path: m.path, ...line(m.line) } : undefined;
    case 'openDiff':
      return text(m.toolUseId) ? { type: 'openDiff', toolUseId: m.toolUseId } : undefined;
    case 'openToolFile':
      return text(m.toolUseId) && typeof m.index === 'number' && Number.isInteger(m.index) && m.index >= 0
        ? { type: 'openToolFile', toolUseId: m.toolUseId, index: m.index, ...line(m.line) }
        : undefined;
    case 'itemAction':
      if (!text(m.toolUseId) || !str(m.action) || !ITEM_ACTIONS.includes(m.action as ItemActionId)) return undefined;
      return { type: 'itemAction', toolUseId: m.toolUseId, action: m.action as ItemActionId };
    case 'openLink':
      return text(m.href) ? { type: 'openLink', href: m.href } : undefined;
    case 'rewindBefore':
    case 'forkBefore': {
      if (!positive(m.turn)) return undefined;
      const uuid = optional(m.uuid);
      return { type: m.type, turn: m.turn, ...(uuid !== undefined && uuid.length <= 100 ? { uuid } : {}) };
    }
    case 'setHonestyMode':
      return HONESTY_MODES.includes(m.mode as HonestyMode) ? { type: 'setHonestyMode', mode: m.mode as HonestyMode } : undefined;
    case 'setHonestyJudging':
      return HONESTY_JUDGINGS.includes(m.judging as HonestyJudging) ? { type: 'setHonestyJudging', judging: m.judging as HonestyJudging } : undefined;
    case 'setCheckHumanEdits':
      return typeof m.value === 'boolean' ? { type: 'setCheckHumanEdits', value: m.value } : undefined;
    case 'honestyTrust': {
      const rev = optional(m.rev);
      const checkout = optional(m.checkout);
      const path = optional(m.path);
      const fields = [m.rev, m.checkout, m.path].filter((v) => v !== undefined);
      if (fields.length !== [rev, checkout, path].filter((v) => v !== undefined).length) return undefined;
      if (path !== undefined && (rev !== undefined || checkout !== undefined)) return undefined;
      if ([rev, checkout, path].some((v) => v !== undefined && v.length > 1000)) return undefined;
      if (m.ask !== undefined && m.ask !== 'rev' && m.ask !== 'file') return undefined;
      return {
        type: 'honestyTrust',
        ...(rev !== undefined ? { rev } : {}),
        ...(checkout !== undefined ? { checkout } : {}),
        ...(path !== undefined ? { path } : {}),
        ...(m.ask !== undefined ? { ask: m.ask } : {}),
      };
    }
    case 'honestyClear':
      return typeof m.markId === 'number' && Number.isInteger(m.markId) ? { type: 'honestyClear', markId: m.markId } : undefined;
    case 'honestyMark':
      if (!text(m.path) || m.path.length > MAX_UNIT_TEXT) return undefined;
      if (typeof m.symbol !== 'string' || m.symbol.length > MAX_UNIT_TEXT) return undefined;
      return { type: 'honestyMark', path: m.path.trim(), symbol: m.symbol.trim() };
    case 'honestyDismiss': {
      const ids = m.recheckIds;
      if (!Array.isArray(ids) || ids.length === 0 || ids.length > MAX_RECHECK_IDS) return undefined;
      if (!ids.every((id) => Number.isSafeInteger(id))) return undefined;
      return { type: 'honestyDismiss', recheckIds: ids as number[] };
    }
    case 'stateReport':
      return typeof m.requestId === 'number' ? { type: 'stateReport', requestId: m.requestId, state: m.state } : undefined;
    default:
      return undefined;
  }
}

// ---------------------------------------------------------------- the shell of the view calu.chat

/*
 * In VSCode the view `calu.chat` holds a shell (`webview/shell.ts`) with one frame per root
 * folder, each running the chat script (requirement 85, agent/records/notes/vscode-multi-root-design.md,
 * section 3). The chat's own messages travel inside `pane` messages, tagged with the folder's
 * pane key; the rest is the shell's.
 *
 *     shell                                   extension host (PaneGroup)
 *     shellReady ------------------------->   panes {tabs, inView, pinned}
 *     pane {pane, message: WebviewMessage} ->  that pane's ChatViewProvider / ChatHost
 *                  <-------------------------  pane {pane, message: HostMessage}
 *     showPane {pane} (a tab was clicked) -->  panes {...} with the new pane in view
 *     setPin {pinned} -------------------->   panes {...}
 */

/** Longest pane key the host accepts (a folder's URI), in characters. */
export const MAX_PANE_KEY = 4096;

/** Messages from the shell to the extension host. */
export type ShellMessage =
  /** The shell loaded (also after a reload of the webview): the host answers with `panes`. */
  | { type: 'shellReady' }
  /** A message of the chat in the frame of the pane `pane`. */
  | { type: 'pane'; pane: string; message: WebviewMessage }
  /** The user clicked the tab of the pane `pane`. */
  | { type: 'showPane'; pane: string }
  /** The user switched the pin of the pane in view on or off. */
  | { type: 'setPin'; pinned: boolean };

/** Messages from the extension host to the shell. */
export type ShellHostMessage =
  /**
   * The panes, the pane in view and the pin; sent after `shellReady` and after every change.
   * `tabs` has one entry per pane, in order, also with one pane (the shell shows the strip
   * only with two or more). `inView` is the key of the pane whose frame is shown.
   */
  | { type: 'panes'; tabs: FolderTab[]; inView: string; pinned: boolean }
  /** A message for the chat in the frame of the pane `pane`. */
  | { type: 'pane'; pane: string; message: HostMessage };

/**
 * Check a pane key from the shell.
 *
 * @param raw Any JSON value.
 * @returns True for a string of at most `MAX_PANE_KEY` characters ("" names the pane of a
 *   window without a folder).
 */
function paneKey(raw: unknown): raw is string {
  return typeof raw === 'string' && raw.length <= MAX_PANE_KEY;
}

/**
 * Validate a message received from the shell.
 *
 * @param raw The value passed to `onDidReceiveMessage` (any JSON value).
 * @returns The typed message with only the known fields, or `undefined` if the type is
 *   unknown, a field has the wrong type, or the chat message inside `pane` is not valid
 *   (`parseWebviewMessage`). Never throws.
 */
export function parseShellMessage(raw: unknown): ShellMessage | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const m = raw as Record<string, unknown>;
  switch (m.type) {
    case 'shellReady':
      return { type: 'shellReady' };
    case 'pane': {
      if (!paneKey(m.pane)) return undefined;
      const message = parseWebviewMessage(m.message);
      return message ? { type: 'pane', pane: m.pane, message } : undefined;
    }
    case 'showPane':
      return paneKey(m.pane) ? { type: 'showPane', pane: m.pane } : undefined;
    case 'setPin':
      return typeof m.pinned === 'boolean' ? { type: 'setPin', pinned: m.pinned } : undefined;
    default:
      return undefined;
  }
}
