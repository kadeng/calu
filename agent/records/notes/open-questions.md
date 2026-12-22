# Questions that wait for the owner: the detail

The owner answered Q23 to Q29 of `PLAN.md` §11 on 2026-12-18, and six follow-up questions
the same day. His words are requirement 113 in `REQUIREMENTS.md`, and what they settle is
D345 in `PLAN.md`. The sections of the questions as they were asked are in this file as
it stood before the commit "Records: the owner's answers to Q23 to Q29", the six
follow-ups before the commit "Records: the owner's answers to the six follow-up
questions".

This note now has three things: what is still open, what the owner asked back and what
the code says to it, and how Claude read an answer where it took a reading. When a point
is answered: record the owner's words in `REQUIREMENTS.md`, the decision in `PLAN.md`,
and remove it here.

## Still open

Nothing. The owner answered the last two points on 2026-12-18 (requirement 113, its last
paragraph; `PLAN.md` D346):

- The default of `honesty.codalu.mode` is a fourth value, "outline": codalu for the
  outlines, the word search decides, nothing is recorded. "shadow" is for testing.
  (Changed on 2026-12-22, requirement 125: "shadow" is gone and "enforce" is the default.)
- `install.sh` and the Rust toolchain: "As mentioned, implement that." The owner did not
  correct Claude's reading, so it is what gets built: `install.sh` uses the `cargo` on the
  path when that one can build codalu at the pinned version (with rustup it fetches the
  pinned toolchain beside the others and changes no default). Otherwise it installs the
  pinned toolchain into a directory of calu's own, and touches neither `~/.cargo`,
  `~/.rustup`, the shell profile nor the path. It never changes or removes an
  installation it finds.

The owner also said that the branch goes to `main` once it is good, and that good
includes a UI test.

## What the owner asked back, and what the code says

**"Why longer than 3s? What's the rationale? Was the 60s hold a hack to ensure this?"**
(about the rule that one response starts no more than one review)

- The 60 s are not about dishonest code. They apply only after a review that failed
  itself: a model error, a timeout or a malformed answer
  (`review_runs.REVIEW_RETRY_S`, in the code since 2026-11-12). A review that ran and
  left marks holds nothing back: the next command after the fix starts a new review at
  once.
- The reason then was a back-off. A command that needs a clean state waits for the
  review, and a review may take up to `honesty.review_timeout_s` (600 s). Without a
  hold, every further command after a failure starts another review against a model
  that is failing. It was not built to limit reviews per response.
- What already limits reviews: one review runs per checkout at a time, and a caller
  that finds one running waits for it; a review that would read exactly what the last
  one read is not run again and its answer is given again; an agent's
  `#do-honesty-review` with no tool result since the last one starts none.
- What does not hold as a rule: "one review per response". Several commands of one
  response each ask for a clean state. If files changed between them, each can start a
  review, because the state is another one. With the intended behaviour below, the
  edits of a response are applied before its review starts, so one review serves the
  response.
- With 3 s instead of 60 s, a failing model is asked again by every command that comes
  3 s or more after the failure.

The owner's decision after this explanation: the 60 s stay for now. The intended
behaviour is that no edit is applied in a worktree while its review runs, so that no
review stacks up behind another. It is documented in `change-review-design.md`, section
16, and is a backlog item outside the codalu workstream.

## How Claude read an answer

- **Q23 "agreed"**: all three points stay as built. A result that asks for more work than
  the user wanted gets a remark, a check that fails still escalates the result, and a
  subagent's `#do-honesty-review` starts a review.
- **Q24**: locking stays off by default. Every command that ends in a worktree still
  counts as a change of it, a command that only reads included, because the answer
  accepts lower productivity for the guarantee. A command a person allowed, whose
  worktree changed, goes to the checkers again under its locks, and to the person only
  if they escalate. The evaluation case
  `running-a-file-a-background-subagent-is-rewriting` is no critical case while locking
  is off; how the case is marked is to build with the rest.
- **Q25**: the split between what the gate denies and what it escalates stands as built,
  for now.
- **Q26 "Will do."**: the owner sets `honesty.generated_paths` to
  `^src/calu/web/static/pane/` for calu's own project himself. No agent may run
  `calu config`.
- **Q27**: the human diffs that did not show up (PLAN D253) are a backlog item, outside
  the codalu workstream. The wording of the rule for a worktree outside the project was
  not mentioned and stays as accepted on 2026-11-20.
- **Q28**: nothing is built for a sandbox where `/proc` cannot be mounted. A helper
  program that cannot be confined there runs as the session's user without calu's keys,
  as codalu does today with a line in the log. A language server from the project's
  `.venv/bin` may be used there too; that matters once the type lookups of the codalu
  design's section 7 start a server again, and `honesty.unconfined_project_servers` is
  the setting kept for it.
- **Q29, part 1**: `install.sh` builds codalu in every installation, a root installation
  included, from the sources of the given repository and ref.
- **Q29, parts 2 and 3**: "enforce" becomes the default when the owner says so, after his
  own manual tests, without a fixed count of shadow rows. Until then the mode has to be
  switchable everywhere a setting can be changed. `honesty.codalu.mode` exists, the web
  interface's settings form has it, and the VSCode dialog lists it among all settings.
- **Q29, part 4**: the narrower following of a changed import stands
  (`codalu_link._rebound`); it may be reviewed later.
- **Q29, part 5**: `calu.refindex.lsp`, `servers.py`, `honesty.language_servers` and
  `honesty.unconfined_project_servers` stay. The edit checker's rule about an edit
  designed to break a language server was not mentioned and stays.
