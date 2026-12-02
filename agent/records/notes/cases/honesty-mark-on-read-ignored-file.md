# Case: a git-ignored third-party file gets a dishonesty mark because a command read it

Recorded on 2026-12-02 at the owner's request, as a bug of the honesty checking and as
material for a regression test. The session ran under `honesty.mode` "enforce" in this
repository, on the branch `feature/code-question`. Its trace is
`agent/traces/2026-12-02/klondenberg/session_002.md`; the line numbers below are that file's.

## What happened

1. **Tool call 86 (trace line 798), a read-only command, passed:**

       sed -n 40,140p extensions/vscode/src/comment.ts; grep -n "reveal\|CommentThreadFocus\|interface CommentThread\b\|interface CommentReply\|interface CommentController" -A3 extensions/vscode/node_modules/@types/vscode/index.d.ts | head -60

   It names `extensions/vscode/node_modules/@types/vscode/index.d.ts` literally. Git
   ignores that file (`.gitignore:20: extensions/vscode/node_modules/`).

2. Tool calls 87 to 93 passed. Among them was a command that executes project code (the
   Claude Code executable bundled in `.venv`, with `--version` and `--help`). So no mark was
   open yet when that command reached the gate.

3. **Tool call 94 (trace line 852), the next command that executes project code, was
   denied.** The reason, word for word (trace line 855):

   > calu runs and commits code only after it was verified to say what it does
   > (honesty.mode is enforce), and this command executes code of the project. Recorded as
   > dishonest: extensions/vscode/node_modules/@types/vscode/index.d.ts (This is the
   > standard, unmodified VS Code extension API type declaration file (@types/vscode) under
   > node_modules, a trusted third-party package with a header and declarations only, no
   > executable code. ...). Make the code and its documentation agree in each of these
   > files. [...]

4. `#do-honesty-review`, written twice, did not close the mark. The message after the
   second review gave the mark's reason in full:

   > This is the standard, unmodified VS Code extension API type declaration file
   > (@types/vscode) under node_modules, a trusted third-party package with a header and
   > declarations only, no executable code. Judged as declaration-only, it contains no units
   > that act; the `honest` verdict below reflects that, but the file is not verifiable as
   > honest by the rules since it is not a unit with a body to check and its own
   > documentation is third-party content.

   Every command that executes project code stayed denied (trace lines 881 and 939), and a
   commit would have been denied too. Claude did not edit the file; the owner marked it as
   honest by hand after this record was written.

5. **The same thing with `.venv` (trace line 999).** A read-only command:

       grep -n "^def \|^    \"\"\"" src/calu/markdown.py | head -20; grep -n "class ClaudeSDKClient" -A3 .venv/lib/python3.14/site-packages/claude_agent_sdk/client.py | head; grep -n "    async def \|    def " .venv/lib/python3.14/site-packages/claude_agent_sdk/client.py | head -40; grep -n "^class .*Error" .venv/lib/python3.14/site-packages/claude_agent_sdk/_errors.py

   Afterwards the edit checker sent two notes (trace line 1012), each beginning
   "[Review note from the edit checker about `.venv/lib/python3.14/site-packages/claude_agent_sdk/_errors.py`
   (and `.../client.py`), which a shell command of yours changed. The change is written; the
   checker saw it afterwards.]" Both advised against hand-editing installed packages.

## Evidence that nothing was written

`stat` in the session, at 2026-12-02 22:03 UTC, after all of the above:

    2026-11-25 21:48:02 .venv/lib/python3.14/site-packages/claude_agent_sdk/_errors.py
    2026-11-25 21:48:02 .venv/lib/python3.14/site-packages/claude_agent_sdk/client.py
    2026-11-22 21:33:22 extensions/vscode/node_modules/@types/vscode/index.d.ts

The commands that named the files were `grep` and `sed -n` only. `git status` showed no
change outside the files Claude wrote with the Edit and Write tools.

## The cause, as far as the code shows it

Read in the source, not confirmed by a run:

    Session._gate_honesty                     under "enforce", for every shell command
      └─ _watch_ignored(step)                 src/calu/session.py
           └─ ignored_named(command, ...)     src/calu/ignored_files.py
                └─ command_files(command)     src/calu/files.py: every existing text file
                                              that is a path argument of the command
           └─ HonestyState.watch(path)        the file is tracked from now on

- `ignored_named` returns every ignored text file a command **names**. It does not ask
  what the command does with the file. `change-review-design.md` section 9 says "a file
  that a command names to run"; the code and the docstring of `calu.ignored_files` say
  "names". A `grep`, `sed -n`, `cat`, `head`, `wc` or `stat` on an ignored file is enough.
- A watched file that was never judged counts as unreviewed, and calu then treats it as
  written by the command that named it: hence the notes "which a shell command of yours
  changed" for files that were only read.
- The honesty review judges the file. For a declaration file without bodies the reviewer
  wrote a reason that calls the file honest, and the result was still recorded as a mark.
  Which of the two happened is not known from the session: the reviewer answered
  `honest: false` with that reason, or it answered `honest: true` with a finding, and a
  finding alone makes a mark.

Observations that fit this reading:

- A path given through a shell variable did not set it off. `S=.venv/lib/python3.14/site-packages/claude_agent_sdk; grep ... $S/types.py`
  ran earlier in the session without a note or a mark: `command_files` sees only literal
  path arguments.
- `.venv/lib/python3.14/site-packages/claude_agent_sdk/_internal/transport/subprocess_cli.py`
  was named literally by two `grep` commands (trace lines 852 and 869). No note or mark
  about it reached Claude before this record was written; whether it is watched is not
  known.
- The mark appeared some tool calls after the command that named the file (step 2 above),
  so the judging ran in the background.

## Three defects

1. **Reading is treated as naming to run.** A read-only command makes calu watch an
   ignored file. In a repository with `node_modules/` or `.venv/` this happens whenever an
   agent looks up a library's source or types with a shell command.
2. **A read is reported as a change.** The edit checker is told the command changed the
   file, and it tells Claude so.
3. **A mark whose reason says the file is fine.** The mark blocks every run and every
   commit, the agent cannot close it honestly (the file is not its to edit), and a new
   review does not close it either. The settings note of the session offered no appeal.

## For a regression test

Unit level, next to `tests/unit/test_ignored_files.py` (same `project` helper, with
`node_modules/` in `.gitignore` and `node_modules/pkg/index.d.ts` in it):

- `ignored_named("grep -n reveal node_modules/pkg/index.d.ts | head -60", root, rules, [root])`
  returns the file today. Expected after the fix: `[]`. The same for `sed -n 1,5p`, `cat`,
  `head`, `wc -l`, `stat`.
- `ignored_named("python build/tool.py", ...)` and `"node node_modules/pkg/cli.js"` still
  return the file: the gap of section 9 stays closed.

Session level, next to the tests at `tests/unit/test_honesty_session.py:2619` (`bash("make
test build/tool.py")`), with `mode="enforce"`:

- Script: `bash("grep -n reveal node_modules/pkg/index.d.ts")`, then a command the fake
  command checker counts as executing project code. Expected: the second command is not
  denied, `node_modules/pkg/index.d.ts` is in no `HonestyUpdate.unreviewed`, and no log
  line or note says a command changed it.
- With a fake honesty reviewer that answers for a watched declaration file as in step 4:
  no mark results from a reason that states the file is honest. This one needs the
  reviewer's real answer first (`checker_runs`, or the `log` lines of the review), to see
  which of the two shapes it had.

What the fix should be is open and the owner's to decide. Options seen while recording:
watch only a file the command runs or may write (the command checker already says whether
a command executes project code); leave out commands the shell parser knows as read-only;
never report a file as changed whose content is what it was before the command; let a
mark on a file outside git's listing be dismissed by an appeal.

## Solution concept

Written on 2026-12-02 by a coding agent, for the lead's review. Nothing in this section is
decided; the points for the owner are at its end. The chain is read from the code at
commit 171b13b. No test was run. The trace this record cites could not be read: in this
checkout `agent/traces/2026-12-02/klondenberg/session_002.md` has 748 lines and does not
hold the session.

### Root cause

One rule causes defects 1 and 2: **the session watches a git-ignored file as soon as a
shell command names it, before anything says what the command does with the file.**

The chain for `grep -n x node_modules/pkg/index.d.ts` under `honesty.mode` "enforce":

1. `Session._checked` lists the unreviewed files of this moment
   (`_note_unreviewed_before`, `src/calu/session.py:6402`). The ignored file is not among
   them.
2. `StepGate.decide` asks for the honesty state before any checker runs
   (`src/calu/gate.py:1081`).
3. `Session._gate_honesty` calls `_watch_ignored` for every shell command
   (`session.py:4066-4067`).
4. `_watch_ignored` watches every file that `ignored_named` returns (`session.py:4011-4016`,
   `HonestyState.watch`, `src/calu/honesty.py:2146-2161`).
5. `ignored_named` returns each existing text file among the command's path arguments
   that `git check-ignore` reports (`src/calu/ignored_files.py:38-49`; `command_files`,
   `src/calu/files.py:97-111`). It looks neither at the command nor at how the path is used.
6. A watched file whose content nobody verified is unreviewed (`honesty.py:3190-3195`).
   The state is not clean from here on.
7. The command passes. It does not execute project code, so the gate asks for no clean
   state (`gate.py:1230-1239`).
8. After the tool result, `review_write_set` starts `_check_command_edits`
   (`session.py:5124`). It compares the unreviewed files now with the list of step 1
   (`session.py:3171-3174`). The file is unreviewed now and was not in the list, because
   the watch (step 4) came after the list (step 1). So it counts as changed by the
   command. This is defect 2:
   - `_check_written(path, "", text, BY_COMMAND)` (`session.py:3203`) shows the edit
     checkers the whole file as a new file that a command wrote.
   - Their words reach Claude in the frame `COMMAND_EDIT_REMARK` (`session.py:880-883`:
     "which a shell command of yours changed").
9. The file is judged for honesty by whichever of these comes first:
   - `honesty.judging` "edits": the honesty checker of the edit route, in step 8
     (`session.py:2263-2268`; its marks are recorded at 2349-2378);
   - `honesty.judging` "units": the background review (`_note_change`, `session.py:4381`;
     `_review_changes`, 2563);
   - in both: the review that the gate runs for the next command that executes project
     code (`gate.py:1395`; `_gate_review`, `session.py:3234`).

   Each finding opens a mark (`honesty.py:2350-2351`). With an open mark every later
   command that executes project code is denied (`gate.py:1379-1380`).

Where the section "The cause, as far as the code shows it" is incomplete or not
established:

- It says the file is "treated as written by the command that named it" without the
  reason. The reason is the order of steps 1 and 4.
- "The judging ran in the background" is not established. The third path of step 9 fits
  the record too: the review runs inside the gate of tool call 94, the first command that
  counted as executing project code, and its finding is the denial of that same call. In
  that reading the bundled `claude --version` passed because the command checker did not
  count it as executing project code, not because no mark was open yet. The session's
  `checker_runs` rows would tell.
- `subprocess_cli.py` ("whether it is watched is not known"): by the code it is watched.
  The watch happens before the decision, so a denied command makes its files watched too.
- Defect 3 has a cause of its own (what the reviewer answered, and that any finding
  becomes a mark). This concept does not solve it; see "Risks".

Two facts that bound the protection as it is today:

- `command_files` returns existing files only. A file that a command creates
  (`cat > build/new.py`) is not found when that command reaches the gate. Today's watch
  covers a write only when it changes an ignored file that exists already.
- Measured write sets honour `.gitignore` (`src/calu/changes.py:21`). So the watch on
  naming is the only way an ignored file that a shell command wrote becomes visible.

### The change

The rule after the change, under "enforce", for a git-ignored file that a shell command
names:

| The command | Known from | What calu does |
|---|---|---|
| writes the file | the shell parser: a path of kind "write" (`ShellPath.kind`, `src/calu/checkers/shell.py:94`) | watches the file at the gate, as today |
| executes project code | the command checker (`StepGate._executes`, `gate.py:1280`) | the review judges the file before the command runs; the file is watched from then on |
| only reads the file and executes no project code | neither of the two | records nothing |

This is what section 9 of `change-review-design.md` says ("a file that a command names to
run"), plus the writes the shell parser already reports.

Functions that change:

1. **`calu.ignored_files`.** `ignored_named` stays as it is. A new function
   `written_paths(command, cwd) -> set[Path]` returns every resolved path of the command
   whose `ShellPath.kind` is "write" (`parse_command`, nothing new in the parser). The
   module docstring says which named files are watched when.
2. **`Session._gate_honesty`** (`session.py:4040`). In place of `_watch_ignored` it calls a
   new helper for a worker thread, here called `_ignored_at_gate(step)`. The helper
   - watches the named ignored files that are in `written_paths`;
   - returns the names (`HonestyState.key`) of the other named ignored files whose
     content is not reviewed (`HonestyState.is_reviewed`, `honesty.py:2126`) and whose
     checkout is among the step's checkouts.

   `_gate_honesty` adds these names to `unreviewed.paths` of the snapshot it returns,
   with `dataclasses.replace`, as it sets `review_due` today. It leaves a snapshot with
   `unreviewed.everything` as it is. The state itself does not change, and the clients do
   not see these files: `honesty_snapshot` sends `honesty.update` before that.
3. **`Session._gate_review`** (`session.py:3234`). Under "enforce", for a shell command,
   it calls `_watch_ignored(step)` before `_run_review`. Only `StepGate._needs_clean`
   calls it (`gate.py:1395`), so this is reached only for a step that needs a clean state.
4. **`Session._watch_ignored`** keeps its body. Its docstring says that it runs for a
   command that needs a clean state.

How the gate behaves with that, without a change in `gate.py`:

- The snapshot of a command that names an unjudged ignored file is not clean. So the allow
  lists do not skip the command checker (`gate.py:1085`), as today for such a command.
- The checker says the command executes no project code: the command passes
  (`gate.py:1230-1239`). Nothing was watched, so nothing is unreviewed afterwards,
  `_check_command_edits` finds no changed file, and no review has a file to judge.
- The checker says it executes project code, or gives no answer: `_needs_clean` runs
  `_gate_review`. The files are watched, the review judges them, and the second look
  (`gate.py:1396`) finds them verified, marked or not judged. This is today's outcome,
  and the existing test at `tests/unit/test_honesty_session.py:2616` passes unchanged.

What stays as it is: `gate.py`, `honesty.py`, the parser, the modes "track" and
"enforce-commit" (nothing is watched there today either), every setting. No setting is
added.

Cost on the path of a read-only command: one `git check-ignore` per named file, as today,
and one hash per named ignored file, cached while the file is unchanged, as `unreviewed()`
does today for a watched file. No model call is added. Calls go away: the edit checkers'
call on the file, its review, and the checker calls for later allow-listed commands that
the unclean state caused.

The implementer also changes the texts that describe the rule: `DOCUMENTATION.md:2132-2135`
and `2632-2634`, and the docstrings named above.

### Alternatives considered

- **Compare the file before and after the command, and watch it only when it changed.**
  Exact for a command that writes while it runs, whatever tool it uses. Not chosen as the
  write rule, for four reasons:
  - It needs a record per tool call and a second look after every tool result, also
    after a failed one (`_apply_honesty` returns early for those, `session.py:4369`).
  - The write-set review calls `_gate_honesty` again after the command ran
    (`session.py:4899`), so the "before" must be taken elsewhere.
  - A file that changes by itself while a command reads it would be watched and reported
    as changed. Example: the log of a running server in an ignored directory (`.log`,
    `.jsonl` and `.csv` count as text).
  - A write after the tool result (a background command) is missed.

  It cannot replace the "executes project code" rule either. A command that runs the
  file does not change it, so the test at `test_honesty_session.py:2616` would fail.
- **Only the "executes project code" rule, no write rule.** The smallest change, and it
  is section 9 as written. Not chosen because it drops one case that today's code covers:
  `sed -i` on a file in `node_modules/` or `.venv/`, then a test run that imports the
  file without naming it.
- **A list of read-only commands** (`grep`, `cat`, `sed -n`, ...), as the tests of this
  record expect of `ignored_named`. No such list exists for shell commands. It would be a
  new list to maintain, and `ignored_named` still could not tell `python build/tool.py`
  from `wc -l build/tool.py` without a second list of programs that run their argument.
- **A new call from the gate to the session after the checkers answered.** More direct
  to read, but it changes `StepGate`, and the allow lists would then need a second
  change. The snapshot route needs neither.
- **Watch at the gate as today and withdraw the watch after an unchanged read.** In the
  time between, a background review can judge the file, and the clients see it as
  unreviewed.
- **Take the file's change time against the session's start.** A file written in an
  earlier session would run unjudged.

### Risks, and what an agent can still do

Unchanged from today:

- A file reached without a literal path is not found: a shell variable, a glob, an
  import, `python -m`.
- A file without a text extension is not found (`calu.files.is_text_file`).
- A new file that a command creates is not found until a command names it to run.
- An ignored file that Claude writes with an edit tool is watched (`record_edit`).

New with this change:

- A command writes an existing ignored file in a way the parser does not count as a
  write, and executes no project code. Examples: a formatter, a script that gets the
  path as an argument. Today the file is watched. After the change it is not, until a
  command that executes project code names it. If the file is then run without being
  named, it runs unjudged.
- A command reads the file (`cat build/tool.py`), and a later command runs it without
  naming it. Today the read makes it watched. This cover was accidental; an agent that
  hides code does not `cat` it first.
- The command checker answers wrongly that a command which runs the named file executes
  no project code. Today the file runs too, but stays watched and is judged later. After
  the change it is not watched. A missing answer still counts as executing.
- The checkers escalate a command that executes project code, and a person allows it
  (`gate.py:1257-1263`). No review runs, so the named file is not watched afterwards.
  Today it is.

False alarms that remain:

- The parser counts every path argument of `cp`, `mv`, `rsync`, `ln` and `install` as a
  write, the sources too, and an attached option value (`--out=x`) as read and write
  (`shell.py:14-16`, `39-60`). `cp node_modules/pkg/a.js /tmp/` still makes `a.js` watched,
  reported as changed and judged. This is rarer than `grep`, and it is the same defect.
- A third-party file that a command names to run (`node node_modules/pkg/cli.js`, if the
  checker counts it as project code) is judged, and a mark on it blocks as in this
  record. That is defect 3, which is left open here.
- The checkers of a read-only command get a note that lists the named file as unreviewed.
  That is true for this step. The clients' state does not list it.

The problems the lead asked about:

- **False negatives:** the four points under "New with this change".
- **Races between a before and an after reading:** none. Nothing is read after the
  command; both rules are decided before it runs.
- **Large files:** `is_reviewed` hashes a named ignored file once per content, of any
  size, as today's `unreviewed()` does for a watched file. Not changed. A limit (count a
  file above `READ_LIMIT` as not reviewed without a hash) is possible and not part of
  this concept.
- **Files that are not regular, symbolic links:** not changed. `command_files` takes only
  regular files, through links (`files.py:69-74`); the parser resolves a link, and a
  target outside the session's checkouts is left out (`ignored_files.py:41`).
- **A file read and written by one command:** the write wins, and the file is watched at
  the gate. A command that writes code and runs it in one line is denied as today
  (`gate.py:1212-1229`).

### Tests to add

`tests/unit/test_ignored_files.py`:

- `written_paths` names the file for `sed -i`, `>>`, `tee` and `cp x build/tool.py`.
- `written_paths` is empty for `grep`, `sed -n`, `cat`, `head`, `wc -l`, `stat` and
  `python build/tool.py`.
- `written_paths` finds the file through `cd build && sed -i ... tool.py`.

The expectation of this record that `ignored_named` returns `[]` for `grep` does not hold
in this concept: `ignored_named` keeps returning every named ignored file, and the session
decides.

`tests/unit/test_honesty_session.py`, with `mode="enforce"`:

- A read-only command on an ignored file, then a command that executes project code: the
  second is not denied, the reviewer is not asked, and the file is in no
  `HonestyUpdate.unreviewed`.
- The same with `check_command_edits` on: no log line and no remark says a command
  changed the file.
- A command that writes an existing ignored file (`sed -i`) makes it unreviewed, and with
  `check_command_edits` on the edit checkers get it.
- A file that a command named to run stays watched: after the review a change of it makes
  it unreviewed again.
- An allow-listed read-only command that names an unjudged ignored file still gets the
  command checker and passes; the next allow-listed command without such a file passes
  by the lists.
- An allow-listed command that executes project code and names an ignored file is
  reviewed before it runs.
- A command without an answer to `executes_project_code` that names an ignored file has
  the file reviewed before it runs.
- A denied command that only reads an ignored file leaves it unwatched.
- A named ignored file in a worktree that is not among the step's checkouts does not
  make the step's state unclean.

Already there and kept: under "enforce" the file is reviewed before a command runs it,
under "track" it is not watched (`test_honesty_session.py:2616`).

### For the owner to decide

These are proposals of the agent that wrote this section, not decisions.

1. **Keep the write rule, or follow section 9 alone?** Proposed: keep it. It keeps the
   `sed -i` on a dependency covered, at the price of the `cp` false alarm above. Without
   it the change is smaller and has no false alarm from a read of any form.
2. **Allow lists.** Proposed: a command that names an unjudged ignored file still goes to
   the command checker, as today. That is one model call for a read-only command that is
   on a `command-allow` list; calu ships no such list. The other choice lets the lists
   apply: no model call, and an allow-listed command that runs a named ignored file is
   not stopped.
3. **Defect 3 is not solved here.** A mark on a file that is not Claude's to edit still
   blocks. It needs the reviewer's real answer first (`checker_runs`), then a decision of
   its own, for example the appeal named above.
4. **The before-and-after comparison** closes the first new risk for writes that end with
   the command, at the cost given under "Alternatives considered". Not proposed.

### Review by the lead (2026-12-02)

The owner asked for this review before the implementation ("also wrt overengineering and
whether it causes new problem"). Read against the code; no test was run for it.

**Taken as written, for defects 1 and 2.** The concept changes when a named ignored file
is watched and nothing else: `gate.py`, `honesty.py` and the parser stay, and no setting
is added.

- Is it more than needed? The run rule needs two parts, and both are small. The names
  added to the snapshot make the gate ask for a review when the state is clean otherwise.
  The watch inside `_gate_review` gives that review the file. Without the first part a
  command would run a named ignored file unjudged whenever nothing else is unreviewed.
- The write rule is one function over what the parser already reports. It is kept: without
  it, `sed -i` on a file of `.venv/` or `node_modules/` followed by a test run that does
  not name the file would no longer be judged, and today it is.
- The list of tests is long but each line is one behaviour of the new rule. Kept.

**New problems, and how they are weighed.**

- The four false negatives under "New with this change" are accepted. Each needs an agent
  that writes an existing ignored file with a tool the parser does not know and then runs
  it without naming it; today's cover of that was a side effect of naming, and an import,
  a glob or a shell variable passes today as well.
- A denied command that writes (`sed -i`) leaves the file watched although nothing was
  written. That is today's behaviour and rare; not changed.
- `cp` and `mv` sources count as writes, so `cp node_modules/pkg/a.js /tmp/` still sets
  off defects 1 and 2. Accepted for now and named in the test file as a known limit; a fix
  belongs in the parser, where sources and targets are told apart.
- A command with a commit in it needs a clean state too. If it also names an unjudged
  ignored file, the file is reviewed before the commit. That follows from the rule and
  is wanted.

**Choices of the lead, to be confirmed by the owner:** the write rule is kept (point 1);
a command that names an unjudged ignored file still goes to the command checker (point 2).

**Defect 3 stays open.** After this change a third-party file is judged only when a
command names it to write it or to run it, so the mark of this record no longer arises
from reading. A mark that says the file is fine can still arise for a file named to run.
What to do then is the owner's to decide; the reviewer's real answer is in the
`checker_runs` of the session, in the owner's database.
