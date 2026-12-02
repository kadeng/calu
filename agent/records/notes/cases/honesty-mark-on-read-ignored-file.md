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
