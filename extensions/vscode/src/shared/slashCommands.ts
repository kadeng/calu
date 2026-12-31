/**
 * Slash commands of the composer (pure): the command table, the completion list and what a
 * submitted command does.
 *
 *     input "/mo"            ──completions()──►  [/model …]              (list above the composer)
 *     input "/model so"      ──completions()──►  [sonnet]                (values of the command)
 *     Enter on "/model opus" ──resolveSlash()──► {kind: "message", message: {type: "setModel", model: "opus"}}
 *     Enter on "/compact"    ──resolveSlash()──► {kind: "chat"}          (sent to Claude Code as text)
 *     Enter on "/sessions"   ──resolveSlash()──► {kind: "ui", action: "sessions"}
 *
 * Commands of Claude Code are sent as chat text; Claude Code runs them. Commands of the
 * extension post the matching webview message or open a part of the view. A "/word" that is
 * not in the table is sent as chat text too (a custom command of the project).
 */

import type { ConversationSettingSetParams } from '../protocol.generated';
import { LEVELS, LEVEL_IDS, PERMISSION_MODES, PERMISSION_MODE_TEXTS, levelOf, type LevelId, type PermissionModeId } from './levels';
import { CLAUDE_EFFORTS, CLAUDE_MODELS, HONESTY_MODES, isConversationId, type ClaudeEffort, type HonestyMode, type WebviewMessage } from './messages';
import { CLAUDE_AGENT, type AgentView, type ViewState } from './viewState';

/** One slash command. */
export interface SlashCommand {
  /** The name without the slash, e.g. "model". */
  name: string;
  /** One line for the completion list. */
  description: string;
  /** "claude": sent as chat text; "calu": an action of the extension. */
  source: 'claude' | 'calu';
  /** Values the command takes as its argument (offered after "/name "); empty if none. */
  values: readonly { value: string; description: string }[];
}

/**
 * Build a command entry.
 *
 * @param name The name without the slash.
 * @param source "claude" or "calu".
 * @param description One line for the list.
 * @param values Argument values with their descriptions.
 * @returns The entry.
 */
function command(name: string, source: SlashCommand['source'], description: string, values: SlashCommand['values'] = []): SlashCommand {
  return { name, description, source, values };
}

/**
 * Commands of Claude Code that are always offered (sent as chat text). Each one was run
 * through calu against a real Claude Code (CLI 2.1.327). Claude Code handles each one as a
 * command and does not send it to the model as a prompt. `/compact` still calls the model to
 * write its summary:
 *
 *     /compact   replaces the conversation by a summary; the summary is shown
 *     /clear     Claude forgets the conversation; the transcript stays and a notice says so
 *     /usage     prints cost, durations and tokens by model (the same text as /cost)
 *     /cost      prints cost, durations and tokens by model
 *     /context   prints a table of what fills the context window
 *
 * `/help` is not in the list: a session without a terminal answers "/help isn't available in
 * this environment."
 */
export const CLAUDE_COMMANDS: readonly SlashCommand[] = [
  command('compact', 'claude', "Summarize the conversation to free context (optional: what to keep)"),
  command('clear', 'claude', 'Claude forgets the conversation; the transcript here stays'),
  command('usage', 'claude', 'Show cost, durations and tokens of the session'),
  command('context', 'claude', 'Show what fills the context window'),
  command('cost', 'claude', 'Show cost, durations and tokens of the session'),
];

/** Commands of the extension. */
export const CALU_COMMANDS: readonly SlashCommand[] = [
  command('model', 'calu', 'Change the model of the running session', CLAUDE_MODELS.map((m) => ({ value: m, description: m === 'default' ? "The agent's default model" : `The latest ${m} model` }))),
  command('effort', 'calu', 'Change the thinking effort of this conversation (from its next resume or fork)', CLAUDE_EFFORTS.map((e) => ({ value: e, description: e === 'default' ? "The agent's default effort" : '' }))),
  command('level', 'calu', 'Change the supervision level', LEVELS.map((l) => ({ value: l.id, description: l.name }))),
  command('mode', 'calu', "Switch Claude Code's permission mode", PERMISSION_MODES.map((m) => ({ value: m, description: PERMISSION_MODE_TEXTS[m].description }))),
  command('honesty', 'calu', 'Change the code honesty mode', [
    { value: 'off', description: 'No honesty tracking' },
    { value: 'track', description: 'Track marks and unreviewed files' },
    { value: 'enforce-commit', description: 'A git commit needs a clean state; project code may run before' },
    { value: 'enforce', description: 'Running project code and commits need a clean state' },
  ]),
  command('trust', 'calu', 'Trust a commit as honest: /trust [worktree] [commit, branch or tag] (default HEAD)'),
  command('trust-file', 'calu', "Trust a file's present content as honest: /trust-file [path]"),
  command('honesty-review', 'calu', 'Review the unreviewed and marked files for honesty now'),
  command('honesty-review-stop', 'calu', 'Stop the running honesty review; its files stay unreviewed'),
  command('checkers', 'calu', 'Edit the instructions of a checker'),
  command('checker-context', 'calu', 'Show the conversation as the checkers see it'),
  command('sessions', 'calu', 'Switch to another running session'),
  command('new', 'calu', 'Start a new session'),
  command('start', 'calu', 'Take the conversation of this chat up again, or the one named: /start [conversation id]'),
  command('fork', 'calu', 'Fork the conversation into a new session'),
  command('rename', 'calu', 'Rename the attached session'),
  command('settings', 'calu', "Open calu's settings"),
  command('interrupt', 'calu', 'Interrupt the running turn'),
  command('btw', 'calu', 'Ask a side question beside the running work: /btw [question]'),
  command('statusbar', 'calu', 'A summary of the work on a schedule: /statusbar on | off | [N | Nm | Ns] [instructions]', [
    { value: 'on', description: 'Switch the status bar on (every 10 interactions unless set otherwise)' },
    { value: 'off', description: 'Switch the status bar off' },
  ]),
  command('rule', 'calu', 'Add a temporary rule for the checkers: /rule [3d] [--project | --global] text (1m to 7d, default 1d, this session)'),
  command('rules', 'calu', 'List the active temporary rules'),
  command('rule-remove', 'calu', 'Remove a temporary rule: /rule-remove <id>'),
  command('join', 'calu', 'Join this session into an ARC chat channel: /join #channel [as nick] [wake off|mention|all]'),
  command('leave', 'calu', 'Take this session out of an ARC chat channel: /leave #channel'),
  command('arc', 'calu', 'ARC chat channels of this session: /arc join|part|wake|nick|who #channel …, /arc list, /arc #channel text', [
    { value: 'list', description: "This session's channels" },
  ]),
];

/**
 * Return one of the extension's commands as it is for a coding agent.
 *
 * @param entry The command, with the choices for Claude Code.
 * @param agent The session's coding agent.
 * @returns "/model", "/effort" and "/mode" with the agent's own models, efforts or modes to
 *   choose from, "default" before the models and the efforts; every other command as it is.
 *   `undefined` for "/effort", "/mode" and "/btw" if the agent has no efforts, no modes or no
 *   side questions. "/model" is always returned, because it takes any model name.
 */
function forAgent(entry: SlashCommand, agent: AgentView): SlashCommand | undefined {
  const choice = (value: string): SlashCommand['values'][number] =>
    entry.values.find((v) => v.value === value) ?? { value, description: '' };
  const offered = { model: ['default', ...agent.models], effort: ['default', ...agent.efforts], mode: agent.modes }[entry.name];
  if (entry.name === 'btw' && !agent.sideQuestions) return undefined;
  if (offered === undefined) return entry;
  return entry.name === 'model' || offered.some((v) => v !== 'default') ? { ...entry, values: offered.map(choice) } : undefined;
}

/**
 * Return the full command table.
 *
 * @param agent The coding agent of the session. Claude Code's own commands are offered for
 *   Claude Code only.
 * @param reported Names of further commands of the agent, by default those its session
 *   reported (with or without the slash); names already in the table are ignored, and so are names with characters other
 *   than letters, digits, `_`, `:`, `.` and `-`.
 * @returns The extension's commands (`forAgent`), Claude Code's built-in ones and the reported
 *   ones, sorted by name.
 */
export function allCommands(agent: AgentView = CLAUDE_AGENT, reported: readonly string[] = agent.commands): SlashCommand[] {
  const own = CALU_COMMANDS.map((c) => forAgent(c, agent)).filter((c) => c !== undefined);
  const table = [...own, ...(agent.harness === CLAUDE_AGENT.harness ? CLAUDE_COMMANDS : [])];
  const known = new Set(table.map((c) => c.name));
  for (const raw of reported) {
    const name = raw.replace(/^\//, '').trim();
    if (!/^[\w:.-]+$/.test(name) || known.has(name)) continue;
    known.add(name);
    table.push(command(name, 'claude', `Command of ${agent.harness === CLAUDE_AGENT.harness ? 'Claude Code' : agent.name}`));
  }
  return table.sort((a, b) => a.name.localeCompare(b.name));
}

/**
 * Return the values in force of the commands that choose one: what "/model", "/effort",
 * "/level", "/mode" and "/honesty" would change.
 *
 * @param view The chat's state.
 * @returns The value per command name. The model is the session's; the effort is the one the
 *   conversation chose for its next start, else the one it runs with. A value can be one that
 *   its command does not offer: the level "custom", a permission mode that only a tool call
 *   enters, or "unknown" for a mode the session did not report.
 */
export function presentValues(view: Pick<ViewState, 'session' | 'conversation' | 'autoEscalate' | 'permissionMode' | 'honesty'>): Record<'model' | 'effort' | 'level' | 'mode' | 'honesty', string> {
  return {
    model: view.session.model ?? 'default',
    effort: view.conversation.own[`${view.session.agent.harness}.effort`] ?? view.session.effort ?? 'default',
    level: levelOf(view.autoEscalate),
    mode: view.permissionMode ?? 'unknown',
    honesty: view.honesty?.mode || 'off',
  };
}

/**
 * Return the value in force of a setting that a conversation can hold itself, as the selectors
 * and the "(now)" row of the completion list show it. A choice of this value has nothing to
 * change: storing it would pin the conversation to it, and a later change of calu's settings
 * would no longer reach the conversation.
 *
 * @param view The chat's state.
 * @param key "honesty.mode", "honesty.judging", or the effort or the reporting level of the
 *   session's harness.
 * @returns The value; for the effort the one of `presentValues`.
 */
export function presentSetting(view: Parameters<typeof presentValues>[0], key: ConversationSettingSetParams['key']): string {
  if (key === 'honesty.judging') return view.conversation.honestyJudging;
  if (key.endsWith('.report_verbosity')) return view.session.reportVerbosity;
  const present = presentValues(view);
  return key === 'honesty.mode' ? present.honesty : present.effort;
}

/** One row of the completion list. */
export interface Completion {
  /** Shown text, e.g. "/model", "sonnet" or, for the value in force, "sonnet (now)". */
  label: string;
  description: string;
  /** "claude", "calu" or "value" (an argument value). */
  kind: 'claude' | 'calu' | 'value';
  /** The composer text after accepting the row with Tab. */
  insert: string;
  /** True if accepting with Enter should submit `insert` at once (nothing more to type). */
  submit: boolean;
}

/**
 * Compute the completion list for the composer text. The view selects the first row, so the
 * first row is what Enter does.
 *
 * @param text The whole composer text.
 * @param commands The command table (`allCommands()`).
 * @param present The value in force by command name (`presentValues()`); without an entry, no
 *   value of the command is marked.
 * @returns Empty unless the text is one line that starts with "/". For "/<part>": the command
 *   named `part`, those whose name starts with it, then those that contain it. For
 *   "/<name> <part>" of a command with values: its values, filtered the same way. Among values
 *   that match equally well the one in force comes first, and its label ends with " (now)": Enter
 *   on "/<name> " changes nothing. If the command does not offer the value in force, "/<name> "
 *   starts with a row for it that does nothing. A command with values inserts "/name " and is not
 *   submitted. A command whose name contains `part` but does not start with it is not submitted
 *   either. Other rows are submitted on Enter.
 */
export function completions(text: string, commands: readonly SlashCommand[], present: Readonly<Record<string, string>> = {}): Completion[] {
  if (!text.startsWith('/') || text.includes('\n')) return [];
  const m = /^\/(\S*)(?:\s+(\S*))?$/.exec(text);
  if (!m) return [];
  const rank = <T>(items: readonly T[], key: (item: T) => string, part: string): T[] => {
    const p = part.toLowerCase();
    // 0: the name itself, 1: it starts with the text, 2: it contains it. The sort keeps the order of equals.
    const distance = (i: T): number => (key(i).toLowerCase() === p ? 0 : key(i).toLowerCase().startsWith(p) ? 1 : 2);
    return items.filter((i) => key(i).toLowerCase().includes(p)).sort((a, b) => distance(a) - distance(b));
  };
  if (m[2] === undefined) {
    return rank(commands, (c) => c.name, m[1]).map((c) => ({
      label: `/${c.name}`,
      description: c.description,
      kind: c.source,
      insert: c.values.length > 0 ? `/${c.name} ` : `/${c.name}`,
      // A name that only contains the text is a guess: `/stop` must not run `/honesty-review-stop`.
      submit: c.values.length === 0 && c.name.toLowerCase().startsWith(m[1].toLowerCase()),
    }));
  }
  const cmd = commands.find((c) => c.name === m[1]);
  if (!cmd || cmd.values.length === 0) return [];
  const now = Object.hasOwn(present, cmd.name) ? present[cmd.name] : undefined;
  const values = [...cmd.values.filter((v) => v.value === now), ...cmd.values.filter((v) => v.value !== now)];
  const rows = rank(values, (v) => v.value, m[2]).map((v) => ({
    label: v.value === now ? `${v.value} (now)` : v.value,
    description: v.description,
    kind: 'value' as const,
    insert: `/${cmd.name} ${v.value}`,
    submit: true,
  }));
  if (now === undefined || m[2] !== '' || values[0].value === now) return rows;
  return [{ label: `${now} (now)`, description: 'Stays unless you choose another entry', kind: 'value', insert: `/${cmd.name} `, submit: false }, ...rows];
}

/** Parts of the view a command opens. */
export type SlashUiAction = 'sessions' | 'model' | 'effort' | 'level' | 'permission' | 'honesty' | 'side';

/** What submitting a composer text that starts with "/" does. */
export type SlashResult =
  /** Send the text to Claude as a chat message. */
  | { kind: 'chat' }
  /** Post this message to the host. */
  | { kind: 'message'; message: WebviewMessage }
  /** Open a part of the view (the command needs a choice). */
  | { kind: 'ui'; action: SlashUiAction }
  /** Do nothing and show `text` near the input. */
  | { kind: 'error'; text: string };

/**
 * Decide what a submitted composer text does.
 *
 * @param text The composer text (trimmed by the caller or not).
 * @param attachedId Id of the attached session, or `null`.
 * @returns "chat" for a text that does not start with "/", for Claude Code's commands and for
 *   unknown commands; the message or view action of an extension command. "/btw question" is
 *   the side question `sideAsk`, and "/btw" alone opens the side questions. "/join", "/leave"
 *   and "/arc" become the ARC command `arcCommand` of the attached session ("/leave #ch" is
 *   "part #ch"). "/model NAME" accepts any name of up to 100 characters without white space,
 *   not only the listed models. "/start" and "/start ID" are `startConversation`
 *   without and with the conversation id, also without an attached session; an ID that is
 *   no UUID is an "error".
 *
 *   "error" in these cases: an argument of "/effort", "/level", "/mode" or "/honesty" that is
 *   not one of the command's values (for "/model": not such a name); a command that needs an
 *   argument and has none; a command that needs a session while none is attached; a "/trust"
 *   with more than two words, a "/rule-remove" with no id, a "/new" with a text. The arguments of "/statusbar",
 *   "/join", "/leave", "/arc" and "/rule" are passed on unchecked; "/statusbar" alone passes
 *   on an empty command. Other commands ignore an argument they do not take.
 */
export function resolveSlash(text: string, attachedId: string | null): SlashResult {
  const m = /^\/([\w:.-]+)(?:\s+([\s\S]*))?$/.exec(text.trim());
  if (!m) return { kind: 'chat' };
  const cmd = CALU_COMMANDS.find((c) => c.name === m[1]);
  if (!cmd) return { kind: 'chat' };
  const arg = (m[2] ?? '').trim();
  const needsSession = (message: WebviewMessage): SlashResult =>
    attachedId ? { kind: 'message', message } : { kind: 'error', text: `/${cmd.name} needs an attached session.` };
  const value = (): string | undefined => (cmd.values.some((v) => v.value === arg) ? arg : undefined);
  const badValue = (): SlashResult => ({
    kind: 'error',
    text: `/${cmd.name} takes one of: ${cmd.values.map((v) => v.value).join(', ')}.`,
  });
  switch (cmd.name) {
    case 'model':
      if (!arg) return { kind: 'ui', action: 'model' };
      return /^\S{1,100}$/.test(arg)
        ? needsSession({ type: 'setModel', model: arg })
        : { kind: 'error', text: '/model takes one model name of at most 100 characters, without spaces.' };
    case 'effort':
      if (!arg) return { kind: 'ui', action: 'effort' };
      return value() ? { kind: 'message', message: { type: 'setEffort', effort: arg as ClaudeEffort } } : badValue();
    case 'level':
      if (!arg) return { kind: 'ui', action: 'level' };
      return (LEVEL_IDS as readonly string[]).includes(arg) ? needsSession({ type: 'setLevel', level: arg as LevelId }) : badValue();
    case 'mode':
      if (!arg) return { kind: 'ui', action: 'permission' };
      return (PERMISSION_MODES as readonly string[]).includes(arg)
        ? needsSession({ type: 'setPermissionMode', mode: arg as PermissionModeId })
        : badValue();
    case 'honesty':
      if (!arg) return { kind: 'ui', action: 'honesty' };
      return (HONESTY_MODES as readonly string[]).includes(arg) ? { kind: 'message', message: { type: 'setHonestyMode', mode: arg as HonestyMode } } : badValue();
    case 'trust': {
      // As in `calu attach`: "/trust", "/trust REV" or "/trust WORKTREE REV"; the host asks first.
      const target = trustArgs(arg);
      if (!target) return { kind: 'error', text: '/trust takes at most a worktree and a commit, branch or tag.' };
      return needsSession({ type: 'honestyTrust', ...target });
    }
    case 'trust-file':
      return needsSession(arg ? { type: 'honestyTrust', path: arg } : { type: 'honestyTrust', ask: 'file' });
    case 'honesty-review':
      return needsSession({ type: 'honestyReview' });
    case 'honesty-review-stop':
      return needsSession({ type: 'honestyReviewStop' });
    case 'checkers':
      return { kind: 'message', message: { type: 'editChecker' } };
    case 'checker-context':
      return needsSession({ type: 'showContext' });
    case 'sessions':
      return { kind: 'ui', action: 'sessions' };
    case 'new':
      // A first message typed after the command would be lost: the new chat opens empty.
      return arg
        ? { kind: 'error', text: '/new takes no text. Send /new alone, then type the message in the new chat.' }
        : { kind: 'message', message: { type: 'newSession' } };
    case 'start':
      // As `/start` of the terminal clients; the host resumes the conversation in this folder.
      // No attached session is needed: the conversation of a session that ended can be named.
      if (!arg) return { kind: 'message', message: { type: 'startConversation' } };
      return isConversationId(arg)
        ? { kind: 'message', message: { type: 'startConversation', conversationId: arg } }
        : { kind: 'error', text: '/start takes a conversation id (a UUID), or nothing for the conversation of this chat.' };
    case 'fork':
      return needsSession({ type: 'forkConversation' });
    case 'rename':
      return attachedId
        ? { kind: 'message', message: { type: 'renameSession', sessionId: attachedId } }
        : { kind: 'error', text: '/rename needs an attached session.' };
    case 'settings':
      return { kind: 'message', message: { type: 'openSettings' } };
    case 'interrupt':
      return needsSession({ type: 'interrupt' });
    case 'btw':
      // Never chat text: as a chat message it would wait in the queue until the turn ends.
      if (!arg) return { kind: 'ui', action: 'side' };
      return needsSession({ type: 'sideAsk', question: arg });
    case 'statusbar':
      // The session parses the text ("" only reports the settings); never chat text.
      return needsSession({ type: 'setStatusbar', command: arg });
    case 'rule':
      // Never chat text: the chat host stores the rule through the bridge (`ruleAdd` in
      // chatHost.ts, `ide.rules.add`). No attached session is required here, because a rule for
      // a project or for every project needs none. The bridge refuses a session rule without one.
      if (!arg) return { kind: 'error', text: '/rule needs a text: /rule [3d] [--session | --project | --global] text' };
      return { kind: 'message', message: { type: 'ruleAdd', command: arg } };
    case 'rules':
      return { kind: 'message', message: { type: 'rulesList' } };
    case 'rule-remove': {
      const id = /^#?(\d{1,15})$/.exec(arg);
      if (!id || Number(id[1]) < 1) return { kind: 'error', text: '/rule-remove needs the id of a rule; /rules lists them.' };
      return { kind: 'message', message: { type: 'ruleRemove', id: Number(id[1]) } };
    }
    case 'join':
      // ARC: never chat text, so Claude does not read the line; the session carries it out.
      if (!arg) return { kind: 'error', text: '/join needs a channel: /join #channel [as nick] [wake off|mention|all]' };
      return needsSession({ type: 'arcCommand', command: `join ${arg}` });
    case 'leave':
      if (!arg) return { kind: 'error', text: '/leave needs a channel: /leave #channel' };
      return needsSession({ type: 'arcCommand', command: `part ${arg}` });
    case 'arc':
      if (!arg) return { kind: 'error', text: '/arc needs a command: /arc join #channel, /arc list, /arc #channel text, …' };
      return needsSession({ type: 'arcCommand', command: arg });
    default:
      return { kind: 'chat' };
  }
}

/**
 * Read the arguments of `/trust` the way `calu attach` reads them: none (HEAD), "REV", or
 * "WORKTREE REV". REV is a commit id, a branch or a tag; WORKTREE a name that the honesty state
 * lists.
 *
 * @param text The arguments as typed (may be blank).
 * @returns `{}` for none, `{rev}` for one word, `{checkout, rev}` for two; `undefined` for more.
 */
export function trustArgs(text: string): { rev?: string; checkout?: string } | undefined {
  const words = text.split(/\s+/).filter((w) => w !== '');
  if (words.length > 2) return undefined;
  if (words.length === 2) return { checkout: words[0], rev: words[1] };
  return words.length === 1 ? { rev: words[0] } : {};
}

/**
 * Build the chat notice that answers `/rules`.
 *
 * @param rules The active temporary rules as `ide.rules.list` returns them: `line` is the rule
 *   in one line, `applies` whether it applies to the attached session.
 * @returns "No temporary rules are active." without rules. Otherwise one line per rule: first
 *   the rules that apply to the attached session, then, under their own heading, the rules of
 *   other sessions and projects. The text ends with a line that says how to remove a rule.
 */
export function rulesNotice(rules: readonly { line: string; applies?: boolean }[]): string {
  if (rules.length === 0) return 'No temporary rules are active.';
  const mine = rules.filter((r) => r.applies !== false);
  const others = rules.filter((r) => r.applies === false);
  const lines: string[] = [];
  if (mine.length > 0) lines.push('Temporary rules that apply to this session:', ...mine.map((r) => r.line));
  if (others.length > 0) lines.push('Temporary rules of other sessions and projects:', ...others.map((r) => r.line));
  lines.push('/rule-remove <id> removes one.');
  return lines.join('\n');
}
