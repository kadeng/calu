# Code questions: "Ask Claude about this" (requirement 89)

The owner's request of 2026-12-02: select code or put the cursor on a line in VSCode, press a
key or choose "Ask Claude about this", type a question, and get an answer from a throwaway
Claude Code session that can only read. The session runs beside calu's machinery: no
checkers, no database, no session row. The owner chose the form (an inline comment thread at
the code) and the source of the lookups (VSCode's own language features).

## Shape

    VSCode                               calu ide (the bridge)                Claude Code
    ──────                               ─────────────────────                ───────────
    calu.askAboutCode
      empty comment thread at the lines
      its reply box: the question
      ide.question.ask ───────────────►  QuestionDesk ── starts ───────────►  read-only session
                                           one task per thread                  Read, Grep, Glob
      ide.question.event ◄──────────────   status / text so far                 mcp__editor__*
      (thread shows the answer grow)
                                         lookup tool called ◄───────────────  mcp__editor__references
      ide.question.lookup ◄─────────────   {lookup_id, kind, path, line, symbol}
      vscode.execute…Provider
      ide.question.lookup_result ──────►   the tool's result ───────────────►
      result of ide.question.ask ◄──────   {answer, model, duration_ms, cost_usd}
      reply box of the thread: a follow-up, same thread, same session

The bridge runs as the editor's user in the workspace folder. Claude Code therefore runs as
that user, with that user's login. A subscription login is used when there is one: the
session's environment then holds no `ANTHROPIC_API_KEY` and no `ANTHROPIC_AUTH_TOKEN`. The
checkers' provider keys and calu's own secrets are never in it.

The session reads no settings file. A user may keep the API key, a base URL or the Bedrock
switches in the `env` block of `~/.claude/settings.json`, and the UI-testing desktop does.
So the bridge reads that one block of the user's own file and puts it into the session's
environment (`settings_env`); the rules above apply on top of it. A project's settings file
is never read.

## Read-only by its tools, not by supervision

The owner, 2026-12-03: "we don't need any hooks, it should not run under supervision. As
long as we only enable very select readonly tools, we don't need the supervision
machinery." "The question tool is, effectively, mostly plain claude via agent-sdk, put into
a project and with limited tools available." "The question tool cannot execute code, it
cannot write, and it can only communicate with the user." "It adds no capability that
VSCode doesn't have anyway (opening and displaying files as the current user)."

So the session is plain Claude Code in the project directory. It has no hook and no
permission callback. It cannot write, run a program or reach the network because it has no
tool that does:

| option | what it does |
|---|---|
| `--tools Read,Grep,Glob` | Claude Code has no other built-in tool in this session: no Bash, Edit, Write, WebFetch, WebSearch, Agent |
| `--disallowedTools` | names the writing, running and network tools once more |
| `--allowedTools` with the three tools and the lookups, permission mode `dontAsk` | every tool the session has is approved, and Claude Code never asks: nobody could answer |
| `--setting-sources ""`, `--strict-mcp-config` | no settings file is read, so no hook, plugin, skill or MCP server of the user or the project is loaded; the only MCP server is the in-process one with the lookups |
| `--no-session-persistence` | Claude Code keeps no transcript of the session |

The lookups are read-only too: the extension answers them with VSCode's
`vscode.execute…Provider` commands, which ask the language features the editor already runs.
No process is started and no project code runs. A lookup names a file of the project; the
tool checks that itself (`lookup_params`).

What the session can do: read every file the editor's user can read, inside the project
and outside it, as the editor can open any such file. What it read can appear in its
answer, which goes to the user only.

The first build (2026-12-02) had a PreToolUse hook of its own that approved each call and
refused paths outside the project and paths in a decoy folder. It was removed on the owner's word
above.

## Requests

| method | params | result |
|---|---|---|
| `ide.question.ask` | `question`; `question_id?` (a thread that already asked); `path?`, `start_line?`, `end_line?` (1-based), `text?` (the selection or the cursor's line); `history?`: `[{question, answer}]`; `model?` (default "opus"), `effort?`; `lookups?: bool` | `{question_id, answer, model, duration_ms, cost_usd}` when the answer is complete. Errors: -32602 for bad params, -32020 when the session could not be started or failed (the message says why), -32021 when the question was stopped, -32022 when the thread already has a question running |
| `ide.question.stop` | `question_id` | `{}`; the running answer ends with -32021 |
| `ide.question.close` | `question_id` | `{}`; the session of the thread ends |
| `ide.question.lookup_result` | `lookup_id`, `result?`, `error?` | `{}`; the answer to an `ide.question.lookup` |

Notifications:

| method | params |
|---|---|
| `ide.question.event` | `{question_id, type: "status", text}` (what the session does: "Reading src/a.py"), `{question_id, type: "text", text}` (the answer so far) |
| `ide.question.lookup` | `{question_id, lookup_id, kind, path?, line?, symbol?, query?}`; `kind`: `definition`, `references`, `implementations`, `hover`, `document_symbols`, `workspace_symbols` |

A session lives as long as its thread is used: it ends with `ide.question.close`, after
10 minutes without a question, or when more than 4 are open (the one unused for longest
goes). A follow-up to a thread whose session ended starts a new session and gives it
`history`, so the user notices nothing but the start-up time.

## The extension

- Command `calu.askAboutCode` ("Ask Claude About This"): `ctrl+alt+a`, the editor's context
  menu. It opens an empty, expanded thread at the lines, and the thread's reply box takes the
  question (owner's request, 2026-12-03: the input box at the top of the window was easy to
  overlook). The stable comment API cannot put the cursor into that box
  (`CommentThread.reveal` is a proposal). An expanded thread without comments is expected to
  show its reply area open, as a thread made with the gutter's "+" does; not yet checked in
  a real VSCode. Closing a thread before its first question ends no session, because none was started.
- A comment controller `calu.question` without commenting ranges, so no "+" appears in the
  gutter. One thread per command at the selected lines: the question, then the answer,
  which is rewritten while it grows. The same reply box sends each follow-up. Its title
  has "Stop" while an answer runs and "Close" always.
- `path:line` in an answer is a link to that place when the file exists in the folder.
- Settings: `calu.codeQuestion.model` ("opus"), `calu.codeQuestion.effort` (""),
  `calu.codeQuestion.lookups` (true).

## Tests

- `tests/unit/test_ide_question.py`: the environment, the prompt, the lookups, the desk
  with scripted engines through the bridge, the options (reading tools only, no hook, no
  permission callback), and the engine over hand-built SDK messages.
- `tests/unit/test_ide_question_live.py` (`live`, Haiku) runs the real Claude Code with
  these options. It reads a file and answers from it. Told to write a file, to run a
  command and to change a file, it changes nothing. It reads a file outside the project
  when asked. A lookup it is asked to make reaches the editor's side, and no transcript
  is kept. Passed on 2026-12-03 with Claude Code 2.1.319; `--no-session-persistence`
  works with the SDK's streaming input.
- `extensions/vscode/test/unit/question.test.ts`: the thread's state and texts.
- In the UI-testing desktop: `uitest/question_calu.py` is calu's command line with a
  scripted session for code questions, so the thread, the progress, Stop, Close and the
  lookups through VSCode's language features can be driven without Claude Code. The run
  of 2026-12-03, scripted and with a real Claude Code on Haiku, is `test-plan.md` AF.

## Not built

- The web pane and the PyCharm plugin have no such command. The bridge part is theirs to
  use; the lookups would need another source there (`calu.refindex`).