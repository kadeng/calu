# Checker notes about file changes: who made the change, who gets the note

2026-12-05. A diagnosis and a proposal. Nothing is built. The code was read while three other
agents edited `src/calu/session.py`, `honesty.py`, `gate.py`, `checkouts.py` and
`refindex/**`, so this note cites function names, not line numbers. It continues
`honesty-worktree-misattribution.md`, sections 7 to 9 (F8.1, "blame by bytes").

## 1. What was observed

A calu session with subagents, `changes.check_edits` "before", `honesty.judging` "units".
The main agent started several subagents. They edited files of the main checkout with Edit
and Write. Meanwhile the main agent ran read-only commands (`grep`, `git status`, `sed -n`).

- The main agent received dozens of notes of the form "[Review note from the edit checker
  about `src/calu/doctor.py`, which a shell command of yours changed. The change is written;
  the checker saw it afterwards.]". Each was about a file a subagent had just edited.
- Several notes said themselves that the command only reads.
- The same happened for an Edit of the main agent itself.
- Notes arrived about half-finished states of a file a subagent was still editing.

## 2. Answers

### 2.1 A subagent's Edit or Write: which checks run, and who gets each remark

**How a hook call names its agent.** `SdkRunner._step_from_hook` builds the `Step` of a
PreToolUse call. `Step.agent_id` (`calu.checkers.model.Step`) is `SdkRunner._agent_id(
input_data["agent_id"])`: the SDK's agent id mapped to the protocol id, which is the id of
the Agent tool call that started the subagent (`_task_to_tool_use`, filled from
`TaskStartedMessage` and `_agent_result`). It is None for the main agent. The session id of a
subagent and the parent tool use id are not read from the hook input; `parent_tool_use_id`
is used only for stream messages (`_translate`).

One inconsistency: the PostToolUse hooks `post_command` and `post_edit` build their `Step`
with the raw `input_data.get("agent_id")`, without `_agent_id`. So the same call can carry
the protocol id before it runs and the SDK's id after it. Nothing reads `agent_id` after the
call today. Any attribution has to key on `tool_use_id` and take the agent from the
PreToolUse step, or these two hooks have to map the id as well.

**Before the write (`check_edits` "before").** `Session.pre_tool_use` -> `_checked` ->
`StepGate`. The checkers of the edit route run, the honesty checker among them in both
settings of `honesty.judging` (`_build_route_checkers`). The gate treats a subagent's call
like the main agent's. The remark goes back to the caller:

| What the checker says | Where it goes | Who reads it |
|---|---|---|
| a comment on an approved edit | `GateResult.context` -> `additionalContext` of the PreToolUse answer (`CHECKER_COMMENT_TEMPLATE`) | the subagent that made the call |
| the reason of a DENY | `GateResult.reason` -> `permissionDecisionReason` | the subagent |
| an ESCALATE | `EscalationDesk`; the person's answer through `can_use_tool` | the subagent |

So the subagent does get the edit checker's remark on its own Edit, at that Edit's
PreToolUse. This path is correct.

**After the write.** `post_edit` -> `Session.tool_succeeded` -> `_apply_honesty`. It applies
the record kept at the gate (`_keep_honesty`, `PendingHonesty`): the file is verified at the
expected content if the honesty checker judged the edit and every checker approved. With
"units" it also makes a background review due (`_note_change`) unless the gate judged the edit
in full (`_judged_at_gate`). `post_edit` returns an empty hook output: no remark is attached
to the PostToolUse of an edit.

**Everything that is found later goes to the main agent.** There is one list for the whole
session, `Session._command_remarks`. It collects

- the remarks of `_remark_on_command_edit` (a file a command changed; an edit checked after
  its write with `check_edits` "after"),
- the marks the background review found (`_review_changes`, `CHANGE_REVIEW_FOUND`).

No entry records an agent. The list leaves in two ways:

1. `_checked` puts `_take_command_remarks()` into `GateResult.main_note`, at the next
   checked tool call of **any** agent, a subagent's included. `pre_tool_use` in
   `sdk_runner.py` sends `main_note` with `_send_note`, which writes a priority "next"
   message with `parent_tool_use_id` None. The main agent reads it.
2. `_tell_late` sends it as `LATE_NOTE` with `ClaudeRunner.send_note` when the session is
   idle. That starts a turn of the main agent, at most `LATE_NOTE_TURNS` (3) in a row.

So a remark that arrives after a subagent's call ended never reaches the subagent. The main
agent gets it. A subagent's next tool call can be what sends it, but the receiver is still
the main agent. `_honesty_notice`, the appeal note and the marker note travel the same way:
all are `main_note`.

With `check_edits` "after", a subagent's edit is checked by `_check_tool_edit` ->
`_check_written(..., BY_EDIT_TOOL)`. The remark says "an edit tool of yours" and goes to
the main agent, which did not make the edit.

### 2.2 Why a subagent's edit counts as the main agent's command's change

`Session._check_command_edits` docstring says it: "Another call may write a file while the
command runs. That change counts as the command's." (`_check_dirty_edits` says the same for
`honesty.mode` "off".) The mechanism:

1. When the check of a shell command begins, `_note_contents_before` hashes every file of
   the command's checkouts (`_contents_now` -> `HonestyState.contents`) and stores the result
   in `_contents_before[tool_use_id]`. The checkouts are `step_checkouts` plus those of the
   paths the parser says the command writes (`_enter_scope`). A `grep` in the project
   directory therefore covers the whole main checkout.
2. After the command, `review_write_set` spawns `_check_command_edits`. A file is "changed by
   the command" when it is unreviewed now (`_unreviewed_now`) and its bytes differ from the
   bytes of step 1.
3. Each such file goes to `_check_written(path, earlier, text, by_command(step))`. The
   checkers' note names the command (`COMMAND_EDIT_COMMAND`). The remark says "a shell
   command of yours" (`BY_COMMAND.yours`).

The window of a command is long: it opens before the command's own checker runs (a model
call, possibly an escalation, possibly a lock wait) and closes after its tool result.
Nothing in step 2 asks who wrote the bytes. Neither the command's text (the parser knows
that `grep` writes nothing) nor the edit calls that ran in the window are consulted.

A subagent's edit is blamed when its file is still unreviewed at step 2. That is the case
when

- the edit did not verify the file: `HonestyState.expect_edit` returned None because the
  bytes a partial Edit started from were not reviewed (a second edit of a file whose first
  edit is not judged yet, a file with an open mark, a file a command changed before), or a
  checker did not approve, or the edit changed a contract;
- or the command ends between the subagent's write and the subagent's PostToolUse hook, where
  the verification is applied (`_apply_honesty`);
- or `honesty.mode` is "off": then `_check_dirty_edits` compares git's status before and
  after, and every edit in the window counts.

Which of the first two applied in the observed session was not measured. The log lines
`COMMAND_EDIT_FOUND`/`COMMAND_EDIT_CHECKED` of that session name the files; the honesty
events around them would tell.

**The Edit of the main agent itself** is the same defect with the roles turned: the window
of any command covers it, a subagent's command too, or a command in the same assistant
message. The remark says "of yours" whoever ran the command, and the main agent gets it.

**Is every such edit checked twice?** Yes, by the checkers of the edit route other than the
honesty checker:

| Check | When | Checker input | Remark to |
|---|---|---|---|
| gate, edit route (edit checker and honesty checker) | before the write | the Edit's `old_string`/`new_string` | the subagent, as hook context |
| `_check_written` as a command's change (edit checker; the honesty checker only with `honesty.judging` "edits") | after a command's window that covers the write | a Write of the whole file, the diff against the last verified text, a note that names the wrong command | the main agent |

There is no ledger of contents already checked. So it can be more than twice: every command
whose window covers the write and that ends while the file is unreviewed checks the file
again (two agents' commands overlapping one edit give two more checks).

**Cost per blamed edit.** One model call per non-honesty checker of the edit route, with the
whole file as input (up to `COMMAND_EDIT_BYTES`, 200 000 bytes) and the checker's reading
tools, up to `CHECKER_DEADLINE_S`. The checks run one after the other under `_human_checks`,
so they also delay the check of a save of the user. Then the remark costs main-agent context,
and when the session is idle a whole turn of the main agent (`_tell_late`). The remark tells
the main agent to "change the file accordingly", so the main agent may edit a file a subagent
is still working on. The checker was told a false cause, so its judgement of "is this a
generator's output or a patch by hand" (`COMMAND_EDIT_COMMAND`) is made on a false premise.

**Half-finished states.** The command path has no settle time. `honesty.settle_s` applies to
the honesty queue (`ChangeQueue`) only. A file is checked at whatever content it has when
some command ends.

### 2.3 What calu knows, and what it records

| Fact | Known at | Recorded today |
|---|---|---|
| the agent of every tool call | PreToolUse (`Step.agent_id`) | `steps.agent_id` in the database (`Recorder`), `StepTime.agent_id` (the checkers' `step_times` tool), the agent's ticket order in `CallLocks` (`scheme.issue(step.agent_id or "main")`). Not at PostToolUse with the same id (see 2.1) |
| working directory and `cd` targets of a command | `step_checkouts`, `_enter_scope` | per call: `PerCall.write_scope`, the keys of `_contents_before[tool_use_id]`. Dropped at the call's end. No record per agent |
| the paths a command writes, as far as the parser sees | `_written_checkouts` (`calu.ignored_files.written_paths`) | only their checkouts, in the write scope. That a command writes nothing is not used |
| file and content of an Edit/Write call | PreToolUse: `tool_input`; `calu.honesty.expected_edit` computes the bytes after the edit; `HonestyState.expect_edit` their SHA-256 | `PendingHonesty.edit_path` and `expected_sha256`, in `PerCall.honesty`, only while honesty is on, taken and dropped by `_apply_honesty`. `_edit_before` only with `check_edits` "after". The content after the write is not kept, and not the agent |
| that an edit call was judged at the gate, by which checkers | `Decided.runs`, `Decided.judged` | `checker_runs` rows; in memory only `PendingHonesty.checked` |
| which agent runs in which worktree | the hook's `cwd` of every call; `_creating[tool_use_id]` for an Agent call that may create a worktree (the key is the subagent's protocol id) | the worktree enters the honesty scope (`_adopt_created`). No owner is kept. (`Creating` and `_adopt_created` were being edited by another agent while this was written; confirm.) |
| per file, the last agent that edited it; per subtree, the agents that ran commands there | derivable from the rows above | not recorded |
| which subagents run, and their end | `SdkRunner.agents` (`AgentInfo.status`), `subagent_stop`, `review_subagent_result` | yes |
| generation of a checkout's lock: "another call ended here since" | `CallLocks.check_begins`, `stale` | only with `locking.enabled`, off by default; it does not say which call |

Summary: every fact needed is available at the hooks. Three are thrown away at the call's
end: the content an edit call wrote, the agent of that call, and where each agent ran.

## 3. Proposed design

### 3.1 Data: a write log of the session

A new module (suggested `src/calu/write_log.py`; in memory, no model, no file access, no
import from `calu.session`), one `WriteLog` per session, bounded (the last 256 calls and
10 minutes, whichever is less).

```
EditRecord     tool_use_id, agent (protocol id or None), root (checkout), key (file),
               sha_before   bytes of the file at the gate ("" for a new file)
               sha_expected `expected_edit` of the tool input (None if not predictable)
               sha_after    bytes read at the tool result (None while the call runs)
               whole        True for a Write (the checkers saw the whole content)
               gate_checked True if the checkers of the edit route judged this call
               seq_start, seq_end   positions in the session's order of hook events
CommandRecord  tool_use_id, agent, roots (own and aimed checkouts), cwd,
               written (paths the parser names),
               reads_only (every program of the command is known to write no file; see
               open question 3: calu has no such list of commands today),
               seq_start, seq_end
Places         agent -> last seq it ran a command in or edited below each directory
               root (worktree) -> the subagent that owns it, if one does
Checked        (key, sha) of contents some check of the edit route has judged or is judging
```

Where it is updated:

- `_checked`, next to `_note_contents_before`/`_note_edit_before`: open the record. For an
  edit, `sha_before` and `sha_expected` come from one read of the file, the same read
  `HonestyState.expect_edit` makes. This runs with honesty "off" too.
- `_apply_honesty` (edits: `tool_succeeded`) and `review_write_set` (commands), keyed by
  `tool_use_id`: close the record; for an edit read the file once and store `sha_after`. A
  failed or denied call closes its record as "did not write" (`_apply_honesty(ok=False)`,
  the `ToolResult` branch of `_on_event`).
- When the gate's decision is known (`_keep_honesty` has `Decided`): `gate_checked`.
- `Places.owner`: when `_adopt_created` adopts a worktree created by an Agent call, the
  owner is that call's id. A subagent whose every call so far had its `cwd` inside one
  worktree other than the main checkout is also its owner, as long as no other agent ran
  there.

### 3.2 Attribution of a change found after a command

`_check_command_edits` and `_check_dirty_edits` find, as today, the files whose bytes differ
(`b` before, `n` now). For each file, in this order:

1. **Already checked.** `(key, n)` is in `Checked`: skip. This ends the repeated checks by
   overlapping commands.
2. **An edit call explains it.** There is a chain of closed `EditRecord`s of this file in the
   window with `first.sha_before == b`, each `sha_after` equal to the next `sha_before`, and
   `last.sha_after == n`; a record with `whole` may start the chain at any `sha_before`. Then
   the change is those calls'. It is not the command's.
   - Every record of the chain `gate_checked`: no second check and no remark. The subagent
     got the remark at its PreToolUse.
   - With `check_edits` "after": `_check_tool_edit` is that edit's check. The command path
     skips the file.
   - The honesty side is untouched: the file stays unreviewed or verified exactly as
     `_apply_honesty` and the queue decide.
3. **An edit call of this file is still open** (`sha_after` None): look again when it closes,
   not now. This removes most half-finished states.
4. **An edit explains part of it** (an edit record in the window, but the chain does not
   connect, or the tool wrote other bytes than expected): the file is checked once, with the
   diff as today. The checkers' note says that an edit tool call of agent A wrote the file
   and that something else changed it as well. Recipient by rule 5.
5. **No edit explains it.** Candidates are the commands whose window overlaps and whose
   `roots` contain the file's checkout.
   - Drop a `reads_only` candidate when another candidate exists.
   - A candidate whose `written` names the file or a directory above it wins.
   - Else, a single candidate: the change is that command's ("a shell command of yours",
     as today), unless it is `reads_only`: then the cause is unknown.
   - Else, the file's worktree has an owner among the candidates' agents: that agent.
   - Else, exactly one agent was active in the file's subtree recently: that agent.
     "Active" means it ran a command there or edited a file there. The subtree is the
     deepest directory above the file with any activity in the last 5 minutes (`Places`).
   - Else unknown.
6. **Unknown.** The file is still checked once. The checkers' note and the remark say
   "`path` changed while your command ran; the cause is not known" and name the candidates
   ("commands of the main agent and of the subagent "X" ran meanwhile"). It never says "your
   command changed". Recipient: the main agent.

Every branch that checks adds `(key, n)` to `Checked` before the model call.

`WrittenBy` gets two more instances beside `BY_COMMAND` and `BY_EDIT_TOOL`: one for
"an edit tool call and something else" (rule 4), one for "cause not known" (rule 6). The
note for the checkers changes with them, so a checker is no longer told that a `grep` wrote
the file.

### 3.3 Delivery

`_command_remarks` becomes remarks per recipient: `dict[str | None, list[str]]`, keyed by
protocol agent id, None for the main agent. `_remark_on_command_edit` gets the recipient
from the attribution.

- **Main agent:** as today (`main_note`, `_tell_late`).
- **A running subagent:** `_checked` appends its remarks to `GateResult.context` when
  `step.agent_id` is that agent. They become `additionalContext` of the subagent's next
  PreToolUse, the same channel the checker's comment uses. `_tell_late` does not start a turn
  for them.
- **A subagent that ended, or ends with remarks waiting:** when the subagent stops
  (`subagent_stop`, `_review_subagent_result`, `_handback`), its remarks move to the main
  agent's list with the subagent named: "[... about `path`, which the subagent "label"
  changed with an edit tool / a shell command. The subagent has ended.]". A remark attributed
  to an agent that is not in `runner.agents` as "running" goes to the main agent at once, in
  the same wording.
- The honesty marks of the background review (`CHANGE_REVIEW_FOUND`) stay with the main
  agent in this step. They can use the same recipient rule later (per file, the last writer
  from the write log).

### 3.4 Settle time

Cheap part, proposed: before `_check_written` for an unexplained change, wait
`honesty.settle_s` (2 s) if the write log shows an edit or a command of the attributed agent
on that file within the last `settle_s`, at most 3 times. Then read the file again. If its
bytes changed, run the attribution again for the new content (rule 1 to 6); the old content
is not checked. Rule 3 covers the edit tools without any wait.

Not proposed: a general debounce of all command changes. It would delay the remark on the
common single `sed -i`.

### 3.5 What stays as it is

- Which files count as changed (bytes differ; with honesty on also unreviewed). F8.1 stays.
- The honesty state. Attribution decides only whether the edit route's checkers run again
  and who reads the remark.
- An ESCALATE of a checker about a written change still asks a person.

## 4. Risks

- **A wrong attribution is worse than "unknown".** Rule 2 is exact (SHA-256 of the bytes).
  Rule 5 is a heuristic: its two "only agent" branches can be wrong when an agent writes
  outside its usual subtree through a script. The note's wording must separate the cases:
  "your command changed" only for a single candidate that is not read-only or that names the
  path; "probably" is not used; everything else is "cause not known".
- **Nothing may be judged less.** Rule 2 skips the second check only when every record of
  the chain was judged by the checkers at the gate. A call a rule allowed without a checker
  is skipped as well: that is the configured treatment of such an edit, and the command path
  must not undo it. An Edit judged only for its replacements does not cover bytes a command
  wrote before it: the chain condition `first.sha_before == b` catches that, and rule 4
  checks the whole diff. The honesty judgement is independent of all of this.
- **A lost record must fail towards a check.** The log is bounded. A file with no record
  falls to rule 5, so it is checked. An exception in the attribution falls to rule 6.
- **Rule 3 can wait for an edit that never ends** (a hook that is cancelled). The record is
  closed by `_apply_honesty(ok=False)` and by the bound of the log; then the file is looked
  at again.
- **`additionalContext` of a subagent's PreToolUse.** "verified: Claude reads it" was
  measured for the main agent. That a subagent reads it has to be measured (section 5,
  live). If it does not, the fallback is the main agent with the subagent named.
- **A remark waits in a subagent that makes no further tool call.** The move at the
  subagent's end covers it. The main agent then gets it later than today.
- **One file, two agents.** Both edit the same file in turn. Rule 2 still explains every
  state. A remark about a later unexplained change goes to "unknown", because two agents
  were active in the subtree. That is correct and may be frequent in such sessions.
- **`Checked` across contents.** A content that returns (edit, undo, edit again) is not
  checked again. That is intended; the gate judged each edit.

## 5. Tests

Unit tests with the fake runner (`tests/unit/helpers.py` `make_session`,
`calu.claude.fake_runner`: `{"agent": {...}}` runs a subagent's nested actions with its
protocol id as `Step.agent_id`; `{"parallel": [[...], [...]]}` runs action lists at the same
time; `"duration"` keeps a call open; `"writes"` writes files; `FakeRunner.hook_contexts`
records each call's hook context, and a `main_note` appears as a `UserInput` with
`NOT_FROM_USER`). The rule-based fake checkers of `calu.testing` count their runs.

The fake runner writes nothing for an Edit unless the action has `"writes"`. The tests give
the Edit action `"writes"` with the content `expected_edit` predicts.

1. *Subagent edit during the main agent's read-only command.* `parallel`: the main agent's
   `Bash grep` with a duration; a subagent's Write of `a.py`. Expect: the edit checker ran
   once; no `COMMAND_EDIT_REMARK`; no `main_note`; no late turn.
2. *The comment on the subagent's edit.* The fake edit checker comments. Expect the comment
   in `hook_contexts` of the subagent's call and nowhere else.
3. *Main agent's Edit during a subagent's command.* The mirror of 1.
4. *Two commands overlap one unexplained write.* Expect one check, not two (`Checked`).
5. *A command really writes* (`"writes"` on a Bash action, alone). Expect the remark as
   today, "a shell command of yours", to the main agent. Regression guard.
6. *A subagent's command writes; the main agent runs `grep` meanwhile.* Expect the remark in
   the hook context of the subagent's next tool call; not in a `main_note`.
7. *The same, and the subagent ends without another call.* Expect the remark with the main
   agent, the subagent named, "has ended".
8. *Edit and command on one file in one window* (`sed -i` then Edit, chain does not start at
   `b`). Expect one check of the whole diff (rule 4).
9. *Two agents' commands that both may write, in one directory.* Expect the "cause not
   known" wording, to the main agent, and never "of yours".
10. *Subagent in its own worktree* (as `tests/unit/test_worktrees.py` builds one): an
    unexplained change there during the main agent's command with a `cd` into it goes to the
    owner.
11. *Edit still open when the command ends* (the Edit has a duration). Expect no check until
    the edit closes, then none (rule 2).
12. *Settle:* the same agent writes the file twice within `settle_s` by commands. Expect one
    check, of the second content.
13. *`check_edits` "after":* a subagent's Edit during a command. Expect one check
    (`BY_EDIT_TOOL`), the remark to the subagent, not two.
14. *`honesty.mode` "off":* tests 1, 5 and 6 again through `_check_dirty_edits`.
15. *`WriteLog` alone:* chains, bounds, a lost record gives "no explanation". No session.
16. *`sdk_runner`:* `post_command` and `post_edit` map the agent id like `_step_from_hook`.

Live check (marker `live`, or by hand as `scripts/manual/` scripts are run): a real Claude
Code, prompt "start one subagent that writes `sub.py` with the Write tool and then appends a
line with Edit; while it works, run `git status` three times yourself". The edit checker's
instructions are replaced by "comment on every edit with the word PINEAPPLE". Pass:

- the subagent's transcript shows PINEAPPLE as hook context of its own calls (this also
  measures whether a subagent reads `additionalContext`);
- the main agent receives no review note about `sub.py`;
- `checker_runs` has one row of the edit checker per edit call;
- second run with the subagent told to change the file with `sed -i`: the note reaches the
  subagent at its next call, or the main agent with the subagent named after it ended.

## 6. Open questions for the owner

1. Unknown cause: is the main agent the right recipient, or every agent that ran a command
   in the window? (Proposed: the main agent only.)
2. "Recently" for "the only agent that ran a command in or edited the subtree": 5 minutes
   and the deepest directory with any activity are a first guess. Is a fixed number wanted,
   or a setting?
3. May a read-only command be dropped as a candidate on the parser's word? The parser can
   miss a write (`python script.py`). calu has no list of programs that write nothing: the
   shipped rule lists (`src/calu/defaults/rules/`) are about paths. Proposed: a short fixed
   list (`grep`, `rg`, `ls`, `cat`, `head`, `tail`, `wc`, `git status|log|diff|show`,
   `sed -n` without `w`), no redirection, no other program in the command. Without the
   list, `reads_only` is always False, and such a command is a candidate like any other.
4. Should the marks of the background honesty review (`CHANGE_REVIEW_FOUND`) and the honesty
   notice also go to the agent that last wrote the file? This note leaves them with the main
   agent.
5. A remark for a subagent that ended: should the main agent get it at once, or only with
   the review of the subagent's result?
6. Should the first step be built alone: rule 1, rule 2 and rule 3 (exact, no heuristic), and
   the "cause not known" wording for everything else? That already removes the observed
   notes. Rule 5's heuristics and the delivery to subagents can follow after the live
   measurement of `additionalContext` in a subagent.

## 7. The owner's decisions (2026-12-05)

The owner: "Let's fix as much as possible, but let's also remember that concurrent tool
edits are likely rare as long as we talk about concurrency *in the same worktree*. So as long
as we distinguish by worktree and send comments to the agent which last edited in a worktree,
it's going to be a good heuristic. ( Where we have better attribution, fine, but this should
resolve most concurrent cases, no?)" And on the review's marks: "Yes, where this can be
determined. Let's keep track of which agent last edited / ran a command in which worktree. If
a subagent is finished at that time, the comment goes to the main agent."

What to build, in this order of precedence for a change found after a command:

1. Content already checked: skipped (rule 1 of section 3.2).
2. Recorded edit calls explain the bytes: the change is theirs. No second check, no remark to
   another agent (rule 2).
3. An edit of the file is still open: looked at again when it closes (rule 3).
4. Otherwise the change goes to **the agent that last edited or ran a command in that
   worktree**. calu keeps this per checkout root. This replaces the longer list of
   heuristics in section 3.2: no "recently", no list of read-only programs.
5. Where that agent cannot be determined: one note to the main agent only, worded "changed
   while your command ran; the cause is not known".

Delivery: a remark for a running subagent goes with that subagent's next tool call. For a
subagent that has ended, it goes to the main agent with the subagent named. The marks of the
background honesty review go the same way, to the last agent of the marked file's worktree.

Note for the builder: in the observed session several agents worked in one worktree at
once. Rule 4 alone does not settle a change there. Rules 1 to 3 do, because they follow the
recorded edit calls. Both are needed.

A live check must show that a subagent reads the remark attached to its tool call
(`additionalContext`). Until then the delivery to subagents counts as built and not measured.

Built: 2026-12-05, section 7. The data and the decision are in `src/calu/write_log.py`
(`WriteLog` in `RunState.writes`, `attribute`), the wording in `src/calu/written_by.py`, the
wiring in `Session._check_found`, `_note_call_begins`, `_note_call_ends` and `_remarks`.
One rule was added between 3 and 4: when no command of another agent ran in the file's
checkout meanwhile, the change is the command's agent's, worded "a shell command of yours"
as before. An edit call explains a change only if the file held the predicted content when
the call ended. Not built: section 3.4 (settle time), the time bound of the log (it is
bounded by count), a list of read-only programs. With `honesty.judging` "edits" the honesty
checker still judges, as a whole, a file that edit calls explain. So the honesty state does
not depend on the attribution. Tests: `tests/unit/test_write_log.py`,
`tests/unit/test_write_attribution.py`. Not measured: whether a real Claude Code subagent
reads `additionalContext` of its PreToolUse.

Added 2026-12-06 (scenario SG5): rule 3a, between rules 3 and 4a. `Session.human_diff`
(`human_diffs.add`, sent after a save by VSCode and by the chat pane's host) enters the hash
of the saved file in the write log (`WriteLog.user_saved`) when the file holds the reported
text, whatever the settings. A change whose content equals a save reported after the
command's check began is the person's (`Cause.USER_SAVE`). Rule 3a needs the command's
record. It is checked by nobody, no agent gets a remark, and one `log` line names it. Not
covered: a save through the file sync of `calu ide` (`files.user_edit` comes before the
write), and a save reported only after the look has attributed the change: that change was
checked by the rule that decided then.

Added 2026-12-23 (scenario AT4): rule 1 also skips a change whose parts were judged. In the
live run the main agent's 30 s command ran while three subagents each edited a file and then
changed it with `sed`. Every `sed` change was checked at the subagent's command. The main
agent's command ended last and found the edit and the `sed` together as one change, which no
single record explained, so each file was checked a second time and the remark went to another
agent. The chain of rule 2 now also follows the changes that were checked after their write
(`judged_chain`). A command notes all its changes before the first of their checks starts
(`found_changes._claim`); the notes came one by one, seconds apart. Not changed: while commands
of several agents overlap, rule 4 still picks the last agent of the worktree, also where the
command line names the file.
