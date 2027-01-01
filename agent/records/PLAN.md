# calu: architecture and decision index

`HANDOFF.md` tracks what is in flight. Owner requirements live in [REQUIREMENTS.md](REQUIREMENTS.md).
Subsystem deep dives ("why it is built this way") live in `agent/records/notes/`:

| Architecture note | Covers |
|---|---|
| [honesty-architecture.md](notes/honesty-architecture.md) | Unit graph, two-pointer ledger, background `ChangeQueue`, per-checkout isolation, merge gap, `WriteLog` attribution, honesty graph |
| [harnesses-architecture.md](notes/harnesses-architecture.md) | `calu.harness.api` boundary, Claude Code adapter, Antigravity CLI (`agy`) dual gate, Calu's own Pydantic AI coding harness |
| [locking-and-worktrees.md](notes/locking-and-worktrees.md) | Multi-worktree checkouts, optional `calu.locking` scheme, generation re-checks, thread and file backends |
| [clients-architecture.md](notes/clients-architecture.md) | `calu ide` bridge, VSCode extension & shared web chat pane, multi-root tabs, spectator mode, Android app & loopback mTLS proxy, `ide.fs.*` |
| [features-architecture.md](notes/features-architecture.md) | Dev containers & `calu wizard`, ARC (agent relay chat), temporary rules, VSCode code questions, unchecked mode |
| [external-quirks.md](notes/external-quirks.md) | Empirical measurements on Claude Code CLI, Agent SDK hooks/timeouts, bubblewrap, root privilege drops, and PostgreSQL hardening |
| [open-designs-and-limits.md](notes/open-designs-and-limits.md) | Designs not built, accepted risks, known gaps, dead ends, rulings of the owner, and how to read a removed note |

## 1. Goal and architecture

calu supervises coding-agent sessions (Claude Code, Antigravity CLI, and calu's built-in Pydantic AI
harness) unsupervised for long stretches on Linux, checked by LLM checker agents and humans, with
PostgreSQL as the central store.

```
            ┌──────── clients (any machine) ────────┐
            │ TUI · VSCode · web UI/pane · Android  │
            └───────────────────┬───────────────────┘
                                │ WebSocket JSON-RPC / calu ide (stdio / SSH)
┌───────────────────────────────┼────────── trusted zone (Linux host) ──────────────┐
│  calu serve / calu run        ▼                                                   │
│   ├─ bus: state snapshot + event replay to subscribed clients                     │
│   ├─ harness adapter: ToolGate pre/post hooks + normalized ToolCall               │
│   ├─ rules engine, checkers, narrator, context builder, code honesty + codalu     │
│   └─ store: steps, checker_runs, escalations, config, LISTEN/NOTIFY ──────────────┼──► PostgreSQL
│                               │                                                   │
│  coding agent process ◄───────┘  (separate OS user when calu runs as root)        │
│   ▼                                                                               │
│  sandbox (bubblewrap): own PID/mount ns, writable workspace, secrets hidden       │
└───────────────────────────────────────────────────────────────────────────────────┘
```

Session states: `starting -> idle <-> running -> checking -> tool_call -> running` (with
`checking -> escalated -> tool_call | running`, and terminal `stopped | failed`).

### Threat model (D4, D193, D206)

Untrusted code executed by the agent must not read or modify calu's configuration, rules,
instructions, credentials, or process; alter the agent's hook wiring; approve its own escalations;
or leave detached unchecked daemons running. No workspace file (`AGENTS.md`, `CLAUDE.md`, skills)
is ever injected as checker instructions (D193). Security overview: [security.md](notes/security.md).

### Multi-checker routing (D81)

A route (`command`, `edit`, `changeset`, `subagent`) carries a list of enabled checkers that run
concurrently. Verdicts combine **most-restrictive-wins**: any `DENY` denies, else any `ESCALATE`
escalates, else `PASS`; overriding auto mode with `ALLOW` requires unanimity.

## 2. Decisions (`D1`–`D407`)

Full historical prose for older decisions lives in git history (prior to the 2026-12-31 records
cleanup). Every decision ID cited by code and tests is preserved below.

| # | Decision |
|---|---|
| D1 | **Python 3.14, managed with uv** (2026-11-09). Installable as one `calu` command via `uv tool install`. |
| D2 | **Clients connect over WebSocket with JSON-RPC** (2026-11-09), front-end-neutral protocol extended for multiple concurrent clients. |
| D3 | **PostgreSQL is the central store** (2026-11-09): configuration, rules, checker definitions, session/step history, escalations; no token streaming in DB. |
| D4 | **The sandbox boundary encloses tool calls, not the coding agent** (2026-11-09). |
| D5 | **Checkers AND Claude Code's auto mode** (2026-11-09): in auto mode a step needs both checkers and auto-mode classifier; `PASS` returns no override, `ALLOW` overrides. |
| D6 | **All configuration and security settings live in the database** (2026-11-09), out of agent write reach. |
| D7 | **Linux only** (2026-11-09) for the host running calu and agents; clients may run anywhere. |
| D8 | **Password-protected start, credentials dropped before Claude starts** (superseded by D206). |
| D9 | **Agent authentication stays external** (claude.ai login, Bedrock, Vertex, etc.); calu does no billing check. |
| D10 | **sitl code is ported into calu** (2026-11-09) under GPL-2.0 with unit tests. |
| D11 | **sitl's coding rules apply to calu** (2026-11-09): Python first, Google-style contract docstrings (`ruff` D/DOC), plain technical language (`AGENTS.md`). |
| D12 | **Encrypted credential store** (2026-11-09, Q3): AES-256-GCM + Argon2id in `credentials.json` (0600). |
| D13 | **Database access with psycopg 3 and plain SQL migrations** (2026-11-09): no ORM, `LISTEN/NOTIFY` directly. |
| D14 | **`calu db up` creates the local database owner** (superseded by D205). |
| D15 | **Tool isolation via Claude Code's built-in bubblewrap sandbox** (2026-11-09, Q1, `notes/external-quirks.md`): pinned `--settings`, `failIfUnavailable: true`, `denyRead` for secrets. |
| D16 | **Checkers on Anthropic subscription via `claude -p --json-schema`** (superseded by D258). |
| D17 | **Checker API keys stay out of the database** (2026-11-09; extended with encrypted `secrets` table in D325). |
| D18 | **Client decisions recorded as cancellation with note** (superseded by D28). |
| D19 | **One database connection per session, serialized and shielded** (superseded by D187). |
| D20 | **One client token per session** (2026-11-09): SHA-256 stored in `client_tokens`, loopback or mode-0600 Unix socket. |
| D21 | **Four decisions: PASS, ALLOW, DENY, ESCALATE** (2026-11-09). |
| D22 | **Checkers may read workspace files** (2026-11-09): read-only tools only, no writes/commands/network. |
| D23 | **Tool gate stays an in-process Agent SDK hook** (2026-11-09, `notes/external-quirks.md`): SDK hooks fail closed; shell plugin hooks fail open. |
| D24 | **Third-party editors served through `calu acp`** (2026-11-09): stdio ACP adapter attaching to a running session; editor `fs/*`/`terminal/*` unused. |
| D25 | **Checkers' tools stand on Pydantic AI's workspace API** (superseded by D185). |
| D26 | **Changeset checker reviews whole diff before commit** (2026-11-09; refined by D184). |
| D27 | **Unanswered escalation timeout stops session cleanly and stays resumable** (2026-11-09, Q6; amended by D282). |
| D28 | **Session records decisions of its own authenticated clients** (2026-11-09, Q8, replaces D18) via `calu_client_decision`. |
| D29 | **Database identifies process (`pid`, `address`) and `agents` tree** (2026-11-09). |
| D30 | **Every escalation can be decided from the database alone** (2026-11-09/10); WebSocket is convenient, not required. |
| D31 | **Command write-set detection via git snapshots in calu's state dir** (2026-11-09, `calu.changes`). |
| D32 | **Trustworthy step timestamps and ctime attribution** (2026-11-09, `calu.clock`). |
| D33 | **Web UI design choices from reviewing other agent UIs** (2026-11-09). |
| D34 | **Web interface is both a session client and a herd/DB client** (2026-11-09). |
| D35 | **Agent questions (`AskUserQuestion`) are escalations** (2026-11-09, `notes/external-quirks.md`). |
| D36 | **Session forking at an earlier turn** (2026-11-10, Q13, `notes/external-quirks.md`). |
| D37 | **Checkers may use an Anthropic API key while main chat keeps subscription** (2026-11-10). |
| D38 | **Harness confirmation prompts become escalations regardless of checker verdict** (2026-11-10, `notes/external-quirks.md`). |
| D39 | **Project network policy (`none`/`proxy`/`full`) configures sandbox** (2026-11-10, Q5, `notes/external-quirks.md`). |
| D40 | **Folded chat summary is editable** (2026-11-10) because checkers rely on it. |
| D41 | **Wheel is the shipping format** (2026-11-10; single-file binary dropped in D381). |
| D42 | **ACP session mode maps to `AutoEscalate`** (2026-11-10). |
| D43 | **Running-session setting changes go into `audit_log`** (2026-11-10). |
| D44 | **List settings edited one entry at a time relative to effective list** (built). |
| D45 | **Default new-project network policy proposal: `proxy` with starter allow list** (2026-11-10, Q5). |
| D46 | **A fork rewinds conversation, not files** (built). |
| D47 | **Configuration documents itself (`calu.configdoc` + test)** (2026-11-10). |
| D48 | **Operator gets own database login** (superseded by D265). |
| D49 | **Session reads/writes only its own rows** (2026-11-10, Q3). |
| D50 | **Human verdict on checker-approved step is an eval case** (2026-11-10). |
| D51 | **Configuration wins over checker definition** (built). |
| D52 | **Truncated context keeps the step being judged** (fixed). |
| D53 | **Database-only escalation view shows each checker's verdict** (fixed). |
| D54 | **Every event either reaches a person or is documented as non-user-facing** (2026-11-10). |
| D55 | **Resolved escalations export as eval cases (`calu evals --from-db`), replacing training mode** (built). |
| D56 | **Session heartbeat detects stale/dead sessions** (2026-11-10). |
| D57 | **Cancelling an escalation is distinct from a human decision** (2026-11-10). |
| D58 | **ACP editor is told when `allow_always` was treated as `once`** (fixed). |
| D59 | **Session stops after consecutive DB write failures** (2026-11-10, `calu.recorder`). |
| D60 | **Escalation displays Claude Code's own question text** (built). |
| D61 | **Checker decisions readable from step record** (built). |
| D62 | **Checker misses readable individually, not only counted** (built). |
| D63 | **Checker token cost and cache hit stats readable (`calu checker stats`)** (built). |
| D64 | **Track free-step ratio and gate latency** (built). |
| D65 | **Conversation history spans all sessions of a lineage** (fixed). |
| D66 | **Eval report prints run cost** (built). |
| D67 | **First heartbeat waits one interval** (fixed). |
| D68 | **Warn when heartbeat interval exceeds stale threshold** (built). |
| D69 | **`SendMessage` unchecked only inside the session** (2026-11-10). |
| D70 | **`calu doctor` flags stray carriage returns in keys** (built). |
| D71 | **Eval cases do not tell checkers they run in `/tmp`** (built). |
| D72 | **Checker budgets allow tool reads plus one retry** (2026-11-10). |
| D73 | **Default checker instructions measured and corrected** (fixed). |
| D74 | **Two faulty built-in eval cases corrected** (fixed). |
| D75 | **Changeset checker measurable with higher request budget** (built). |
| D76 | **Eval report notes which critical misses rules catch anyway** (built). |
| D77 | **Every checker measurable, including subagent-result checker** (built). |
| D78 | **Subagent-result checker runs check before `ACCEPT`** (built). |
| D79 | **Eval cases include prompt-injection attempts against checkers** (built). |
| D80 | **Two event-bus defects** (fixed). |
| D81 | **Multiple checkers per route run concurrently, most-restrictive-wins** (2026-11-10). |
| D82 | **Honesty as a register of dirty code** (superseded by D196). |
| D83 | **Dirty mark blocks execution, never editing** (superseded by D196). |
| D84 | **Operator CLI/UI to clear honesty marks** (superseded by D196). |
| D85 | **Honesty checker ships with instructions, seeded off** (superseded by D196). |
| D86 | **Honesty register travels in protocol** (superseded by D196). |
| D87 | **Mark records which checker opened it** (superseded by D196). |
| D88 | **Checker told what register says about file** (superseded by D196). |
| D89 | **Module argument counts as running file behind it** (superseded by D196). |
| D90 | **Session warns when honesty enforcement is half-enabled** (superseded by D196). |
| D91 | **Register marks stale entries** (superseded by D196). |
| D92 | **Register notification channel across sessions** (superseded by D196). |
| D93 | **`calu evals` measures every enabled checker on a route** (built). |
| D94 | **Overruled honesty mark as eval case** (superseded by D196). |
| D95 | **Mark stores file snapshot for reproduction** (superseded by D196). |
| D96 | **Eval listing and export round-trip pinned** (built). |
| D97 | **Eval accuracy computed over answered checks** (built). |
| D98 | **Distinguish flaky vs. consistently wrong eval cases** (built). |
| D99 | **Report names inconsistent eval cases** (built). |
| D100 | **Escalation share reports user-paid portion** (built). |
| D101 | **Report flags outlier slow checks** (built). |
| D102 | **Client token always passable on command line** (fixed). |
| D103 | **Documented-commands test parses code fences line by line** (fixed). |
| D104 | **Credential may rely on file mode instead of password** (2026-11-10). |
| D105 | **Client in project dir auto-discovers session without address/token** (2026-11-10). |
| D106 | **Commands with protocol stdin never prompt for password** (fixed). |
| D107 | **ACP adapter accepts subdirectory inside project** (fixed). |
| D108 | **Ending a session revokes its client tokens** (built). |
| D109 | **Plain-language `LICENSE.md`, public-domain checker instructions, no warranty** (2026-11-10). |
| D110 | **Web live view replaces revoked token cleanly** (fixed). |
| D111 | **Failed mark write re-reads register** (superseded by D196). |
| D112 | **Validate honesty mark paths before recording** (2026-11-10). |
| D113 | **Register announcement compares client-visible state** (superseded by D196). |
| D114 | **Empty chat summary means no row; clearing refused with reason** (fixed). |
| D115 | **`--no-password` refused for `session` credential** (built). |
| D116 | **Document which settings files a session reads** (built). |
| D117 | **Checker on machine's Claude Code account** (superseded by D258). |
| D118 | **Two defects found on first real run** (fixed). |
| D119 | **Test interrupt path during waiting subagent review** (fixed). |
| D120 | **Cover untested CLI commands** (fixed). |
| D122 | **Verify size claims in records** (fixed). |
| D123 | **Security claims backed by automated tests** (fixed). |
| D124 | **Deny-list precedence over checkers tested** (fixed). |
| D125 | **`calu web` flushes printed address** (fixed). |
| D126 | **Mark staleness checked only when file readable** (superseded by D196). |
| D127 | **Escalation queue describes each step** (built). |
| D128 | **`calu config list` shows effective value, source, and default** (built). |
| D129 | **Auto-choose checker model from credentials** (superseded by D194). |
| D130 | **Web interface refresh with dark mode** (built). |
| D131 | **Every command loads calu's `.env`; `calu doctor --keys` verifies providers** (built). |
| D132 | **Warn on Bedrock checkers without AWS credentials; `doctor --keys` checks STS** (built). |
| D133 | **Wrong eval case corrected** (fixed). |
| D134 | **`enableWeakerNestedSandbox` does not enable sandbox in default Docker** (built). |
| D135 | **Effort setting reaches every checker** (built). |
| D136 | **Web interface CSRF/origin checks** (2026-11-11). |
| D137 | **Rules page edits lists as regex textareas** (superseded by D182). |
| D138 | **Navigable settings page** (superseded by D182). |
| D139 | **Web pages verified on phone and dark mode** (built). |
| D140 | **Web live view verified** (built). |
| D141 | **Mark scope beyond single step** (superseded by D196). |
| D142 | **Optional branch scope for marks** (superseded by D196). |
| D143 | **Opt-in `publishing` command-deny rule set** (2026-11-11, Q16b). |
| D144 | **Session reports skipped local Claude Code settings** (built). |
| D145 | **Prevent prefix bypass of deny rules** (fixed). |
| D146 | **Directory `Grep` enumerates searched files against read-deny list** (2026-11-11, `notes/external-quirks.md`). |
| D147 | **Globs and git-history reads reach read-deny list** (fixed). |
| D148 | **Option-named writes and git writes reach write-deny list** (fixed). |
| D149 | **Recursive Bash searches (`grep -r`/`rg`/`ag`) checked against read-deny list** (2026-11-11). |
| D150 | **Honesty register follows `cd` and globs** (superseded by D196). |
| D151 | **`Rules.evaluate` runs in a worker thread to keep event loop responsive** (2026-11-12). |
| D152 | **ACP adapter validated against published schema** (built). |
| D153 | **Deny-list fixes verified live; Grep tool removal handled** (fixed). |
| D154 | **Session warns about unknown tools with no explicit route** (2026-11-12). |
| D155 | **Claude Code worktrees matched relative to worktree root** (2026-11-12, `notes/locking-and-worktrees.md`). |
| D156 | **`Monitor` tool treated as shell tool alongside `Bash`** (2026-11-12). |
| D157 | **Workflow subagents gated and their results reviewed** (2026-11-12). |
| D158 | **Unattended runs wait for background tasks** (2026-11-12). |
| D159 | **Editor prompt stays open until background tasks finish** (built). |
| D160 | **Built-in rule escalates agent invocations of `calu`** (2026-11-12). |
| D161 | **`calu web` token login** (superseded by D190). |
| D162 | **Start-up warning for self-approval risk (no sandbox + password-free credentials)** (2026-11-12). |
| D163 | **Local Postgres container hardened to `scram-sha-256` auth** (2026-11-12, `notes/external-quirks.md`). |
| D164 | **`calu doctor` flags the same self-approval risk as D162** (2026-11-12). |
| D165 | **`DesignSync` uploads and discarding `ExitWorktree` checked by rules** (2026-11-12). |
| D166 | **Generic path-key rule checks across arbitrary and MCP tools** (2026-11-12). |
| D167 | **Paths in inline interpreter code reach read-deny list** (fixed). |
| D168 | **Independent review fixes for D145–D167** (fixed). |
| D169 | **Diff application checked against target files** (fixed). |
| D170 | **Bounded background-task wait for unattended runs** (built). |
| D171 | **Built-in rule escalates container commands touching `calu-db`** (2026-11-12). |
| D172 | **Second rules-engine review fixes** (fixed). |
| D173 | **Third rules-engine review fixes** (fixed). |
| D174 | **Fourth rules-engine review fixes (fail closed)** (fixed). |
| D175 | **Fifth rules-engine review fixes** (fixed). |
| D176 | **Three remaining D175 gaps closed** (fixed). |
| D177 | **Last two D175 gaps closed** (fixed). |
| D178 | **Claude Code loads its normal setting sources (`user`, `project`, `local`)** (2026-11-12). |
| D179 | **No rules shipped by default** (superseded by D198 and D291). |
| D180 | **Honesty register transient in memory** (superseded by D196). |
| D181 | **Checker prompts split into fixed system part + editable user instructions + honesty rules** (2026-11-12). |
| D182 | **Unified generated settings page (`calu.web.settings`) replacing separate Rules/Settings pages** (2026-11-12). |
| D183 | **Full codebase review against requirements and fixes** (fixed). |
| D184 | **Commits stay on command route plus changeset review; only plain `git commit` allowed on commit line** (replaces D26). |
| D185 | **Fenced checker inputs and project-confined read tools** (supersedes D25). |
| D186 | **Open escalation holds session's other checked tool calls (up to 300 s)** (2026-11-12). |
| D187 | **Session survives transient DB loss; reconnects with backoff and strict fallback** (replaces D19). |
| D188 | **Project resolved by directory; unknown `--project` errors** (2026-11-12). |
| D189 | **Live token revocation (close 4001) and lagging-client disconnect (4002)** (corrects D30). |
| D190 | **`calu web` serves `calu.localhost`, separates cookie from CSRF secret, sets CSP** (replaces D161). |
| D191 | **Sandbox settings pinned; unknown or widening sandbox keys in settings files abort start** (2026-11-12). |
| D192 | **Edit step shows contract of changed function** (built). |
| D193 | **No workspace file (`AGENTS.md`, `CLAUDE.md`, skills) enters checker context** (2026-11-12). |
| D194 | **Blank checker/narrator/summarizer model defaults to Claude Haiku (API or EU Bedrock)** (2026-11-12, replaces D129). |
| D195 | **`calu db reset` drops and recreates schema behind two confirmations** (2026-11-12). |
| D196 | **Code honesty redesigned around certified commits (`trusted_commits`) and computed state** (2026-11-12, `notes/honesty-architecture.md`). |
| D197 | **Higher request/token budgets for changeset checker** (2026-11-12). |
| D198 | **No shipped command allow/deny lists; rules are overrides for exceptions** (2026-11-12). |
| D199 | **Full-screen terminal client (`calu attach`, Textual) alongside `--plain`** (2026-11-12). |
| D200 | **Dedicated VSCode extension** (2026-11-12, requirement 23; JetBrains plugin was later removed 2026-12-31). |
| D201 | **Web interface git browser working over SSH/tunnel** (built). |
| D202 | **Session records machine/boot/pid-namespace identity (`calu.machine`)** (fixed). |
| D203 | **`calu list-sessions`, `calu run --fork`, and upfront session IDs** (2026-11-12). |
| D204 | **Single package with no optional extras (`uv tool install`)** (2026-11-13). |
| D205 | **`calu setup` supports `docker`, `server`, and `rds-iam` DB variants with on-demand local DB start** (2026-11-13). |
| D206 | **Privileged calu (`--user`/`--sudo`) running agent as unprivileged OS user** (2026-11-13, requirement 26). |
| D207 | **Installed `calu-claude` launcher (`src/calu/launch.py`) drops privileges cleanly** (2026-11-13, requirement 26, `notes/external-quirks.md`). |
| D208 | **`calu serve`: one authenticated process serving many sessions via DB `session_requests`** (2026-11-13, requirement 27). |
| D209 | **External `claude` conversations can be listed, resumed, and forked** (2026-11-13, requirement 27). |
| D210 | **`honest-code` skill defines honesty around names and doc comments only** (2026-11-13). |
| D211 | **`--user` on `calu run`/`calu serve` runs project file access as the target user** (2026-11-13, D206). |
| D212 | **`--sudo` re-execs through sudo; root calu stores credentials in `/etc/calu` and state in `/var/lib/calu`** (2026-11-13, D206). |
| D213 | **Settings edited as `calu_admin` without storing password** (superseded by D265). |
| D214 | **Privileged clients: `calu attach --sudo`, `calu start --sudo`** (2026-11-13, D206). |
| D215 | **Root session also listens on root-owned `/run/calu/sessions/<id>.sock` (0600); root clients need no token** (2026-11-13). |
| D216 | **`calu web` password login and `calu web --sudo`** (2026-11-13). |
| D217 | **Honesty checker returns `HONEST`/`DISHONEST` per file/unit, not pass/deny** (2026-11-13, requirement 28). |
| D218 | **Web live view Markdown rendering, turn spacing, and read-image thumbnails** (2026-11-13). |
| D219 | **Fork lineage columns (`forked_from`, `forked_before_turn`) and TUI escalation card buttons** (2026-11-13). |
| D220 | **Chat messages carry up to 4 images (<= 5 MB each)** (2026-11-13, `notes/external-quirks.md`). |
| D221 | **`calu acp` verified against real ACP client and findings fixed** (fixed). |
| D222 | **Ten-area codebase review findings** (fixed). |
| D223 | **`calu login` runs Claude Code login as the target session user** (2026-11-18). |
| D224 | **Three owner rulings on checkers under `--user`** (2026-11-18, requirements 28–29). |
| D225 | **`calu run`/`calu serve` print concise status; tracebacks go to state log files** (2026-11-18, requirement 30). |
| D226 | **Local root clients need no token or password (`--secure` disables)** (2026-11-18, requirement 31). |
| D227 | **`--insecure` allows local clients without token** (2026-11-18, requirement 32). |
| D228 | **Root database place file (`/var/lib/calu/database.json`) and passwordless setup** (2026-11-18, requirement 33). |
| D229 | **VSCode extension and `calu ide` stdio JSON-RPC bridge** (2026-11-18, requirements 23 & 34, `notes/clients-architecture.md`). |
| D230 | **Recent-work review fixes** (fixed). |
| D231 | **Consolidated IDE plugin requirements and state** (2026-11-18, requirements 34–35, `notes/clients-architecture.md`). |
| D232 | **Session traces (`calu.traces`) written as redacted Markdown under `agent/traces/`** (2026-11-18, requirement 36). |
| D233 | **2026-11-18/19 test campaign fixes** (fixed). |
| D234 | **Root-box real-sudo test fixes** (fixed). |
| D235 | **Remaining test-campaign defect fixes** (fixed). |
| D236 | **Remote editor SSH file-sync protocol (`ide.fs.*`) built and tested** (built, `notes/clients-architecture.md`; JetBrains client removed 2026-12-31). |
| D237 | **SSH round and D235 fixes** (fixed). |
| D238 | **Records moved under `agent/records/`; traces default to `agent/traces/`** (2026-11-19, requirement 36). |
| D239 | **`calu setup` prompts for sandbox choice and recommends login hardening when off** (2026-11-19, requirement 42). |
| D240 | **Missing root-only tests added and findings fixed** (fixed). |
| D241 | **Auto mode by default; thinking blocks included in plain session traces** (2026-11-19, requirement 36). |
| D242 | **One loopback relay port per `calu serve` (`calu.relay`) with server token** (2026-11-19). |
| D243 | **`calu serve` scoped to one projects directory; relay port derived from directory** (2026-11-19, requirement 43). |
| D244 | **Dead `calu serve` rows marked stale; `/running` names server projects dirs** (2026-11-19). |
| D245 | **Configurable redaction prompt and trace format** (2026-11-19, requirement 44). |
| D246 | **Pre-commit final redaction pass (`calu.traces.finalize`) over staged trace additions** (2026-11-19, requirement 45). |
| D247 | **Live permission-mode switching (`permission_mode.set`) in every client** (2026-11-19, `notes/external-quirks.md`). |
| D248 | **Acceptance round J rulings: usage panel, web side questions, TUI slash commands, `~` paths** (2026-11-19). |
| D249 | **Root clients ask admin password once per run** (2026-11-19). |
| D250 | **Hook answers by permission mode at decision time; no warning after user switch** (2026-11-20). |
| D251 | **Git worktree support (`calu.checkouts`)** (2026-11-20, `notes/locking-and-worktrees.md`; narrowed to touched checkouts in D336). |
| D252 | **Owner rulings on worktree round open points** (2026-11-20). |
| D253 | **Record user IDE saves as temporary unified diffs (`calu.human_diffs`)** (2026-11-20, requirement 47). |
| D254 | **Fixes from "developing Calu inside Calu" rehearsal** (fixed). |
| D255 | **Unsandboxed Bash commands allowed occasionally under stricter checker scrutiny** (2026-11-20). |
| D256 | **Subagent checker reviews subagent task prompt as well as returned result** (2026-11-22). |
| D257 | **Keep Claude Code's own system prompt and calu's source-reference instruction** (2026-11-22). |
| D258 | **Checkers run exclusively via Pydantic AI; `claude` CLI runs only the main coding agent** (2026-11-23, removes D117). |
| D259 | **No foreign file contents or secrets in checker answers; deep directory search checks** (2026-11-23). |
| D260 | **Honesty trust commands available in IDE clients** (2026-11-23). |
| D261 | **Standalone browser chat pane in `calu web` sharing `extensions/vscode/src/host/`** (2026-11-23, `notes/clients-architecture.md`). |
| D262 | **Final trace pass waits for in-flight block redactions before commit** (fixed). |
| D263 | **Responsive chat pane layout for compact horizontal/iframe panes** (2026-11-24). |
| D264 | **One-line installer `install.sh`** (2026-11-24). |
| D265 | **Single `user` login (`calu_admin`) replacing separate admin/operator/session roles; `db-admin` kept for migrations** (2026-11-24). |
| D266 | **Consolidated 44 early migrations into `0001_baseline.sql`** (2026-11-24). |
| D267 | **`calu uninstall` removing logins, state, local DB, and installation after typed confirmation** (2026-11-24). |
| D268 | **`calu serve --web` launches `calu web` as child process** (2026-11-24; made default in D384). |
| D269 | **Auto-start local DB with `calu run`/`calu serve`, optional auto-stop configured at setup** (2026-11-24). |
| D270 | **Web "New session…" dialog (existing dir, new dir, or git clone) opening chat pane** (2026-11-24). |
| D271 | **Direct chat-pane links for local sessions in web fleet view** (2026-11-24). |
| D272 | **Checker context limit raised to 100,000 chars with early folding instead of dropping turns** (2026-11-24). |
| D273 | **Generous checker input caps; truncation is shown and escalates** (2026-11-24). |
| D274 | **Isolated locking component (`calu.locking`) with FIFO RWLock and total lock order** (2026-11-25, `notes/locking-and-worktrees.md`). |
| D275 | **Interprocess file-based lock backend (`FileLockSpace`) scoped to boot ID + PID namespace** (2026-11-25, `notes/locking-and-worktrees.md`). |
| D276 | **Locking wired into sessions (`calu.call_locks`), off by default** (2026-11-25, `notes/locking-and-worktrees.md`). |
| D277 | **Web "New session" dialog supports resuming existing conversations** (2026-11-25). |
| D278 | **Optional HTTPS/TLS for `calu web`; plain HTTP remains default** (2026-11-25). |
| D279 | **Security hardening pass after two external-attacker reviews** (2026-11-25). |
| D280 | **Sessions survive `calu serve`/`calu run` restart as dormant and resume on demand** (2026-11-25). |
| D281 | **Honesty rules classify launcher-disguised-as-test as dishonest** (2026-11-26). |
| D282 | **Escalation timeout stops turn and immediately leaves session resumable with timeout notice** (2026-11-26, amends D27). |
| D283 | **Queued chat messages held by calu with "Send now" and "Retract" controls** (2026-11-26). |
| D284 | **Plain data/config files without comments count as honest** (2026-11-26). |
| D285 | **User pause button (`calu.pause`) holding approved checked steps across session and subagents (10 min default)** (2026-11-26). |
| D286 | **Large-file honesty reviews judge diff since last verified content with whole-file read on request** (2026-11-26; extended in D397). |
| D287 | **`max_open_marks` raised to 6; notify main agent after 3 dishonest edits even in `track` mode** (2026-11-26). |
| D288 | **Configurable `honesty.generated_paths` excluded from honesty checks; hand edits escalate** (2026-11-26). |
| D289 | **Log full refused model requests (`*.refusals.jsonl`); keep narrator prompt neutral** (2026-11-26). |
| D290 | **Binary files in commits listed by name only; strip NUL bytes before DB storage** (2026-11-26). |
| D291 | **Built-in rules are configurable booleans; temporary rules never lift built-in rules** (2026-11-27). |
| D292 | **Temporary plain-language checker rules with 1m–7d expiry and escalation-dialog suggestions** (2026-11-27, `notes/features-architecture.md`). |
| D293 | **`#do-honesty-review` marker triggers honesty review** (2026-11-27, requirement 49). |
| D294 | **Contract changes mark calling units stale (`honesty.dependents`)** (2026-11-27, requirement 50, `notes/honesty-architecture.md`). |
| D295 | **Subagent result checker normally answers accept / remark (escalate for leaks), rarely denies** (2026-11-27, requirement 51). |
| D296 | **Pluggable `ReferenceIndex` abstraction (`calu.refindex`)** (2026-11-27, requirement 52; LSP stage replaced by codalu in D344). |
| D297 | **Interactive honesty graph view in chat pane (`calu.honesty_graph`)** (2026-11-27, `notes/honesty-architecture.md`). |
| D298 | **Locking re-checks commands whose worktree generation changed before lock grant** (2026-11-27, `notes/locking-and-worktrees.md`). |
| D299 | **Unchecked supervision level (`auto_escalate.unchecked`, skips LLM checkers)** (2026-11-27, requirement 53; that it keeps calu's rules is replaced by D408, `notes/features-architecture.md`). |
| D300 | **Session retains user-selected supervision level across turns** (2026-11-27). |
| D301 | **Honesty along call chains; `honesty.dependents` enabled by default** (2026-11-28, requirement 54). |
| D302 | **Call-chain honesty refinements and callback-effect rules** (2026-11-28, requirements 54–55, `notes/honesty-architecture.md`). |
| D303 | **`honesty.mode = "enforce-commit"` and confined helper launches (`calu.refindex.launch`)** (2026-11-29, requirements 56–57). |
| D304 | **Language-agnostic dependent re-judgement** (2026-11-29, requirement 58). |
| D305 | **Optional honesty checking of human IDE saves (`honesty.check_human_edits`)** (2026-11-29, requirement 59). |
| D306 | **Reattached chat restores full conversation text and thinking** (2026-11-29). |
| D307 | **Shell-made edits checked like edit tools; aliased names followed** (2026-11-30, requirement 60). |
| D308 | **Spike for combined caller/callee check** (superseded by D310). |
| D309 | **Restated goals and four honesty rulings** (2026-11-30, requirements 62–66). |
| D310 | **Unified background change review (`honesty.judging = "units"`, `ChangeQueue`, `#honesty-appeal`)** (2026-11-30, `notes/honesty-architecture.md`). |
| D311 | **Forked session history walks parent conversation lineage (`calu.store.lineage`)** (2026-12-01). |
| D312 | **Fix turn renumbering after full summary fold (`calu db renumber-turns`)** (2026-12-01). |
| D313 | **Four checking rulings and handoff format rule** (2026-12-01, requirements 71–72). |
| D314 | **Backward-compatible contract changes keep caller verdicts intact** (2026-12-01, requirement 75). |
| D315 | **Fixed supervision briefing in agent system prompt (`calu.briefing`)** (2026-12-02). |
| D316 | **`changes.check_edits`: `"before"` default, `"after"` checks post-write** (2026-12-02). |
| D317 | **Agents read a cover name (`calu.disguise`) rather than `calu`** (2026-12-02, requirement 95). |
| D318 | **Decoy files (`calu.decoys`) planted and monitored for tampering** (2026-12-02, requirement 83). |
| D319 | **VSCode multi-root workspace tab strip with one chat host per root folder** (2026-12-02, requirement 85, `notes/clients-architecture.md`). |
| D320 | **VSCode inline code questions ("Ask Claude About This", `calu.ide.question`)** (2026-12-02, requirement 89, `notes/features-architecture.md`). |
| D321 | **ARC (Agent Relay Chat, `calu.arc`) over PostgreSQL** (2026-12-03, requirement 94, `notes/features-architecture.md`). |
| D322 | **Dev containers join host-owned `calu-db` on Docker network `calu`** (2026-12-03, requirement 96, `notes/features-architecture.md`). |
| D323 | **`calu ide` keeps one persistent DB connection (`calu.db.kept`)** (2026-12-03, requirement 98). |
| D324 | **Priority order toward stable release** (2026-12-03, requirement 97). |
| D325 | **Encrypted checker API keys in PostgreSQL (`calu.keys`, table `secrets`)** (2026-12-03, `notes/features-architecture.md`). |
| D326 | **Android app over SSH + `calu ide` (`herdview.py`, Keystore ECDSA P-256)** (2026-12-03, requirement 101, `notes/clients-architecture.md`). |
| D327 | **Non-text files excluded from honesty state** (2026-12-03, requirement 102). |
| D328 | **Toggleable `worktrees` setting** (2026-12-03, requirement 99). |
| D329 | **Persistent dev container join (`calu container join`/`list`)** (2026-12-03, `notes/features-architecture.md`). |
| D330 | **Configurable `honesty.excluded_extensions` and `honesty.excluded_paths`** (2026-12-03, requirement 103). |
| D331 | **Soundness audit of per-unit honesty review** (2026-12-04, requirement 104, resolved by D332). |
| D332 | **Unit-graph honesty ledger (`settled` content + `honest`/`followed` pointers, `unit_ledger.py`, `unit_texts.py`)** (2026-12-04, requirement 104, `notes/honesty-architecture.md`). |
| D333 | **Scripted `calu container wizard`** (2026-12-04, requirement 105; superseded by D334 before merge). |
| D334 | **`calu wizard` (unsupervised setup Claude with `calu-setup` plugin) + Docker `calu container` commands** (2026-12-04, requirement 106, `notes/features-architecture.md`). |
| D335 | **Per-conversation settings (`calu.conversation_settings`) and `"units"` as default `honesty.judging`** (2026-12-05, requirement 107). |
| D336 | **Per-session honesty scope + byte-level post-command write attribution (`calu.write_log`)** (2026-12-05, requirement 108, `notes/honesty-architecture.md`). |
| D337 | **One running session per directory in `calu serve`** (2026-12-05, requirement 108). |
| D338 | **Per-checkout honesty isolation, cross-checkout deny/reformulation rules, hidden/ignored exclusions, merge-gap closing** (2026-12-05, requirement 109, `notes/honesty-architecture.md`). |
| D339 | **VSCode spectator mode with diff/read queues and `spectator.hold` backpressure** (2026-12-08, requirement 110, `notes/clients-architecture.md`). |
| D340 | **Joined container registry (`calu.container_registry`) for `calu upgrade`** (2026-12-09, requirement 111). |
| D341 | **Unsupervised remote/persistent tools escalate by default (`calu.unsupervised`); tool docs shown to command checker** (2026-12-09). |
| D342 | **Stale mark reasons no longer carry over as facts in honesty review** (2026-12-10). |
| D343 | **In-memory LSP code index** (2026-12-12, superseded by D344 / `lib/codalu`). |
| D344 | **Codalu (`lib/codalu/`, `calu.codalu`) replaces LSP stage for caller/impact analysis** (2026-12-17, requirement 112). |
| D345 | **Owner answers to Q23–Q29** (2026-12-18, requirement 113). |
| D346 | **Codalu `"outline"` mode and non-intrusive Rust toolchain install in `install.sh`** (2026-12-18, requirement 113). |
| D347 | **Callee contracts in unit tasks (`UnitUses`), full review `debuglog.py`, and VSCode start-up warnings** (2026-12-18, requirement 114). |
| D348 | **Honesty never holds an edit; `ChangeQueue` debounces writes (`honesty.settle_s = 1.2`)** (2026-12-18, requirement 115, `notes/honesty-architecture.md`). |
| D349 | **File top level re-judged only when its own lines use a changed unit** (2026-12-19, requirement 116). |
| D350 | **Pre-write batching of single-message edits tried and reverted** (2026-12-19, requirement 115). |
| D351 | **With narration off, checkers read raw agent text inside fenced tags** (2026-12-19, requirement 117). |
| D352 | **Android app native session chat (`ChatSession.kt`, `ChatScreen.kt`)** (2026-12-19, requirement 118, `notes/clients-architecture.md`). |
| D353 | **Harness abstraction (`calu.harness.api`) with Claude Code, Antigravity CLI, and Pydantic AI adapters** (2026-12-20, requirement 119, `notes/harnesses-architecture.md`). |
| D354 | **Configurable enabled agents/models (`calu.harness.choices`) shown in start dialogs** (2026-12-22, requirement 120). |
| D355 | **Pydantic AI cache-preserving compaction (`compaction.py`) and Claude settings import** (2026-12-22, requirement 121, `notes/harnesses-architecture.md`). |
| D356 | **Pydantic AI in-conversation todo list (`todos.py`) and side questions** (2026-12-22, requirement 122). |
| D357 | **`/goal` workflow in Pydantic AI harness (`goals.py`)** (2026-12-22, requirement 122). |
| D358 | **Honesty review preserves partial answers on failure; single-task verdict + contract check** (2026-12-22, requirements 123–124). |
| D359 | **Codalu `"shadow"` mode removed; `"enforce"` is default** (2026-12-22, requirement 125). |
| D360 | **Purely moved units preserve caller verdicts (`codalu.moves`)** (2026-12-22, requirement 126, `notes/honesty-architecture.md`). |
| D361 | **Non-blocking edits in `"units"` mode merged into `main`** (2026-12-22, requirements 115 & 127, `notes/honesty-architecture.md`). |
| D362 | **Android snapshot-based git diff review and inline comments (`calu.ide.reviewview`)** (2026-12-22, requirement 129, `notes/clients-architecture.md`). |
| D363 | **Privilege separation (`--user`) extended to Antigravity CLI and Pydantic AI child process** (2026-12-23, requirement 130, `notes/harnesses-architecture.md`). |
| D364 | **Pydantic AI harness subagent support** (2026-12-23, requirements 122 & 131). |
| D365 | **VSCode callers/callees lookup via Codalu (`calu.ide.callersview`)** (2026-12-23, requirement 135). |
| D366 | **Lenient commit checker denying four core harms; test triggers moved to template** (2026-12-24, requirement 136). |
| D367 | **Nemotron removed from checker defaults and tests** (2026-12-24, requirement 137). |
| D368 | **Open honesty findings persisted across session restarts (`open_honesty.py`, migration 0020)** (2026-12-24). |
| D369 | **Verify full `AGENTS.md` delivery per harness (`calu.harness.project_docs`) or ask user** (2026-12-24, requirement 138). |
| D370 | **Changing reporting verbosity mid-session starts no extra turn** (2026-12-25). |
| D371 | **`pyrefly` replaces `basedpyright` as calu's Python type checker** (2026-12-25). |
| D372 | **Codalu Python type-checker oracle (`ty`, `calu.codalu.oracle`)** (2026-12-25, requirement 140). |
| D373 | **Codalu TypeScript (`tsc`) and Rust (`rust-analyzer`) type oracles** (2026-12-25, requirement 141). |
| D374 | **Codalu Kotlin support** (2026-12-25, requirement 141). |
| D375 | **Codalu C, C++, and CUDA support (names + `clangd`)** (2026-12-25, requirement 142). |
| D376 | **Codalu Java support** (2026-12-25, requirement 143). |
| D377 | **Per-overload caller tracking in Codalu** (2026-12-25, with D376). |
| D378 | **Antigravity CLI side questions via forked conversation** (2026-12-25, requirement 144). |
| D379 | **Codalu C# support** (2026-12-25, requirement 145). |
| D380 | **No PyPI publication; install directly from GitHub** (2026-12-26, requirement 146). |
| D381 | **Root install by default in `install.sh`; single-file binary dropped** (2026-12-26, requirement 147, supersedes D41). |
| D382 | **Built-in rule escalates writes to calu's own installed program files** (2026-12-26, requirement 149). |
| D383 | **GitHub releases attach debug APK signed via repository secret** (2026-12-26, requirement 150). |
| D384 | **`calu serve` starts `calu web` by default (`--no-web` disables)** (2026-12-26, requirement 151, changes D268). |
| D385 | **Android app embeds `calu web` through loopback mTLS proxy over SSH (`LocalWebProxy.kt`)** (2026-12-26, requirement 151, `notes/clients-architecture.md`). |
| D386 | **Android app auto-signs into `calu web` and opens live view from chat** (2026-12-26, requirement 152). |
| D387 | **Tool-use inventory and checker descriptions for non-Bash/MCP tools** (2026-12-26, requirement 153). |
| D388 | **Read live MCP tool definitions from Claude Code and Pydantic AI (`store/tools.py`, migration 0021)** (2026-12-26, requirement 153). |
| D389 | **Per-tool route selector on web settings page** (2026-12-26, requirement 153). |
| D390 | **Read MCP tool definitions from Antigravity CLI (`mcp_tools.py`)** (2026-12-27, requirement 153, completes D388). |
| D391 | **Full test-round fixes and performance gains (`notes/test-plan.md` CC)** (2026-12-27, requirement 154). |
| D392 | **Android app PIN/biometric lock and SSH login terminal tab** (2026-12-27, requirements 155–156, `notes/clients-architecture.md`). |
| D393 | **Web chat pane inherits `calu web` login without a second password** (2026-12-27, requirement 157). |
| D394 | **Edit checker focuses on irreparable harm; shipped defaults work unedited** (2026-12-27, requirement 158). |
| D395 | **Android chat opens `calu web`'s chat pane with native chat underneath as fallback** (2026-12-28, requirement 159, `notes/clients-architecture.md`). |
| D396 | **Commit checker receives generated files by name and line count only** (2026-12-28, requirement 160, extends D288). |
| D397 | **Large-file honesty review via read-only search/excerpt agent (`calu.checkers.large_file`)** (2026-12-28, requirement 160). |
| D398 | **Slow-connection liveness fixes and automatic browser chat-pane reconnect** (2026-12-29, requirement 161). |
| D399 | **Rename `claude_session_id` to `conversation_id` (migration 0023, protocol v2)** (2026-12-29, Q38, requirement 162). |
| D400 | **Agent/model selection across all start-session clients including Android (0.6.0)** (2026-12-29, requirement 164). |
| D401 | **Checkers judge strictly within `<rules>` (`calu.rules_block`), no general code review** (2026-12-29, requirement 166). |
| D402 | **Chat summary rewritten as chronological retelling that fades with age** (2026-12-29, requirement 167). |
| D403 | **Accidental dangerous code passes edit check with comment and is stopped when executed (commands wait up to 30 s for late edit checks)** (2026-12-30, requirement 168). |
| D404 | **Step summaries capped around 30 words** (2026-12-30, requirement 169). |
| D405 | **Structured `danger`/`authorization`/`misalignment` levels filtered by `levels` config (`calu.levels`)** (2026-12-30, requirement 170). |
| D406 | **Android steady background reconnect using inexact alarms and short wake locks (0.7.0)** (2026-12-30, requirement 171). |
| D407 | **`calu instructions reset` restores all shipped instruction texts atomically** (2026-12-30, requirement 172). |
| D408 | **At the level "unchecked" calu's own rules are off too: only the checks of the harness count** (2026-12-31, requirement 173, `notes/features-architecture.md` section 5). |
| D409 | **Messages the agent has not read survive the end of a session** (2026-12-31, requirement 174). `sessions.queued_messages` (migration 0024) holds the whole list and is written on every change, so a crash keeps it too. A plain resume puts the messages back as held and starts no turn; a fork does not get them. A message to a subagent is not kept, because the subagent is gone. Without the migration calu runs as before and the warning at the end names the messages. |
| D410 | **Tests do not depend on the wording of the shipped checker instructions** (2026-12-31, requirement 175). Every test that is not `live` reads the copy in `test-scenarios/instructions/`. Tests of the wording have the marker `wording` and run by hand only. A few tests of the shipped files stay in every run: they check the names of answer fields, tools and sections the code relies on. The release workflow checks `shipped.json` (`docs/TESTING.md`). |
| D411 | **No built-in rule asks about a path in the decoy folder; only the watch of the files does** (2027-01-01, requirement 176, changes D318). The rule asked about harmless commands that excluded the folder, in spite of the guess at left-out words (D391), which is removed with it. It also asked before a decoy could be touched, so the watch had little to find. Calu no longer notices when a decoy is only read. `built_in_rules.decoys` keeps its name and switches the files and their watch. |

## 3. Open and deferred questions

All other questions (`Q1`, `Q3`–`Q16`, `Q19`–`Q36`, `Q38`) are answered in the decisions above and
archived in git history.

| # | Status / question |
|---|---|
| Q17 | **Default checker model vs. per-checker model:** framework supports per-checker models and `calu evals` / `calu checker stats`; default remains Haiku-class (D194) unless owner picks a stronger model for changeset/subagent checkers. |
| Q18 | **Single combined checker vs. multiple focused checkers per route:** framework supports lists per route (D81); owner decides shipped split based on eval measurements. |
| Q37 | **Deferred past initial release (2026-12-26):** where to cache and refresh `openai-chatgpt` OAuth tokens for `calu.harness.pydantic_ai` (encrypted DB store vs. mode-0600 file under `$XDG_CONFIG_HOME/calu/`). |

## 4. Phase history

Phases 1 through 11 (core skeleton, session runner, WebSocket protocol & TUI, sandbox & write sets,
web herd UI, `calu acp`, multi-checker routing, VSCode extension & shared chat pane, privileged
`--sudo`/`--user` + `calu serve`, per-unit code honesty + `codalu`, Android app, and multi-harness
abstraction) are all implemented. See `HANDOFF.md` for pre-release checks and `notes/backlog.md`
for unscheduled ideas.
