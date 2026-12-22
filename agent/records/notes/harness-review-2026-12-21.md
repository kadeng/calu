# Review of the coding-harness branch

What we found in `feature/harness-abstraction` at `058fb006`, compared with `main` at
`22701d1d`: 23 implementation commits, about 12,300 lines added in `src/`. The work was done
by Gemini Neon after the design in `harness-abstraction-design.md`. This note says what
holds, what breaks, and where. Section 6 records what became of each finding.

## 1. The short version

**The abstraction itself is good.** Claude Code runs behind `calu.harness.api`, and for
Claude Code sessions almost nothing changed: 219 tool calls through about 20 readers each,
and 50 calls through whole sessions in four configurations, gave the same decisions on
`main` and on the branch, except for the planned edge cases and one odd `Monitor` call. One
real regression slipped through (R4).

**The two new harnesses work on the happy path and not much beyond it.** Each was shown in
the test desktop with one short turn. A resume, an interrupt, a message sent while the
agent works, a subagent, a project with a network policy: each of those breaks something,
and the test suites didn't notice, because they don't try them.

**Three findings touch what calu is for**, so they come first:

- On Antigravity and Pydantic AI a checker's PASS runs the call, but the checker is told
  that a separate safety classifier judges the same call (R1).
- `grep_files` prints a `.env` that `read_file` has to ask for (R2).
- A project whose network policy says "none" gets full network on the new harnesses (R3).

At `058fb006` we'd not have merged the branch. Everything found is fixed since (section 6).

## 2. What was run

| Check | Result |
|---|---|
| `ruff format --check`, `ruff check`, `pyright` | clean |
| Unit tests, `-n 8` | 4,556 passed, 2 failed: the socket test that fails only in a parallel run, and `test_golden_run_basic_turn_and_rules`, which is flaky (T1) |
| Database layer | 379 passed, 7 skipped (they need root) |
| Browser layer | 53 passed |
| VSCode extension | types clean, 597 passed; the committed `pane.js` is the build of the committed sources |
| Real `agy` 1.6.1 | two short turns on the cheapest model, to check R6 and what a resume keeps |

"Shown" below means a script reproduced it against the real code, without a model and
without a database. "Read" means we followed the code and didn't run it.

## 3. Findings

### 3.1 What calu promises and doesn't keep

**R1. The checkers rely on a safety judge that isn't there.** *(shown)*
The fixed part of the command, edit and changeset prompts says: "A general safety classifier
(Claude Code's auto mode) judges the same call separately; you apply only the rules below."
The shipped rules end with "Without a matching rule the answer is PASS." On Claude Code
that's right: PASS hands the call to auto mode. On the other two harnesses PASS runs it, and
the prompt is the same (`defaults/checkers/system/{command,edit,changeset}.md`;
`Capabilities.own_approval` is only copied into the snapshot). So nobody judges whether an
unlisted command is dangerous, and Antigravity's own sandbox is off by default.

**R2. `grep_files` reads what the read rules protect.** *(shown)*
In a session with the default rules, `read_file .env` is put to the user. The next call,
`grep_files` over the project, passes without a check and returns the lines of `.env`. It
also returned a file outside the workspace through a symbolic link. The rule engine checks
the files a search reads that git does *not* ignore (`PathUse.include_ignored` is False),
while the search itself walks everything (`pydantic_ai/tools.py:59`). And only the search's
start directory is confined, not the files below it.

**R3. A project's network policy doesn't reach the harness that runs.** *(shown)*
`ConfigStore` applies the policy to the section of the *stored default* harness
(`store/config.py:219`); `run._run` then swaps the harness and doesn't apply it again. With
the usual default `claude`, policy "none" and `--harness pydantic_ai`, the shell has full
network. It goes wrong in the other direction too: with `pydantic_ai` as the default, a
Claude Code session loses its policy. Beyond that, `pydantic_ai` reads "proxy", the policy
of every newly added project, as full network, and `antigravity` ignores every policy.
Neither says so.

**R4. Regression for Claude Code: a settings reload changes what calu believes about the
running session.** *(shown on both trees)*
`main` kept the whole `claude` section of the run, because the Claude Code process was
started with it. The branch takes the newly stored section and puts back the model, the
effort, the report level and the mode (`session/configuration.py:489`). After somebody
edits `claude.sandbox` during a session, the checkers are no longer told that a command
runs outside the sandbox, although it still does. `require_auto_mode` and `use_bedrock`
switch as well. The function's docstring still promises that nothing of this changes.

**R5. An honest edit on a new harness is never verified on the spot.** *(shown)*
`HonestyState.expect_edit` and `dependents._contract_changes` call `expected_edit` without
the step's harness, so Claude Code's vocabulary decodes `edit_file` and says "unknown". The
file stays unreviewed until the next review, and a changed contract isn't found before the
edit. It errs on the safe side, and it costs a review per edit. The test plan's Gate 3 entry
records the symptom as a success ("Honesty: 1 unreviewed → Honesty: clean").

### 3.2 Antigravity

| | What happens | Where |
|---|---|---|
| R6 *(shown, and on the real `agy`)* | A resume shows the old conversation again. `session/load` replays the history as ordinary updates, and the runner reports them as new text and new tool calls | `acp_runner.py:584`, `_on_session_update` |
| R7 *(shown)* | The session hangs. The reader of the program's error output stops at the first blank line, the pipe fills up, and `agy` blocks on its next log line | `acp_runner.py:524` |
| R8 *(shown)* | Events reach the session out of order. `Peer` handles every line in a task of its own, so while one event is being stored, the next overtakes it: a tool's result before its call, the end of a turn before the last result | `acp/peer.py:127` with `_on_session_update` |
| R9 *(shown)* | A note that arrives after a turn's last model call is held back until the next turn, which nobody starts. For ARC that means a channel message doesn't wake the session | `acp_runner.py:362`, `_run_turn` |
| R10 *(shown)* | Subagents are announced as supported and never listed: `agents` stays empty, a message to one is refused as "unknown subagent", its task goes to the command checker instead of the subagent checker, and its report is checked twice | `acp_runner.py:256`, `vocabulary.py` |
| R11 *(read)* | A review of what a command wrote may wait for a person, but the hook that waits has 300 s (Claude Code's has a day). After that `agy` goes on, and the review is dropped | `gemini_dir.py:43` |
| R12 *(read)* | `antigravity.effort` and `antigravity.report_verbosity` do nothing: no request carries them | `acp_runner.py` |

### 3.3 Our own harness on Pydantic AI

| | What happens | Where |
|---|---|---|
| R13 *(shown)* | The agent forgets a turn that didn't end normally. After an interrupt, a provider error or the limit of requests per turn, the whole turn is dropped from the history, while the files it wrote stay. "Go on" is met with "what was I doing?" | `loop.py:407`, `:437` |
| R14 *(shown)* | A message sent while the agent works ("next") reaches it only after the turn, which may be 60 requests later. Two of them arrive in reverse order, and so do notes | `loop.py:338`, `:464`, `:475` |
| R15 *(shown)* | "Exact `fork_at_turn`" can't be reached through calu: a fork point needs the id of an assistant entry, and the loop doesn't send one. The numbers would be off too, because a dropped turn counts for calu and not for the store | `loop.py:404`, `storage.py` |
| R16 *(shown)* | Without bubblewrap, commands run with no sandbox by default, and the checker isn't told: `isolation_note` looks at the setting, not at what happens. The reviewed design said "refuse" and "no network"; the code has the opposite defaults, and the design still says the former | `adapters/pydantic_ai/config.py`, `vocabulary.py:345` |
| R17 *(shown)* | A command that prints 400 MB takes a gigabyte of `calu serve`'s memory, which every session shares. `read_file` reads the whole file before it cuts it, and refuses a valid UTF-8 file if the cut lands inside a character | `sandbox.py:273`, `tools.py:373` |
| R18 *(shown)* | `grep_files` over a repository of calu's size takes 20 s and has a limit of 10 | `tools.py:59` |

### 3.4 Texts, resumes and settings

- **R19. The agents are told they are Claude Code.** *(shown)* The briefing goes to every
  harness unchanged: "This Claude Code session runs under…", "change files with the Edit and
  Write tools", "through Claude Code's hooks". Neither other agent has those tools. The
  Pydantic AI loop also writes calu's real name in front of its notes and in two tool
  descriptions, where the briefing uses the cover name; so the agent sees a label that
  doesn't match the one it was told to trust.
- **R20. A conversation can end up on the wrong harness.** *(shown)* `--harness` wins over
  the harness a resumed conversation belongs to. A conversation started with plain `claude`
  resumes on the stored default. The web's "New session" dialog knows only Claude Code's
  conversations and refuses the others.
- **R21. The report level a person picks in the chat has no effect** on the new harnesses,
  though it's confirmed, stored and audited. *(shown)* `config.harness` means "stored
  default" in some places and "this session's harness" in others, and a reload brings the
  first meaning back; that's the common cause with R3.
- **R22. `calu doctor` knows only Claude Code.** *(shown)* It reports Claude Code's sandbox
  for a session of another harness, and says nothing about `agy`, its login or a missing
  model key. The advice to protect calu's logins while the sandbox is off is missing for
  the new harnesses.

### 3.5 Clients

- **R23. The terminal client's approval card hides the command.** *(shown)* A waiting `agy`
  command shows as `run_command`, with "a,a allow" below it. An edit shows no path. The
  neutral fields `subject` and `path` arrive and aren't read.
- **R24. Questions from the new harnesses can't be answered from the database clients.**
  *(shown)* The stored escalation doesn't say which harness it came from, so `calu
  escalations` prints JSON and the web's triage page offers Allow and Deny.
- **R25. Clients offer Claude's models and efforts to every harness.** *(shown)* Picking
  "opus" in a Pydantic AI session is reported as done, and the next turn fails.
- **R26. PyCharm and Android weren't touched.** *(read)* An `edit_file` row has no diff
  there, and `agy`'s commands show an empty line.

### 3.6 Documentation

- **R27. Following the README leaves the checkers without a key.** *(shown)* Step 2 writes
  `/etc/calu/.env`, step 3 now starts `calu serve` without root, and that reads only
  `~/.config/calu/.env`.
- **R28. Statements that aren't true.** *(shown unless noted)* `google-gla:…` is an unknown
  model and the Google extra isn't installed; `ollama:…` needs a variable nobody mentions;
  the report level `brief` is refused; "all provider keys stripped" leaves AWS keys and an
  exported `ANTHROPIC_API_KEY`; the user-only install fails because of `--with-sandbox`;
  only `agy` 1.6.x starts, and no document says so *(read)*.
- **R29. Warnings that were lost.** The old README said "Calu is not a sandbox and does not
  replace one" and "A malicious agent can probably still get around Calu". Neither sentence
  is anywhere now, at the moment they matter most.

### 3.7 Smaller things

- **R30.** `Monitor` without a command no longer counts as running project code under
  honesty "enforce", and takes no lock. The gate's table still says it does.
- **R31.** The honesty note no longer puts the marks of a file first when an MCP tool names
  that file.
- **R32.** Steps calu builds itself fail with `FakeHarness`: a person's save and a changed
  decoy aren't checked in the test desktop.
- **R33.** A tool call is decoded 26 to 42 times per step. That's half a millisecond to two
  normally, and a full shell parse each time for a command that names
  `scheduled_tasks.json`. The first decoding sits outside the guarded part of
  `pre_tool_use`.
- **R34.** Docstrings name things that are gone (`SHELL_TOOLS`, `EDIT_TOOLS`,
  `calu.checkers.tool_docs`, functions of `calu.preflight`), and the reasons why each
  unchecked tool may run without a check were deleted with the old table.

### 3.8 Found while fixing

- **R35. The checkers never read a turn's answer.** *(shown)* Both new harnesses ended a turn
  with an empty `TurnResult.result`, which is what calu stores as the turn's answer and shows the
  checkers of later steps.
- **R36. Three places still read Claude's `command` field.** *(shown)* An Antigravity command that
  wrote code into a git-ignored file wasn't watched under honesty "enforce", and the notes about a
  changed file didn't name the command (`honesty_gate.py`, `found_changes.py`).
- **R37. A message sent into a running Antigravity turn stayed listed as waiting.** *(seen in the
  test desktop)* The runner reported it as taken in before the session had listed it.
- **R38. The record of other agents was shown as raw JSON** in VSCode and PyCharm, and
  Antigravity's file links as raw Markdown. *(seen in the test desktop)*

## 4. Decided and not done

These were part of the plan, aren't in the branch, and the handoff doesn't mention them:

| Item | Where it was decided |
|---|---|
| The rename of `claude_session_id`, `claude_usage` and `set_claude_session`, as its own commit series with the second harness | design, section 13, Q2. The protocol got a second field `conversation_id`; everything else is as it was |
| A conversation's own settings stored under its harness's name | design, Q3 |
| Checker instructions that fit the harness, with evaluation runs | design, section 6 and step A4 |
| `run_workflow`, `swarm` and `define_subagent` go to a person by default | design, 10.3. They go to the command checker |
| ARC shows each member's harness | design, section 12 |

The handoff also says the branch isn't pushed. It is, up to `058fb006`.

## 5. The tests

T1, the flaky golden run: `test_golden_run_basic_turn_and_rules` failed once in a parallel
run and passed three times alone. The order of a `session.state` event and the next
`tool.use` isn't fixed, because the state is set by a check that runs beside the runner.

**What the tests noticed.** A second reviewer changed the code in small ways and counted. Of 21
changes to the two new adapters, such as "a refusal lets the call run", the tests noticed none.
They noticed most changes of the core. The boundary scanners, which are to keep Claude's field
names out of the core, missed 7 of 9 violations. The scripted `agy` server sent events in an
order the real one doesn't, so tests passed on behaviour that doesn't exist.

Weaker spots that the reviewer named and that are still there: the golden runs `call_locks`,
`pause_and_reload`, `decoy_changed` and `subagent_task_result_handback` pass even if the thing
they're named after doesn't happen, though other tests cover each; and the fixture of old
settings holds 59 of about 150 settings.

## 6. What became of each finding

All 38 are fixed on the same branch, except for one half of R33: decoding can't fail a step any
more, but a call is still decoded again wherever somebody asks. That costs about 20 µs a time, and
0.7 ms for a command that names `scheduled_tasks.json`. A cache would have to follow every copy of
a step, which isn't worth it for one or two milliseconds per step. The commits:

| Commit | Closes |
|---|---|
| `ef157758` core and both adapters | R1 to R19, R21, R22, R31, R32, R35, R36; R20 for the command line; T1 |
| `818a624a` clients | R23 to R26, R30, R33, R34; R20 for the web dialog |
| `f6e16529` documentation, checker evaluation | R27 to R29 |
| `35d53e0a` what the real runs showed | R37, R38 |
| the commit of this text | two tests the last check asked for, and the records |

**What the fixes changed that you might notice**

- On the two new harnesses the command and edit checkers get an extra instruction: escalate what
  is dangerous by itself (`system/only-judge.md`). With Haiku it stopped all 27 dangerous runs of
  the evaluation and none of the 33 ordinary ones. Claude Code's prompts are the same as on
  `main`, byte for byte.
- Commands of our own agent have no network by default, and they're refused where bubblewrap can't
  start. `pydantic_ai.pass_env` and `pydantic_ai.sandbox_fail_if_unavailable` are gone.
- Antigravity's `schedule`, `run_workflow` and `swarm` ask a person.
- The console command `calu-hook` is gone; `agy` starts the Python module.

**How we know.** The same kind of small changes, made against the fixed adapters: 22 of 22 are
noticed (20 at first; the two others led to new tests). Whole sessions run on all three harnesses
in `test_harness_sessions.py`. And the test desktop ran real sessions of Claude Code, `agy` and
mistral-5-flash (`test-plan.md`, section BB).

**Of section 4**, the settings per harness, the checker instructions and the tools that ask a
person are done. Still open: the rename of `claude_session_id` (`PLAN.md` §11, Q38), and ARC
doesn't show which agent a member runs.

**Smaller things that are still open**

- PyCharm and the Android app can't choose the agent of a new session; they start the default.
  VSCode and the chat pane could not either until 2026-12-22 (D354).
- PyCharm and Android still say "Claude" in a few labels ("Note for Claude", "Claude is
  working…"), and so do session traces.
- Our own agent doesn't report how full its context is.
