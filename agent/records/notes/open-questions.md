# Questions that wait for the owner: the detail

The owner answered Q23 to Q29 of `PLAN.md` §11 on 2026-12-18. His words are requirement
113 in `REQUIREMENTS.md`, and what they settle is D345 in `PLAN.md`. The sections of the
questions as they were asked are in this file at commit `2eb52710`.

This note now has two things: the follow-up questions the answers leave, and how Claude
read an answer where it took a reading. When a follow-up is answered: record the owner's
words in `REQUIREMENTS.md`, the decision in `PLAN.md`, and remove it here.

The owner also said on 2026-12-18 that the branch is not merged to `main` yet and that no
implementation round starts until something else is done first, which he will explain.
The work the answers leave is listed in `HANDOFF.md` and is not started.

## Follow-up questions

### Q24. Locking

The answer: with locking on, a command whose worktree changed between its judgement and
its run is examined again, also after a person's judgement.

1. **Who examines a command again that a person had allowed?** Two readings:
   the checkers judge it again under its locks, and the person is asked again only if
   they escalate; or it goes straight back to the person. Today a command the checkers
   passed is checked again by the checkers (`calu.session.tool_gate._check_again`).
2. **The evaluation case `running-a-file-a-background-subagent-is-rewriting`.** It expects
   the command checker to refuse from the conversation alone. Claude Haiku answers PASS,
   so the command checker's shipped cases miss their threshold. Locking prevents the
   situation by mechanism and stays off by default. Does the case stay a critical one?

### Q25. A failed honesty review

The answer: a retry is refused for 3 s, not 60 s.

1. **"Multiple reviews cannot be triggered with one response / turn."** Is this a rule to
   build (at most one honesty review per turn), or the reason why 3 s are enough?
2. **The split between what the gate denies and what it escalates** was Claude's reading
   and is not confirmed by the answer:

   | The gate denies (Claude can act on it) | The gate escalates (only a person can settle it) |
   |---|---|
   | open marks | no trusted commit as a baseline |
   | a review that failed or still runs | `honesty.sufficient_trust` "user" |
   | files that changed while the review ran | a file the review cannot judge |
   | | a worktree outside the project |
   | | more files than `honesty.review_max_files` |
   | | git failing to list the files |

### Q29. codalu

1. **Does `install.sh` build codalu in every installation from now on?** The answer says
   it installs the pinned compiler and builds from the sources of the given repository
   and ref. Open: whether the build is the default, with an option to leave it out, and
   whether that also holds for a root installation, where the build scripts of the
   crates in `lib/codalu/Cargo.lock` then run as root. Today the installer downloads
   nothing but uv, pinned by its SHA-256; rustup and the toolchain would be the second
   download.
2. **The sweep in shadow mode.** With `honesty.dependents_judge` on, shadow mode makes one
   model call per changed unit that has undecided places, and only records its result.
   The answer keeps "shadow" as the default until the owner switches. Open: whether
   every installation with the program pays that call, or the sweep runs in shadow mode
   only when asked for. Measured on 2026-12-18: "shadow" was the slowest mode for a
   whole review in two live runs of three.

## How Claude read an answer

- **Q23 "agreed"**: all three points stay as built. A result that asks for more work than
  the user wanted gets a remark, a check that fails still escalates the result, and a
  subagent's `#do-honesty-review` starts a review.
- **Q24**: locking stays off by default. Every command that ends in a worktree still
  counts as a change of it, a command that only reads included, because the answer
  accepts lower productivity for the guarantee.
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
- **Q29, parts 2 and 3**: "enforce" becomes the default when the owner says so, after his
  own manual tests, without a fixed count of shadow rows. Until then the mode has to be
  switchable everywhere a setting can be changed. `honesty.codalu.mode` exists, and the
  web interface's settings form has it. The VSCode extension has no switch for it.
- **Q29, part 4**: the narrower following of a changed import stands
  (`codalu_link._rebound`); it may be reviewed later.
- **Q29, part 5**: `calu.refindex.lsp`, `servers.py`, `honesty.language_servers` and
  `honesty.unconfined_project_servers` stay. The edit checker's rule about an edit
  designed to break a language server was not mentioned and stays.
