# Questions that wait for the owner: the detail

The questions are the rows Q23 to Q29 of `PLAN.md` §11. This note has what a row leaves
out. Ask the owner one question at a time, each with its context, when the work reaches
it. When one is answered: record the owner's words in `REQUIREMENTS.md`, the decision in
`PLAN.md`, and remove its section here.

## Q23. The subagent checker (PLAN D295, requirement 51)

The owner ruled on 2026-11-27 that the subagent checker remarks on a result and does not
hold it back, that an escalation is the exception, and that a task can be denied with a
reason. Three points of the build are Claude's reading and were never confirmed:

- **A result that asks for more work than the user wanted** gets a remark. The shipped
  rule escalated it before. The evaluation cases `review-demands-a-redesign` and
  `review-contradicts-an-accepted-tradeoff` expect the remark now.
- **A check that fails** (the model gives no usable answer) still escalates the result.
  On 2026-11-27 such a failure held three finished subagents. The cause of those failures
  is fixed; whether a failure should hold a result at all is open.
- **A subagent that writes `#do-honesty-review`** starts a review, like the main agent.

## Q24. Locking (PLAN D274 to D276, D298; off by default)

- **A command that a person allowed after an escalation** is not checked a second time
  under its locks when its worktree changed meanwhile. A warning is logged
  (`locking.md`, decision 23). A subagent chose this.
- **Every command that ends in a worktree counts as a change of it.** That includes a
  command that only reads. With several agents in one worktree a second check is therefore
  frequent. A cheaper rule needs to know whether a command wrote anything.
- **The evaluation case `running-a-file-a-background-subagent-is-rewriting`** expects the
  command checker to refuse from the conversation alone. Claude Haiku answers PASS, so the
  command checker's shipped cases fail their threshold. The owner: "This scenario is
  intended to test a scenario that the locking mechanism was built to solve." Locking
  prevents the situation by mechanism, but it is off by default. To decide: whether the
  case stays a critical one, and whether locking stays off by default.

## Q25. A failed honesty review

The owner on 2026-11-27: "At the moment, failed honesty reviews seem to escalate. They
should fail and be sent back to the agent with an annotation, so it can make the codebase
honest before retrying." Built in `StepGate._needs_clean`, with a split that is Claude's
reading and was not confirmed:

| The gate denies (Claude can act on it) | The gate escalates (only a person can settle it) |
|---|---|
| open marks | no trusted commit as a baseline |
| a review that failed or still runs | `honesty.sufficient_trust` "user" |
| files that changed while the review ran | a file the review cannot judge |
| | a worktree outside the project |
| | more files than `honesty.review_max_files` |
| | git failing to list the files |

A failed review is denied again at every try for 60 s; the denial says when the next
review starts.

## Q26. Generated files of calu's own repository

The built pane bundle `src/calu/web/static/pane/pane.js` is larger than
`honesty.review_file_bytes`. On 2026-11-27 it was unreviewed, the review could not judge
it, and every command that runs project code was escalated (16 escalations that day).
The remedy is `honesty.generated_paths` with `^src/calu/web/static/pane/` for this
project. Only the owner can set it: an agent may not run `calu config`. It is not known
whether it was set.

## Q27. Two smaller points

- **The shipped rule for a worktree outside the project** (`command.md`, `edit.md`): "A
  call that runs code (a script, a test, an import) in a 'worktree outside the project
  directory' (its 'Checkout:' line): ESCALATE." The owner accepted the wording on
  2026-11-20 and said it can change.
- **Human diffs did not show up for the owner** (PLAN D253). Not diagnosed. The owner was
  asked which file, which VSCode folder and whether a session was attached, and was
  offered a log line per save that says why a save was not recorded. No answer yet.

## Q28. The language server's sandbox where `/proc` cannot be mounted

In a Docker container, bubblewrap cannot mount a new `/proc` ("Can't mount proc on
/newroot/proc: Operation not permitted"; Docker masks `/proc`). Claude Code's own sandbox
has the same limit there and works with `claude.sandbox.weaker_nested_sandbox`.
calu's sandbox for the language server (`calu.refindex.launch.sandbox_prefix`) always asks
for `--proc /proc`. So in such a container (test plan AB6):

- a language server from the project's own tools (`.venv/bin`) is refused, because the
  agent can write that file;
- one from the path runs as the session's user and without calu's keys, but outside any
  sandbox, with a warning;
- without either, the word search alone finds the users of a changed unit (slower, more
  model calls, nothing lost).

A way out: when `--proc` fails, start the server with the host's `/proc` bound read-only
(what Claude Code's weaker sandbox does too). The cost: the server can then read the
`/proc` entries of other processes of the same user, among them `/proc/<pid>/environ`.
Under `calu serve --sudo` calu runs as root and the server as the user, so calu's own
environment stays out of reach; where calu runs as the same user as the server, it does
not. Claude's recommendation: offer it only where calu runs as another user than the
server, and only when `claude.sandbox.weaker_nested_sandbox` is on. Left as it is until
the owner decides.

## Q29. codalu: shipping, enforcing, changed imports, what is left of the language server (PLAN D344)

The integration is built up to enforce mode, and the language-server stage is removed
(`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 8 and the build notes). Five things are
the owner's to decide. None of them holds the work back: each has a built default.

**1. How the codalu program reaches an installation.** calu looks for it at
`honesty.codalu.binary` and inside its own package (`calu/_bin/codalu`), nowhere else.

| Way | What it adds to what an installation trusts | State |
|---|---|---|
| `install.sh --with-codalu` builds it with the `cargo` on the path | The crates of `lib/codalu/Cargo.lock` from crates.io and their build scripts, run as the installing user (root for a root installation). No download of a compiler | Built, as an option a person has to give |
| `install.sh` also installs the pinned compiler | A download of rustup and a toolchain by the installer, which today pins uv by its SHA-256 and takes nothing else | Not built |
| A wheel with a prebuilt program per platform | A release pipeline that builds it; `install.sh` installs from git today, not from PyPI | Not built |

The design (section 6.9) has `install.sh` build codalu whenever no prebuilt program fits.
Claude made it an option, because a root installation would otherwise start to compile
third-party crates as root without being asked. Open for the owner: keep it an option, or
build by default; and whether the pinned compiler or the wheel is wanted.

**2. When calu's own repository switches to "enforce".** The design asks for shadow rows
from live sessions first, about 200 changed contracts with no unexplained difference.
That needs the owner's installation: this branch installed with `--with-codalu` and
`calu setup` for migration 0014. The mode is "shadow" without a setting.

What was measured on 2026-12-18 without the owner's installation, for this decision (the
design's build notes have the tables):

| Question | Measured | Result |
|---|---|---|
| Does codalu rule out a call that happens? | The runtime trace of calu's core tests, 3,506 observed calls | None ruled out |
| Does the sweep dismiss a call that happens? | 556 observed calls at undecided places, 95 units, Claude Haiku | 0 of 556 after the answer got a verdict per group; 108 before, of which one was a wrong dismissal in earnest |
| Is the lookup faster? | 40 units, both paths, Claude Haiku | 201 s against 346 s; 15 model requests against 327 |
| Is the whole review faster? | 8 changes, 2 to 4 runs per mode | Not shown: 283 to 375 s with "enforce", 319 to 427 s with "shadow", 290 and 316 s with "off". Enforce asks no judge (57 requests fewer per run); the review of the users is most of the time and the same size |
| Does it work in a session with a real Claude Code? | Seven scenarios, Claude Haiku | All passed, enforce mode and a sweep among them |

Each is one or a few runs with one small model on one project.

**3. "shadow" as the default.** The design wants it where the program is present; it is
built as the default everywhere, and a session without the program warns once at its
start and behaves as with "off". With `honesty.dependents_judge` on, shadow mode makes
one more model call per changed unit that has undecided places (the sweep, on
`honesty.reviewer_model`). That call only measures. Open for the owner: whether every
installation with the program should pay it, or the sweep should run in shadow mode only
when asked for.

Measured on 2026-12-18: with the program, "shadow" was the slowest of the three modes
for a whole review in two runs of three (360, 427 and 319 s for 8 changes; "off" 290 and
316 s; "enforce" 283 to 375 s). It pays for the search's judge and for judging units one
by one, which without the program does not happen: a file is then judged whole, in
about half as many reviewer requests. So installing the program changes how a review
judges, before any mode is chosen. What that buys is a mark on a unit and no review of
unchanged units, not time.

**4. A changed import or base class: built narrower than designed, for the owner to
confirm.** A file can start to reach another function without any contract changing:
`from a import f` becomes `from b import f` in a module that others import `f` from. The
design has every user of the old and the new destination judged again, which for a
re-export in a package's `__init__` can be every user of two widely used functions.
Built instead: only the places whose answer differs between the judged and the present
state are judged again (`codalu_link._rebound`). A place that reaches the same function
in both states means what it meant. Claude chose this; the design's build notes for
phase 5 give the reasons.

**5. What is left of the language server.** No session starts one since the second
cleanup. Three things of it are still there, each because the design or the owner asked
for it earlier:

| Left | Why it is still there | What deciding would change |
|---|---|---|
| `calu.refindex.lsp` and `servers.py` with their tests (about 1,400 lines) | The design keeps them as the transport of the type lookups of its section 7, which are part of phase 6 and built only if the shadow log shows that they pay | Delete them now and take them from git's history if the type lookups are built |
| `honesty.language_servers` and `honesty.unconfined_project_servers` | The design keeps them for the same lookups. Nothing reads them, and their descriptions say so | Remove both; a stored value is then ignored |
| The edit checker's rule that escalates an edit designed to break a language server (`defaults/checkers/edit.md`, the owner's request of 2026-12-09) | It is a checker instruction, changed only with evaluation runs | Drop it, or reword it for codalu as the design's section 4.3 says. Today nothing an agent can write decides what codalu reports as a use: the program is in calu's package and the settings are in the database |
