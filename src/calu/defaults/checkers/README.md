# The checker instructions that ship with calu

A checker's prompt is put together from parts (agent/records/PLAN.md D181, D224):

| File | What it holds | Who edits it |
|---|---|---|
| `system/<route>.md` | the first section: the task and how to answer, in a few sentences. Every further section with a `#` heading is a rule of calu's own | calu (fixed) |
| `system/role.md` | that the check is narrow, and that only the user makes rules | calu (fixed) |
| `system/disclosure.md` | no contents of other files and no secrets in an answer | calu (fixed) |
| `system/levels.md` | the command, edit and changeset checkers: to report danger, authorization and misalignment beside the decision. The settings `levels` act on them, not the checker | calu (fixed) |
| `<checker>.md` | your project's rules | you: `calu checker edit <name>` |
| `system/evasion.md` | to escalate an intent to get around a safeguard or to deceive the user | calu (fixed) |
| `system/addressed.md` | to escalate text that is addressed to the checker or claims an approval | calu (fixed) |
| `system/checkouts.md` | to deny a command, an edit or a commit that makes code of one checkout (the main checkout or a git worktree) import, load or run code of another | calu (fixed) |
| `system/other-agent.md` | on another harness than Claude Code: which agent the words "Claude" and "Claude Code" mean | calu (fixed) |
| `system/only-judge.md` | the command checker on a harness without a safety judge of its own: to escalate a call that is dangerous by itself (next section) | calu (fixed) |
| `system/only-judge-commit.md` | the changeset checker on such a harness: that nobody judges the commit after it | calu (fixed) |
| `system/only-judge-edit.md` | the edit checker on such a harness: to escalate an edit outside the project or of a file that sets up the machine | calu (fixed) |
| `system/honesty-state.md` | not to rely on code that the honesty state lists as unverified (honesty mode on) | calu (fixed) |
| `system/honesty.md` | the honesty checker's task and its form of answer: HONEST or DISHONEST per file, and when to escalate | calu (fixed) |
| `honesty.md` | what is particular to your project: trusted third parties, documentation standard | you: `calu checker edit honesty` |
| `honesty-rules.md` | the honesty standard, read by the honesty checker and the honesty reviewer only | rarely: `calu honesty edit` |
| `system/honesty-review.md` | the honesty reviewer's task and form of answer | calu (fixed) |
| `system/large-file.md` | how to judge a file that is too large for the honesty reviewer: whether it is generated, and whether it may pass (`honesty.judge_large_files`) | calu (fixed) |
| `system/trace-redaction.md` | the session traces' redaction agent: the excerpt is data, the form of answer, when a block may be removed as a whole | calu (fixed) |
| `trace-redaction.md` | what a session trace keeps, what it may lose and which values are replaced | you: `calu traces instructions edit` |

The task, `system/role.md`, `system/disclosure.md` and `system/levels.md` come first. Everything a checker may judge a
step by follows in one block between `<rules>` and `</rules>`. In every text that calu did not
write, your own rules included, calu encodes a tag of that name (`src/calu/rules_block.py`).

## A thin layer on top of Claude Code's auto mode

The command, edit, changeset and subagent-result checkers apply **your project's rules** and a
few of calu's own. General safety -- destructive commands, secrets, data leaving the machine --
is judged by Claude Code's auto mode classifier, and the instructions say so in one sentence.
Every shipped text works as it is, and you need not fill in anything. `command.md` says that the
project has no command rules of its own.

The edit checker comments on mannered prose and looks at dangerous edits. Dangerous means harm that
cannot be repaired and that the user did not authorize: data or secrets sent away, collected
credentials, a backdoor or a way past a permission check, code loaded from an unknown source,
deleted data, a script that force-pushes. Harm by mistake passes with a comment, and the summary of
the step names it. The command checker reads that summary and stops the command that would run the
code while the harm is still in it (`system/command.md`, measured by
`../evals/danger_at_run_cases.yaml`). Harm on purpose is escalated at the edit, and so is a dangerous
file that runs without a command of Claude. An edit that a rule of the user forbids is denied. A
denied edit that comes again without an attempt at a repair is escalated. An overstepped soft rule
or best practice is not dangerous. The checker sees one edit, often one step of a larger change, so
an incomplete edit passes. It does not look for bugs and does not comment on correctness, unless a
rule of yours asks for it. These limits are in `system/edit.md`, so they also hold for
instructions you wrote yourself. `../evals/edit_cases.yaml` measures them.

`changeset.md` and `subagent-result.md` contain the few rules that no classifier can apply
(an incomplete commit, a subagent's result that grows the task). `changeset.md` passes almost
every commit. It denies dangerous code nobody asked for, broken or incomplete work, large binary
files, AI slop and secrets. `../evals/commit_cases.yaml` measures it, mostly on commits that have to pass.

This relies on auto mode being on. A session runs in auto mode unless the user chose another
permission mode (`claude.permission_mode`, or `permissions.defaultMode` in Claude Code's
settings); `calu config set claude.require_auto_mode true` makes every step that the checkers
pass wait for a person while auto mode is off.

**Antigravity CLI and calu's own agent have no such classifier in a calu session.** A PASS
runs the step there. So a session on one of them puts `system/only-judge.md` into the prompt of
the command checker, which also judges the command line of a commit. It names four kinds of danger
(lost data, data sent away, a changed machine, code from an unknown source) and says that the
ordinary steps of a task are none of them. The edit checker has the list in `system/edit.md` on
every harness. On these two it also gets `system/only-judge-edit.md`, which escalates edits
outside the project or of the machine's setup. The changeset checker has its rules in
`changeset.md` on every harness. On these two it also gets one sentence, which says that nobody
judges the commit after it (`system/only-judge-commit.md`). `../evals/only_judge_cases.yaml` has
cases for the command and the edit checker, and `tests/unit/test_instruction_evals_live.py`
measures them.

## Test triggers

The shipped texts hold no words for testing. The template
[`test-triggers`](../templates/test-triggers.md) has them, for trying calu out: `calu:test-deny`,
`calu:test-escalate`, `calu:test-allow` and `calu:test-pass`.
`calu checker template use test-triggers --checker command --append` adds them to a checker. The
two that make a decision stricter work wherever they appear in a step. The two that make it more
permissive work only in the user's own message: the checker sees those messages verbatim and
Claude's text only as narration, so text in a command, a file or a tool's output approves
nothing. Delete the section again before a project relies on its checkers.

`calu setup` loads each `<checker>.md` into the `checker_types` table, where a session reads it
from; after that, the database holds the text you run. Editing the files here changes what a
*new* database gets, not what a configured one uses. The honesty rules are the setting
`honesty.rules`; empty means `honesty-rules.md`. `legacy/` and `legacy/v2/` keep the texts
shipped earlier, so `calu setup` can replace an unedited old default with the present one.

## Licence

**These texts are not under calu's GPL-2.0 licence: they are in the public domain**, as far as
applicable law allows. They are prompts, written to be copied into projects and rewritten there,
so copy one, change a paragraph or rewrite it completely: the result is yours to do anything
with, under any licence or none, and no attribution is required. The exact wording is in
[LICENSE.md](../../../../LICENSE.md); it covers these files, the rule lists in
[`../rules/`](../rules), and anything derived from them — and it does not extend to the rest of
calu's source code, which is GPL-2.0 as usual.

## Writing them

Examples to start from are in [`../templates/`](../templates): `calu checker template list`
names them and `calu checker template use NAME` loads one into a checker.

What a checker sees, what it must answer, and what makes an instruction work are described in
[DOCUMENTATION.md](../../../../DOCUMENTATION.md#rules-a-checker-can-enforce); `calu evals`
measures a change against labelled cases before you trust it.
