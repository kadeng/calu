# Questions that wait for the owner: the detail

The owner answered Q23 to Q29 of `PLAN.md` §11 on 2026-12-18, and six follow-up questions
the same day. His words are requirement 113 in `REQUIREMENTS.md`, and what they settle is
D345 in `PLAN.md`. The sections of the questions as they were asked are in this file at
commit `2eb52710`, the six follow-ups at commit `b235af24`.

This note now has three things: the two points still open, what the owner asked back and
what the code says to it, and how Claude read an answer where it took a reading. When a
point is answered: record the owner's words in `REQUIREMENTS.md`, the decision in
`PLAN.md`, and remove it here.

The owner also said on 2026-12-18 that the branch is not merged to `main` yet and that no
implementation round starts until something else is done first, which he will explain.
The work the answers leave is listed in `HANDOFF.md` and is not started.

## Still open

### 1. "shadow" is the default today, and the owner takes it for a testing mode

The owner: "shadow mode overhead is paid for when shadow mode is enabled. We won't have a
lot of shadow mode usage, shadow mode is just a vehicle for (manual) testing, nobody
would use this for real."

As built, `honesty.codalu.mode` is "shadow" without a setting. So every installation that
has the codalu program runs shadow mode, and pays for the comparison and the sweep's
model call. What each value does today:

| Mode | The review judges | Who decides which users are judged again | Extra |
|---|---|---|---|
| "off" | files whole (no outlines without codalu) | word search and its judge | none |
| "shadow" (the default) | unit by unit | word search and its judge | a comparison row per changed unit, and the sweep's model call, both only recorded |
| "enforce" | unit by unit | codalu and the sweep | none |

No value gives "unit by unit, the search decides, nothing recorded". So until the owner
makes "enforce" the default, the choice is between three defaults: "off", which gives up
the review unit by unit; "shadow" as now, with a testing mode's overhead for everyone;
or a fourth value that uses codalu for the outlines only. Claude's recommendation: the
fourth value as the default and "shadow" for testing, because it keeps what a session
does today and takes the overhead away. It is the owner's to decide.

### 2. The Rust toolchain of `install.sh`: Claude's reading, to confirm

The owner: "it should not *replace* an existing rust toolchain, it may use it, but not
replace without explicit user authorization."

Claude's reading for the build: `install.sh` uses the `cargo` on the path when that one
can build codalu at the pinned version (with rustup it fetches the pinned toolchain
beside the others and changes no default). Otherwise it installs the pinned toolchain
into a directory of calu's own, and touches neither `~/.cargo`, `~/.rustup`, the shell
profile nor the path. It never changes or removes an installation it finds. Open: whether
a toolchain of calu's own beside an existing one counts as "not replacing" and needs no
question.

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
  switchable everywhere a setting can be changed. `honesty.codalu.mode` exists, and the
  web interface's settings form has it. The VSCode extension has no switch for it.
- **Q29, part 4**: the narrower following of a changed import stands
  (`codalu_link._rebound`); it may be reviewed later.
- **Q29, part 5**: `calu.refindex.lsp`, `servers.py`, `honesty.language_servers` and
  `honesty.unconfined_project_servers` stay. The edit checker's rule about an edit
  designed to break a language server was not mentioned and stays.
