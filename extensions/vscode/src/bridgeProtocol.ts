/**
 * The types of the bridge protocol. They say what the extension asks `calu ide` and what
 * `calu ide` tells the extension
 * (45923e43:agent/records/notes/vscode-extension-spec.md, sections 2 and 6).
 * They are written by hand. The session protocol that the bridge relays is in
 * `protocol.generated.ts`.
 *
 *     extension --request--> calu ide            ide.* and session.call {method, params}
 *     extension <--notification-- calu ide       session.event {method, params}, ide.link, ide.log,
 *                                                ide.question.event, ide.question.lookup
 *
 * Passwords (section 8): the extension sends the calu user password with `ide.unlock`, once per
 * bridge process; the bridge holds the user login it opened, and later requests carry no
 * password. An empty user password means calu never asks (no error -32010).
 *
 *     request --> error -32010 {needs, unlocked} --> ide.unlock {password} --> same request again
 *
 * No `vscode` import and no code besides constants and three small type guards.
 */

import type {
  CheckerInfo,
  InitializeResult,
  RecordedEvent,
  RequestMethod,
  RequestParams,
  RequestResults,
  SessionSnapshot,
} from './protocol.generated';
import type { ArcLineResult, ArcSnapshot } from './shared/arc';
import type { IdeCodaluUsesParams, IdeCodaluUsesResult } from './shared/callers';

// ------------------------------------------------------------------ error codes

/** Error codes of the bridge (JSON-RPC `error.code`). */
export const BridgeError = {
  /** A value was refused by calu's validation; the message says why. */
  INVALID_PARAMS: -32602,
  /**
   * A credential needs a password: `data.needs` names it, `data.unlocked` lists the logins the
   * bridge holds. Send `ide.unlock`, then repeat the request. Also the answer of `ide.unlock`
   * to a wrong password.
   */
  NEEDS_PASSWORD: -32010,
  /**
   * `ide.attach`: no session matches, an automatic reattach may not resume the session, or the
   * session cannot be reached. `ide.session.rename`: no session has the id.
   */
  NO_SESSION: -32011,
  /** `ide.attach`: several sessions match (`data.sessions`). */
  AMBIGUOUS_SESSION: -32012,
  /**
   * `ide.start`, and `ide.attach` when it resumes a stopped session: no `calu serve` answered
   * the request.
   */
  NO_SERVER: -32013,
  /**
   * `ide.start`, and `ide.attach` when it resumes a stopped session: the server did not start
   * the session (its message).
   */
  SERVER_REFUSED: -32014,
  /** `session.call`: no session is attached. */
  NOT_ATTACHED: -32015,
  /** `ide.checker.save`: the stored version differs (`data.version`, `data.instructions`). */
  CHECKER_CONFLICT: -32016,
  /** No usable database credential is stored, or the database cannot be reached. */
  NO_DATABASE: -32017,
  /**
   * `ide.start`, and `ide.attach` when it resumes a stopped session: the editor took the
   * request back with `ide.start.cancel`.
   */
  START_CANCELLED: -32018,
  /** `ide.question.ask`: the read-only session could not be started, or the answer failed. */
  QUESTION_FAILED: -32020,
  /** `ide.question.ask`: the answer was stopped (`ide.question.stop` or `.close`). */
  QUESTION_STOPPED: -32021,
  /** `ide.question.ask`: the thread's last question has no answer yet. */
  QUESTION_BUSY: -32022,
  /** `ide.codalu.uses`: codalu is not installed, does not read the file, or no unit is at the line. */
  CODALU_FAILED: -32050,
  /** JSON-RPC's code for a method the bridge does not have (an older calu). */
  METHOD_NOT_FOUND: -32601,
} as const;

/** `data` of error -32010. */
export interface NeedsPasswordData {
  /** Name of the login whose password is needed: "user". */
  needs: string;
  /** Names of the logins this bridge process already holds; missing means none. */
  unlocked?: string[];
}

/** `data` of error -32016. */
export interface CheckerConflictData {
  /** The version stored now. */
  version: number;
  /** The instructions stored now. */
  instructions: string;
}

// ------------------------------------------------------------------ results and params

/** Result of `ide.initialize`. */
export interface IdeInitializeResult {
  /** calu's version. */
  bridge_version: string;
  /** Version of the session protocol the bridge relays. */
  protocol_version: number;
  /** The workspace folder the bridge runs in (its working directory). */
  workspace: string;
  /**
   * What this bridge can do beyond the first version; missing from an older calu. "question":
   * it answers code questions (`ide.question.*`).
   */
  capabilities?: string[];
}

/** One line of the environment check (`ide.status`). */
export interface Finding {
  /** What was checked, e.g. "claude", "uv", "git", "tmux", "screen", "bwrap". */
  name: string;
  /** True if nothing is missing. */
  ok: boolean;
  level: 'ok' | 'missing' | 'note';
  /** What was found, e.g. "claude 2.1.80". */
  message: string;
  /** What to do about it; "" if nothing. */
  advice: string;
}

/** Result of `ide.status`. */
export interface IdeStatusResult {
  findings: Finding[];
  database: {
    reachable: boolean;
    /** Where the database is, without a secret. */
    place: string;
    /** Why it is not reachable; "" if it is. */
    problem: string;
  };
  server: {
    /** Number of sessions running on this host. */
    sessions_running: number;
    /**
     * Number of `calu serve` processes of this host that run: recorded and not ended, with a
     * heartbeat within the last minute, and not known to be gone; null (or missing, from an
     * older calu) when the bridge cannot tell.
     */
    servers_running?: number | null;
  };
  /** True if a protected credential exists and the bridge holds no login; missing means false. */
  locked?: boolean;
  /** Names of the logins the bridge holds; missing means none. */
  unlocked?: string[];
}

/** Result of `ide.unlock`. */
export interface IdeUnlockResult {
  /** Names of all logins the bridge holds after this request. */
  unlocked: string[];
  /** True if a reading request now finds a login without a password (always equal to `changing`). */
  reading: boolean;
  /** True if a request that changes settings now finds a login without a password (one login does both). */
  changing: boolean;
}

/** A running session of this host (`ide.sessions`.running). */
export interface RunningSession {
  id: string;
  /** Name given by the user ("" = none, at most 80 characters). */
  name?: string;
  /** The coding agent it runs on, e.g. "Claude Code"; absent from an older calu. */
  agent?: string;
  directory: string;
  /** Host the session runs on (other hosts are listed only with `all`). */
  hostname?: string;
  /** Session state as in `session.state`. */
  state: string;
  conversation_id: string | null;
  open_escalations: number;
  started_at: string;
  /** True if the session's process seems to be gone. */
  stale: boolean;
  /**
   * True if the session runs on this host and its directory is the workspace folder or an
   * ancestor of it.
   */
  here: boolean;
}

/** A stored conversation of the workspace (`ide.sessions`.stored). */
export interface StoredConversation {
  conversation_id: string;
  /** The last thing the user wrote in it. */
  last_input: string;
  turns: number;
  /** Seconds since its last entry. */
  age_s: number;
  /** True if a running session uses this conversation. */
  running: boolean;
  /** True if the conversation was started without calu. */
  outside: boolean;
  /** The coding agent it runs on and stays on, e.g. "Claude Code"; absent from an older calu. */
  agent?: string;
  /** The name a person gave its newest session, "" for none; absent from an older calu. */
  name?: string;
}

/** Result of `ide.sessions`. */
export interface IdeSessionsResult {
  running: RunningSession[];
  stored: StoredConversation[];
  /** True if a higher `limit` would return older conversations; absent from an older calu. */
  more?: boolean;
}

/** Result of `ide.attach` and `ide.start`. */
export interface IdeAttachResult {
  attached: true;
  session_id: string;
  initialize: InitializeResult;
  snapshot: SessionSnapshot;
  /** Recorded events after `after_seq`, oldest first. */
  events: RecordedEvent[];
  /** False if older events are no longer in the buffer (`snapshot` is then the only source). */
  complete: boolean;
}

/** One coding agent and model a new session can run on (`ide.agents`.agents). */
export interface AgentChoice {
  /** The agent's name in calu's settings, e.g. "pydantic_ai". */
  harness: string;
  /** The agent's name for people, e.g. "Claude Code". */
  name: string;
  /** The model as the agent names it; null for the agent's own default. */
  model: string | null;
}

/** Params of `ide.start`. */
export interface IdeStartParams {
  kind: 'new' | 'resume' | 'fork';
  /** The conversation to resume or fork. */
  conversation_id?: string | null;
  /**
   * Only with kind "resume": continue in a branch of the conversation that is cut before this
   * turn. The bridge refuses it with any other kind.
   */
  fork_before_turn?: number | null;
  /** First message of the session. */
  prompt?: string | null;
  /** The coding agent of a new session (`AgentChoice.harness`); absent for the default. */
  harness?: string | null;
  model?: string | null;
  effort?: string | null;
  project?: string | null;
  /** Name of the session (section 6). */
  name?: string | null;
}

/** One setting of calu (`ide.settings.get`.rows). */
export interface SettingRow {
  /** Dotted key, e.g. "claude.model". */
  key: string;
  /** Type as text for the user, e.g. "true/false", "text (or empty)". */
  type: string;
  /** The default as text for the user. */
  default: string;
  /** The default as a JSON value. */
  default_value?: unknown;
  description: string;
  /**
   * What is stored in the asked scope, else what the scope inherits (the global value in a
   * project, else the default), as a JSON value.
   */
  value: unknown;
  /** True if a value is stored in the asked scope (the row is "modified"). */
  is_set: boolean;
  /** Where the value comes from when `is_set` is false. */
  inherits?: 'global' | 'default';
  /**
   * Control kind computed by calu: "bool", "choice" (with `choices`), "int", "number", "text",
   * "model" (a model string), "markdown", "lines" (a list of strings), "json" (any other
   * value), "section" (a nested group of settings without a control of its own).
   */
  kind: string;
  /** Allowed values of a choice; empty or null otherwise. */
  choices?: string[] | null;
}

/** A checker definition as the settings list it. */
export interface CheckerRow {
  name: string;
  route: string;
  model: string;
  enabled: boolean;
  version: number;
  request_limit?: number | null;
  output_tokens_limit?: number | null;
  max_tokens?: number | null;
}

/** Result of `ide.settings.get`. */
export interface IdeSettingsResult {
  /** `Config.model_json_schema()`. */
  schema: Record<string, unknown>;
  rows: SettingRow[];
  checkers: CheckerRow[];
  /** Names of the projects that can have their own values. */
  projects: string[];
}

/** One model preset (`ide.models.presets`.presets). */
export interface ModelPreset {
  id: string;
  label: string;
  group: string;
  /** The model string; "" or null for calu's default. */
  model: string | null;
  /** What the preset needs (which key or sign-in). */
  note: string;
}

/** A role that has a model (`ide.models.presets`.roles). */
export interface ModelRole {
  /** Key for `ide.models.set`. */
  key: string;
  label: string;
  /** The stored model; "" means the default model. */
  model: string;
}

/** Result of `ide.models.presets`. */
export interface IdeModelsResult {
  presets: ModelPreset[];
  roles: ModelRole[];
  /** Claude Code's own model settings. */
  claude: { model: string | null; effort: string | null; use_bedrock: boolean };
  /** The model a role without a stored model uses. */
  default_model?: string;
}

/** Result of `ide.checker.get`. */
export interface IdeCheckerResult {
  name: string;
  route: string;
  model: string;
  version: number;
  enabled: boolean;
  instructions: string;
}

/** Result of `ide.rules.list`: every active rule, newest first; the attached session's scope. */
export interface IdeRulesResult {
  rules: IdeTemporaryRule[];
  /** The attached session's conversation, or `null`. */
  conversation: string | null;
  /** The attached session's project, or `null`. */
  project: string | null;
}

/** One temporary rule for the checkers, as `ide.rules.*` return it. */
export interface IdeTemporaryRule {
  id: number;
  text: string;
  scope: 'session' | 'project' | 'global';
  /** The project's name for scope "project". */
  project: string | null;
  /** The conversation id for scope "session". */
  conversation: string | null;
  created_by: string;
  origin: string;
  /** ISO 8601. */
  created_at: string;
  expires_at: string;
  removed_at: string | null;
  /** The rule in one line for a person: id, scope, end, text. */
  line: string;
  /** `ide.rules.list` only: whether the rule applies to the attached session. */
  applies?: boolean;
}

/**
 * Params of `ide.question.ask`. A read-only Claude Code session of the bridge answers a question
 * about the code (agent/records/notes/features-architecture.md).
 */
export interface IdeQuestionAskParams {
  /** The user's question. */
  question: string;
  /** The thread the question belongs to; the bridge keeps one session per thread. */
  question_id: string;
  /** The file the question is about, relative to the workspace folder. */
  path?: string;
  /** First and last line of the selection, 1-based; equal for the cursor's line. */
  start_line?: number;
  end_line?: number;
  /** The selected text, or the cursor's line. */
  text?: string;
  /** The thread's earlier exchanges, for a session that has to be started anew. */
  history?: { question: string; answer: string }[];
  /** Claude Code's model alias or id; the bridge's default is "opus". */
  model?: string;
  /** The reasoning effort; left out for Claude Code's default. */
  effort?: string;
  /** False gives the session no lookup tools (`ide.question.lookup`). */
  lookups?: boolean;
}

/** Result of `ide.question.ask`: the complete answer. */
export interface IdeQuestionAnswer {
  question_id: string;
  /** The answer, Markdown. */
  answer: string;
  /** The model that answered, as Claude Code names it; "" if it did not say. */
  model: string;
  duration_ms: number;
  /** What Claude Code reports as the cost; null if it reports none. */
  cost_usd: number | null;
}

/** The lookups a question session may ask the editor for (`ide.question.lookup`). */
export type LookupKind =
  | 'definition'
  | 'references'
  | 'implementations'
  | 'hover'
  | 'document_symbols'
  | 'workspace_symbols';

/** One place a lookup found; `path` is relative to the workspace folder if it is inside it. */
export interface LookupLocation {
  path: string;
  /** 1-based. */
  line: number;
  /** The line's text, trimmed. */
  text?: string;
}

/** One symbol a lookup found. */
export interface LookupSymbol {
  name: string;
  /** "class", "function", "method", ... */
  kind: string;
  path: string;
  line: number;
  /** The symbol that holds it, e.g. the class of a method. */
  container?: string;
}

/** The result of a lookup, as the bridge writes it out for the session. */
export type LookupResult =
  | { locations: LookupLocation[]; truncated?: boolean }
  | { symbols: LookupSymbol[]; truncated?: boolean }
  | { text: string };

/**
 * A parameter that the requests using stored data accept. Other clients send it. The extension
 * does not. It sends `ide.unlock` once instead (see `BridgeError.NEEDS_PASSWORD`).
 */
interface WithPassword {
  /** Password of the credential named by error -32010. */
  password?: string;
}

/** Bridge request method -> type of its `params`. */
export interface BridgeRequestParams {
  'ide.initialize': { client: string; client_version: string };
  'ide.status': Record<string, never>;
  /** The calu user password; a wrong one is answered with error -32010. */
  'ide.unlock': { password: string };
  'ide.sessions': { all?: boolean; limit?: number } & WithPassword;
  /**
   * `automatic`: true for a reattach the editor makes by itself. For such a reattach the
   * bridge does not resume a stopped session while another session runs in its directory,
   * if `serve.one_session_per_directory` is on there. `after_loss`: true if the reason is that
   * the attached session went away. The bridge then doesn't resume a session that ended while its
   * server went on, because somebody ended it. An older bridge ignores the member.
   */
  'ide.attach': { session: string | null; after_seq?: number; address?: string; token?: string; automatic?: boolean; after_loss?: boolean };
  'ide.detach': Record<string, never>;
  'ide.agents': WithPassword;
  'ide.start': IdeStartParams;
  'ide.start.cancel': Record<string, never>;
  'ide.session.rename': { session_id: string; name: string } & WithPassword;
  'session.call': { method: string; params: object };
  'ide.settings.get': { project?: string | null } & WithPassword;
  'ide.settings.set': { key: string; value: unknown; project?: string | null } & WithPassword;
  'ide.settings.unset': { key: string; project?: string | null } & WithPassword;
  'ide.models.presets': { project?: string | null } & WithPassword;
  /**
   * Stores one model for every role of `ide.models.presets`. `model`: a preset id, "default"
   * (stores none, so the default model is used) or a model string. `effort`: the checkers'
   * effort; leaving it out removes a stored one.
   */
  'ide.models.set_all': { model: string; effort?: string; project?: string | null } & WithPassword;
  'ide.models.set': { role: string; model: string; project?: string | null } & WithPassword;
  'ide.checker.get': { name: string } & WithPassword;
  'ide.checker.save': { name: string; instructions: string; base_version: number } & WithPassword;
  'ide.rules.list': WithPassword;
  /** `command`: the arguments of `/rule` as typed; or `text` with `duration` and `scope`. */
  'ide.rules.add': ({ command: string } | { text: string; duration?: string; scope?: 'session' | 'project' | 'global' }) & WithPassword;
  'ide.rules.remove': { id: number | string } & WithPassword;
  /** A piece of a project file (the file view of the browser pane); `path` relative to the workspace. */
  'ide.fs.read': { path: string; offset?: number; length?: number };
  /** Answered when the answer is complete; progress comes as `ide.question.event`. */
  'ide.question.ask': IdeQuestionAskParams;
  /** Ends the answer a thread waits for; its `ide.question.ask` fails with -32021. */
  'ide.question.stop': { question_id: string };
  /** Ends a thread's session. */
  'ide.question.close': { question_id: string };
  /** Who uses the function, method or class around a line, and what it uses (codalu). */
  'ide.codalu.uses': IdeCodaluUsesParams;
  /** ARC's chat channels: what the ARC view shows; `channel` chooses the one in view. */
  'ide.arc.snapshot': { channel?: string } & WithPassword;
  /** ARC: a line the person typed in the view, carried out as `calu arc` would. */
  'ide.arc.line': { channel: string; line: string } & WithPassword;
  /** The answer to an `ide.question.lookup` notification: `result`, or `error` (a message). */
  'ide.question.lookup_result': { lookup_id: string; result?: LookupResult; error?: string };
  'ide.shutdown': Record<string, never>;
}

/** Bridge request method -> type of its `result`. */
export interface BridgeRequestResults {
  'ide.initialize': IdeInitializeResult;
  'ide.status': IdeStatusResult;
  'ide.unlock': IdeUnlockResult;
  'ide.sessions': IdeSessionsResult;
  'ide.attach': IdeAttachResult;
  'ide.detach': Record<string, never>;
  /** What a new session in the workspace can run on, in the order to show it. */
  'ide.agents': { agents: AgentChoice[] };
  'ide.start': IdeAttachResult;
  /** How many waiting `ide.start` requests were taken back (each fails with -32018). */
  'ide.start.cancel': { cancelled: number };
  'ide.session.rename': { name: string };
  'session.call': unknown;
  'ide.settings.get': IdeSettingsResult;
  /** `offer`: a related switch to offer as well (D253); set only on the user's yes. */
  'ide.settings.set': { value: unknown; offer?: { key: string; text: string } };
  'ide.settings.unset': Record<string, never>;
  'ide.models.presets': IdeModelsResult;
  'ide.models.set_all': { changed: string[] };
  'ide.models.set': Record<string, never>;
  'ide.checker.get': IdeCheckerResult;
  'ide.checker.save': { version: number };
  /** Every active temporary rule, newest first; `conversation` and `project` of the attached session. */
  'ide.rules.list': IdeRulesResult;
  'ide.rules.add': { rule: IdeTemporaryRule };
  'ide.rules.remove': { rule: IdeTemporaryRule };
  /** `content_b64`: the bytes read; `size`: of the whole file; `eof`: the read reached its end. */
  'ide.fs.read': { content_b64: string; sha256: string; size: number; mode: number; eof: boolean };
  'ide.question.ask': IdeQuestionAnswer;
  'ide.question.stop': Record<string, never>;
  'ide.question.close': Record<string, never>;
  'ide.question.lookup_result': Record<string, never>;
  'ide.codalu.uses': IdeCodaluUsesResult;
  'ide.arc.snapshot': ArcSnapshot;
  'ide.arc.line': ArcLineResult;
  'ide.shutdown': Record<string, never>;
}

/** Name of a bridge request. */
export type BridgeMethod = keyof BridgeRequestParams;

/** Bridge notification method -> type of its `params`. */
export interface BridgeNotifications {
  /** One event of the attached session, in order; `params.seq` is included. */
  'session.event': { method: string; params: Record<string, unknown> };
  /**
   * The connection between the bridge and the session changed. `cause` comes with "lost"
   * (missing from an older calu): see `LostCause`.
   */
  'ide.link': { state: LinkState; message: string; cause?: LostCause; session_id?: string; complete?: boolean };
  'ide.log': { level: 'debug' | 'info' | 'warning' | 'error'; message: string };
  /**
   * Progress of a question's answer: "status" says what the session does ("Reading src/a.py"),
   * "text" carries the answer so far.
   */
  'ide.question.event': { question_id: string; type: 'status' | 'text'; text: string };
  /**
   * A question session asks the editor's language features. The editor answers with the
   * request `ide.question.lookup_result`. `path`, `line` (1-based) and `symbol` come with the
   * kinds about a place, `path` alone with "document_symbols", `query` with
   * "workspace_symbols".
   */
  'ide.question.lookup': {
    question_id: string;
    lookup_id: string;
    kind: LookupKind;
    path?: string;
    line?: number;
    symbol?: string;
    query?: string;
  };
}

/** State of the connection between the bridge and the attached session. */
export type LinkState = 'attached' | 'reconnecting' | 'lost';

/**
 * The reason the bridge gave up the connection (`ide.link lost` `cause`, set by
 * `calu.ide.link`). The values are: "unreachable", nothing answers at the session's address (its
 * process or its server stopped, or the network is down); "revoked", the token was revoked;
 * "restarted", the session was started again under a new id, which `ide.attach` finds by the old one;
 * "refused", the session refused the connection; "closed", the session closed every new
 * connection.
 */
export type LostCause = 'unreachable' | 'revoked' | 'restarted' | 'refused' | 'closed';

// ------------------------------------------------------------------ session requests

/**
 * Result type of a session request: the generated type, else an object without known members
 * (requests that answer `{}`).
 */
export type SessionResultOf<M extends RequestMethod> = M extends keyof RequestResults
  ? RequestResults[M]
  : Record<string, unknown>;

/** Params type of a session request (re-exported for `Bridge.session`). */
export type SessionParamsOf<M extends RequestMethod> = RequestParams[M];

/** A checker as either source lists it (`ide.settings.get`.checkers or `checkers.get`). */
export type AnyChecker = Pick<CheckerRow, 'name' | 'route' | 'model'> | Pick<CheckerInfo, 'name' | 'route' | 'model'>;

// ------------------------------------------------------------------ type guards for error data

/**
 * Read the credential name from the `data` of error -32010.
 *
 * @param data The error's `data` member (any JSON value).
 * @returns The name in `data.needs`, or `undefined` if `data` has no such string.
 */
export function neededCredential(data: unknown): string | undefined {
  if (typeof data !== 'object' || data === null) return undefined;
  const needs = (data as Record<string, unknown>).needs;
  return typeof needs === 'string' && needs ? needs : undefined;
}

/**
 * Read the names of the held logins from the `data` of error -32010, from an `ide.unlock`
 * result or from an `ide.status` result.
 *
 * @param data Any JSON value; an object with a member `unlocked` is expected.
 * @returns The strings in `data.unlocked`; `[]` if the member is missing or not an array.
 *   Members that are not non-empty strings are left out.
 */
export function unlockedLogins(data: unknown): string[] {
  if (typeof data !== 'object' || data === null) return [];
  const unlocked = (data as Record<string, unknown>).unlocked;
  if (!Array.isArray(unlocked)) return [];
  return unlocked.filter((name): name is string => typeof name === 'string' && name !== '');
}

/**
 * Read the stored checker from the `data` of error -32016.
 *
 * @param data The error's `data` member (any JSON value).
 * @returns Version and instructions, or `undefined` if a member is missing or has another type.
 */
export function checkerConflict(data: unknown): CheckerConflictData | undefined {
  if (typeof data !== 'object' || data === null) return undefined;
  const { version, instructions } = data as Record<string, unknown>;
  return typeof version === 'number' && typeof instructions === 'string' ? { version, instructions } : undefined;
}
