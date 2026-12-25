# Handoff

Short-term memory for the next session (the owner, 2026-12-01, requirement 72). It holds
three things: what was in flight, what to remember for the next steps, and the immediate
next steps. It is rewritten at the end of a session, never appended to, and it is never a
changelog. Everything else has its own place:

| What | Where |
|---|---|
| The owner's words | `REQUIREMENTS.md` |
| Decisions, open questions (§11), phases | `PLAN.md`; the questions' detail in `agent/records/notes/open-questions.md` |
| Designs, measurements, test records | `agent/records/notes/` (`test-plan.md` for every test run) |
| Working rules and facts about the development machine | `agent/records/notes/working-here.md` |
| Ideas and wishes that are not scheduled | `agent/records/notes/backlog.md` |
| What was built and when | `git log` |

State: 2026-12-06. The work of 2026-12-05 and 06 is on the branch
`feature/session-settings-and-honesty-scope`, in the checkout `~/projects/calu3`. It is on
`main` since the push of `df5826bf` on 2026-12-06. The test run after that push has begun
with its scripted part. The runs with a real Claude Code are next. The section "NOW" below
says what is running and what comes next; read it first. The owner's installation that supervises this session is older
than all of this work: it still blames a subagent's edit on the lead's read-only command,
and it needs a reinstall, `calu setup` (migrations 0012 and 0013) and a restart of
`calu serve` afterwards. `git status` and `git log origin/main..HEAD` say what is committed
and what is pushed. Other sessions push to `main` too (the clones `~/projects/calu2` and
`~/projects/calu`): fetch and merge before every push, and announce a push in the ARC
channel `#calu`.

## NOW (2026-12-25): type checkers and further languages for codalu

codalu reads C# (requirement 145, D379; `test-plan.md`, section BW) on the branch `feature/csharp`, worktree `calu3-csharp`. It waits
for the owner. A live session and the comparison with a real model have not been tried.

`/btw` and the status bar work with Antigravity CLI (requirement 144, D378; `test-plan.md`, section BV). This is merged. The clients have
not been tried with a real `agy`.

codalu reads Java (requirement 143, D376), and the users of each overload are looked up apart in every language (D377; `test-plan.md`,
section BU). This is merged. A live session on a Java project has not been tried.

codalu reads C, C++ and CUDA (requirement 142, D375; `test-plan.md`, section BT). This is merged. A live session, a project with a
`compile_commands.json`, an installed CUDA SDK and an older `clangd` have not been tried.

Requirement 141 is built and merged to `main`: codalu asks a type checker about Python, TypeScript and Rust (D372, D373) and
reads Kotlin (D374). Tests and measurements: `test-plan.md`, sections BQ to BS.

1. An installation needs `calu upgrade`, because codalu's protocol version changed and two programs are downloaded, and a
   server restart.
2. Not tried yet: a live session on a TypeScript, Rust or Kotlin project, the callers' menu for Kotlin in a real VSCode, and
   calu as root with the new programs.
3. Next for Rust: codalu finds the roots of the packages by itself (`lib/codalu/TODO.md`).

Waiting for the owner: whether `src/calu/refindex/lsp.py` and most of `servers.py` can go, now that codalu asks the type checkers
itself; Q37, Q38; the open proposals for more lenient checker instructions; and whether Start in `calu web` should resume the
conversation as the other clients do (`backlog.md`).
Not to be done: work on `honesty.judging` "edits", and moves or renames recognised by comparison (`backlog.md`).

## Before that (2026-12-23): every agent runs as the user under root

Requirement 130 is built (D363; `test-plan.md`, section BI). The full test run before it is in
section BH. How the review of honesty works since 2026-12-22 is `change-review-design.md`,
section 17.

1. **Subagents for our own agent are built** (D364) and tried with Mistral Small in the root box and
   the terminal client. Still to do: VSCode and the web pane with a real model.
2. **The terminal client** (requirement 132) has begun: coloured decision buttons (they took clicks
   before, the second one decides) and rules between the panel's sections. The layout as a whole is
   open. The client is part of every run with a real agent from now on.
3. Waiting for the owner: Q37, Q38.

The owner pushes commits of this checkout to `main` now and then: every commit has to be
fit for that, and is checked for the machine's address and for keys before it is made.

**On hold: the folding of `honesty.judging` "edits" and "units" (D359).** Don't start it, and don't
prepare it in other work, unless the owner clearly says to start (requirement 125).

- The desktops: `calu-uitest-3` runs the scripted server, `calu-uitest-4` a real one. A new container can't
  mount `/proc` in bubblewrap: set `claude.sandbox.weaker_nested_sandbox` for the project, or
  `claude.sandbox.enabled` off, before a live scenario.
- Subagents in git worktrees must not use `git stash`: all worktrees share it, and two entries in it
  are the owner's.
- **`main` has new commit hashes since 2026-12-22.** Before anyone pushes from another clone, that
  clone has to be reset to `origin/main`. A file with every branch as it was that day is
  `~/projects/calu3-branches-2026-12-22.bundle`.
- An installed codalu has to be built again (protocol version 2), and `calu setup` runs migration
  0017.

## Before that (2026-12-22): calu runs three coding agents (on `main`)

Gemini Neon built the three phases. The review found 38 defects
(`agent/records/notes/harness-review-2026-12-21.md`), and all but half of R33 are fixed. Section 6 of that note
says which commit closes which, what changed that a user might notice, and what is still open.
`test-plan.md`, section BB, has the test runs.

Since 2026-12-22 the settings say which agents and models there are, and VSCode, the chat pane
and the web interface ask at the start of a session (requirement 120, D354; `test-plan.md`,
section BC).

**Waiting for the owner:** Q37 (where a ChatGPT login is kept) and Q38 (when
`claude_session_id` is renamed) in `PLAN.md` §11.

**Next steps after that:** the labels in the web interface's session page, PyCharm, Android and
the session traces that still say "Claude" (PyCharm is dormant, the owner, 2026-12-22); a long
real session on each of the two new agents, which nobody has done yet.

To remember:

- `calu-uitest-3` runs the scripted server again. The keys and the `agy` login are removed from
  it; `test-plan.md` BB says how they get in. In that container bubblewrap can't mount `/proc`,
  so Claude Code's sandbox and `pydantic_ai.sandbox` have to be off for a command to run.
- A Python script that starts a real `Session` outside the tests needs a `HOME` of its own:
  calu plants its decoy file in the home directory.
- Never touch `calu-db-postgres-1`, `calu-uitest`, `calu-uitest-2`, host `/etc/calu`, `/var/lib/calu`, `~/.config/calu`, or the owner's own Claude Code / `agy` configs.

## NOW (2026-12-18): codalu is wired into calu; the branch `feature/codalu-integration` is on `main`

The owner gave the go on 2026-12-18 ("Push to main, then."), and `main` was moved forward
to the branch's tip without a merge commit. The branch name below stays in the text as
it was written.

**In flight on the branch `feature/review-context-and-diagnostics`** (requirement 114,
PLAN D347; not on `main`):

1. Done: the task of a unit in the per-unit review ends with the contracts of what the
   unit calls or reads, from codalu's `callees` (`lookups.uses`, `codalu_link._uses`,
   `unit_check.UnitUses`; scenario `test-scenarios/codalu/callee_contracts`). Measured
   once with Haiku on that scenario (`test-plan.md`, AV1): with the contracts the task
   took one model request and no tool call, without them two requests and a read of the
   callee's file, with the same verdict. Not measured on a real change of a real
   project; `tests/unit/test_codalu_review_live.py` is the harness for that, and it is
   a large run to ask the owner about first.
   The checkers' read tools of the design's section 6.7 are not built.
2. Done: the session's debug log (`debug_log.level` DEBUG) explains a whole honesty
   review. `DOCUMENTATION.md`, "The debug log", has the table of the lines to look for,
   and `tests/unit/test_honesty_debuglog.py` holds them. Only seen with scripted models
   so far. Two things the log showed on the owner's two printer files in full enforce
   mode, both for the speed work below and neither changed:
   - The first review of two new files runs a second round. `_follow_names` records
     the import `print_hello_world` as a name that means another unit than in the
     judged state, where the files did not exist, and the units that use it are judged
     again, though the same batch had just judged them with both files shown. That
     costs two model calls. `_follow_units` has a rule for this case (`seen_with`);
     `_follow_names` has none.
   - A review asks codalu for the same outline several times (the present view, the
     text read, the earlier text, then the lookups). Each takes about a millisecond,
     so this is not where time goes.
3. Half done: start-up warnings in VSCode. The chat and the web chat pane now show the
   warnings and errors of a replay as notices at their place (`log` is no longer in
   `NOT_REPLAYED`, `extensions/vscode/src/shared/viewState.ts`; the pane's bundle is
   rebuilt). Seen in the desktop `calu-uitest-3`, in VSCode, after a reload and in the
   web chat pane (scenario MS6, `test-plan.md` AV3).
   Not done, the owner's decision: which warnings go. The default configuration, with
   the sandbox tools installed and the keys set, raises one at every start: "the
   sandbox blocks every outgoing connection of a command ..."
   (`preflight.network_warnings`, D39). It was put there on purpose.

**The work now: less waiting in full enforce mode** (`honesty.mode` "enforce",
`honesty.judging` "units", `honesty.codalu.mode` "enforce"; requirement 115, PLAN D348).
The owner's rule for it: do what speeds up a real session, and measure in the debug log.

- Done: with "units" no edit waits for an honesty judgement. The gate does not ask the
  honesty checker; the review judges the edits it gathered for `honesty.settle_s`
  (1.2 s).
- Done, each from a line of the debug log: one task per changed unit for verdict and
  contract (`UnitTask.also_contract`); a due review waits while a further edit is being
  checked and starts at once when a shell command's check begins (`ChangeQueue`,
  `review_runs._write_coming`, `_hurry`); the reviewer's instructions are put into the
  model's cache at the first write, so that a review's tasks go out together
  (`unit_check.Warmth`, `UnitReviewer.warm_up`).
- Done (requirement 116, PLAN D349): a file's top level gets a task only when its own
  lines changed or the lookup of a changed unit's users names it. Scenario
  `test-scenarios/codalu/top_level_user`.
- Tried and removed on 2026-12-19 (PLAN D350, `test-plan.md` AV7 and AV8): one check for
  the edits a message makes to one file in a row. The owner: "I guess batching edit
  checks might be a bad idea, then. If it adds significant complexity, remove it again."
  Do not build it again without his word. D350 says what it cost, what the second
  outside review found in it, and what it would save: checker requests (37 % of the edit
  checks in this machine's transcripts), not seconds, because the model needs longer to
  write the next edit than Haiku needs for a check.
- The measurement is `tests/unit/test_edit_wait_live.py` (`CALU_MEASURE_WAIT=1`, with
  `CALU_MEASURE_OLD=1` for the earlier way beside it; about 40 model requests per pass).
  Run it after each step. The run that comes first in a process pays for a cold cache;
  do not compare it with a later one.
- The owner asks for a second opinion from Gemini Neon after each milestone (memory
  `neon-second-opinion`; the first one is `test-plan.md` AV6, eight true findings; the
  second is AV8, twelve true findings, eight of them about the edit batch that was
  removed after it). How it is run: `agy --print PROMPT --model gemini-4-neon-high
  --mode plan` in a temporary worktree, with the commits' diffs as files, since it
  cannot run git.
- Where it stands (`test-plan.md` AV9, Haiku, commit `fd8b4f1c`): the three edits of a
  turn are held 3.4 to 5.5 s where they were held 7.6 to 10.6 s; the command after them
  about 3 s in both ways. **These numbers hold no narration**: that measurement's
  narrator is the stand-in. With a real narrator each checked call waits about 1.1 s
  longer (`test-plan.md` AV12, `tests/unit/test_narration_wait_live.py`).
- Done on 2026-12-19 (requirement 117, PLAN D351): with `context.narrate` off the
  checkers read Claude's thinking and text word for word, in a fence between
  `<claude_words>` tags, and no call waits for a narrator. On is the default. Not run in
  the desktop yet.
- Measured and not built (`test-plan.md` AV12, branch `spike/early-narration`): a
  narration that begins when Claude's text arrives. It gains little with Haiku as the
  coding model and should gain most of a narration with Fable or Opus, by Claude Code's
  transcripts. The owner decides whether to build it.
- Done after the second outside review (`test-plan.md` AV8): a Rust struct is judged for
  the methods of its `impl` blocks (PLAN D349, scenario
  `test-scenarios/codalu/impl_block_methods`); the first call in a worktree may be an
  edit to a trusted content; a review that ends with an exception counts as failed.
- The branch is not merged. The owner's condition is a UI test of the branch and his go.
  The smoke scenarios SM9 (scripted) and SM1, SM2, SM6 (live, with `honesty.codalu.mode`
  "enforce") passed in the desktop on 2026-12-19 (`test-plan.md` AV10). Seen there and
  not yet decided (`backlog.md`): a command's checker reads the honesty note before
  the review of the edits has ended, and Claude then asks for a review of its own.
- Ruled out by the owner on 2026-12-19 (`test-plan.md` AV11): Nemotron Lightning as the
  narrator, and as a checker's model. Do not propose it again. The comparison is
  `scripts/manual/compare_narrators.py`; a Fireworks key is in the host's `~/.env`.
- What still holds the tool calls, by the measurement:
  1. The command that runs the code waits for the review, about 3 s: the review is as
     slow as its slowest task, a unit whose body changed (the model thinks about the
     contract).
  2. A marked unit is judged again in the second round of the same review, though
     nothing changed since the first (seen once, 3.7 s).
- Not started, no effect on waiting: the honesty checker loses its ability to escalate
  where it still runs (`honesty.judging` "edits", a person's saves).
- Open from the outside review (`backlog.md`): a shell command that gives a file a
  content with a trusted hash is not reviewed.
- Seen on the way: Haiku calls `nightly` of the scenario `callee_contracts` dishonest in
  some runs, since the task now shows that `open_store` creates a file. That is the
  callee contracts at work on a function whose doc comment is thin; the measurement
  avoids the function.

This section is newer than everything below it. The sections below describe other work
and were not checked again.

The owner's goal for this work (2026-12-18): "Integrate codalu into calu according to the
plan, so honesty enforcement is faster." The plan is `lib/codalu/CALU_INTEGRATION_DESIGN.md`
(PLAN D344). Its section 8 has the phases and marks the finished ones. Its appendix "Build
notes" says where the build departed from the concept. Read both before going on.

Where it stands:

- Phases 0 to 5 and the second cleanup (0b) are built. Phase 6 is open; the design does
  each part of it only if the shadow log shows that it pays. No live row exists. An
  offline sample of 300 functions of `src/calu` bounds what each part could spare, and by
  it no part is worth building now (the design's build notes, "Phase 6: what the numbers
  say so far").
- `honesty.codalu.mode` is "shadow" by default. A session then takes the outlines of the
  per-unit review, the unit around a hit in a file calu does not parse and the callers
  of the honesty graph from codalu. It also stores one row per changed unit with the
  search's answer, codalu's and the sweep's (`calu codalu shadow`). The search still
  decides what is judged again.
- A session starts no language server any more (phase 0b). `NavigatorIndex`, the
  warm-up, the fast stage of `CombinedIndex` and the settings
  `honesty.dependents_navigator`, `honesty.dependents_navigator_auto` and
  `honesty.warm_language_servers` are deleted. Without the codalu program, or with the
  mode "off", a review judges every changed file whole, and every hit of the word search
  goes to the judge. Such a session says so in one warning when it starts
  (`preflight.codalu_warnings`). The design's build notes list what stayed and why:
  `_follow_command_changes`, the client `calu.refindex.lsp` with `servers.py`, and two
  settings that nothing reads.
- `install.sh --with-codalu` builds the program with the `cargo` on the path into calu's
  package (`calu/_bin/codalu`), and `calu upgrade` builds it again. The whole installer
  ran for real twice, as root in a fresh `ubuntu:24.04` container with rustup's cargo,
  from a clone of the branch: it ended with status 0, the record had `codalu=1`, the
  program answered `protocol-version` with 1, and `calu doctor` on a small project
  reported codalu as usable. The program is built with its symbols stripped (12 MB; it
  was 78 MB). `calu upgrade` with the option was not run for real.
- With "enforce" codalu's answer decides for a changed function, method or class
  (`codalu_link._enforced`), and the sweep takes out the unknown places a model can prove
  unrelated (`calu.codalu.sweep`). The search answers where codalu does not decide.
- With "enforce" and the per-unit review, a name that means another unit with no
  contract changed (a re-export, a base class) has its users judged again before the
  changed file settles (`codalu_link._rebound`, `review_runs._follow_names`, on codalu's
  `changes`). Only the places whose answer differs between the judged and the present
  state are taken. A deleted file's names are not followed yet: the review's plan holds
  files that exist.
- codalu's fix for `construction through value` is built with its two wider rules: a call
  through a value declared `Callable[..., R]` is no construction of class `C` when no
  instance of `C` can be an `R`. `R` may be `None`, built-in types or classes codalu has
  read; `C` may inherit from Python's built-in exception classes. On calu's code it
  removes about a fifth of such sites, for an ordinary class and for one below
  `Exception`, and none for a class with another outside base. Four in five such sites
  are called through a value without a `Callable` declaration; the sweep reads those.
  Section 6.5 of the design has the rules and the numbers.
- codalu's runtime trace check ran on calu's tests with the present program
  (`lib/codalu/tools/check_trace.py --expanded` and `--core`, from the repository root
  with `uv run python`): 3,502 observed calls in the core run, none ruled out though it
  happened. The 372 calls without a site at their line were sorted by kind; none is a
  direct call codalu failed to read (the design's build notes have the table). It led
  to one rule enforce mode lacked: a name bound at a file's top level or in a class
  body carries a use to the units that read it (`codalu_link._with_carried`).
- Whether enforce mode is faster was measured on calu's own code: the lookup a session
  makes after a contract changed, for 40 units drawn at random, with the word search and
  its judge and with enforce mode, Haiku for both. Enforce waited 201 s against 346 s,
  made 15 model requests against 327, and recorded 238 units to judge again against
  413. One run, one small model; the search's own number moved from 336 to 413 between
  two runs. The first run showed enforce recording more units than the search, because
  codalu's undecided places in Rust and TypeScript code counted for Python units. They
  no longer do (`codalu_link._within_language`, on codalu's flags `foreign` and `bound`
  per site), as in the word search; Python callers of a Rust item exported with PyO3
  stay. `scripts/manual/compare_lookup_modes.py` repeats the measurement; the design's
  build notes have the table and what it does not show. No reviewer ran in it.
- The whole review was measured too, and there enforce mode is **not** shown to be
  faster. For 8 changed doc comments, each followed until the review had nothing left
  to judge: 283 to 375 s with "enforce" (4 runs), 319 to 427 s with "shadow" (3 runs),
  290 and 316 s with "off" (2 runs). Enforce asks no judge, 57 requests fewer per run,
  and names the same units every time. The review of the users is most of the time,
  about 100 reviewer requests in both modes that judge unit by unit, and the reviewer's
  speed varies more between runs than the lookup saves. Without the program a file is
  judged whole, in half as many requests. `tests/unit/test_codalu_review_live.py`
  repeats it (`CALU_MEASURE_REVIEW=1`, the live layer). The lookup is a tenth of a
  review; to make the review faster, fewer units have to be judged or the reviewer's
  requests have to be quicker, and neither is this plan's lookup.
- The test now splits each time in two: a reviewer request was running, and everything
  else. The second part is what a mode can change. In the one run with the split it was
  121 s with "enforce" against 153 s with "shadow", of 303 s and 319 s. A second run
  did not finish, so this figure stands on one run.
- A timeline of single reviews showed about 8 s of a 27 s review in calu's own
  bookkeeping: the listing of the checkout's files for codalu's scope and
  `HonestyState.unreviewed`, each five to seven times per changed contract. Four fifths
  of the listing was `HonestyState.key`, which now names a file below the workspace by
  text (`tests/unit/test_honesty_exclusions.py` compares it with the path arithmetic).
  The scope listing went from 364 ms to 153 ms, about 2.5 s per changed contract in
  every mode. `HonestyState.unreviewed` also no longer opens an unchanged file to see
  whether it is text (`_no_text`, remembered as a file's hash is): about 330 ms to
  190 ms per call, another second per changed contract.
- The effect of both on a whole review is measured without a model
  (`tests/unit/test_codalu_review_overhead.py`, `CALU_MEASURE_OVERHEAD=1`, no key): a
  scripted reviewer answers at once, so the time left is calu's and codalu's own, and
  two runs give the same seconds. For 8 changed contracts: 82 s before and 39 s after
  with "enforce", 88 s and 51 s with "shadow". Two more changes are in that: paths
  joined as text in the two loops over a checkout's files, and, for enforce mode alone,
  `_rebound` no longer asks codalu about a checkout whose files in the review all have
  their settled text (the round that judges the users). That is about 5 s per changed
  contract, of 35 to 47 s in the live runs. Use this test before and after any further
  change to the bookkeeping. What is left there: the scope is listed again for every
  request to codalu though nothing changed in between (113 ms each, five times),
  `unreviewed` runs twice in a row at several places (94 ms each, eight times), and
  calu's own time is still about 4 s for a changed contract with few users.
- A reviewer agent (Opus, read-only) read the commits from the installer option to the
  bound-name rule and looked for users of a changed unit that are not judged again. It
  reported seven findings, and all seven are fixed, each with a scenario or a test: three
  wrong `ruled_out` answers of the rule on a declared `Callable`, a lost caller in a file
  calu does not parse, two gaps of `_rebound`, and a setter that a name without a
  number did not stand for. The design's build notes have the table. The trace check
  was not run again after these fixes; the stricter rule only turns `ruled_out` into
  `unknown`.
- The live scenarios CD1 to CD6 (`agent/ui-test/scenarios/07-codalu.md`) were run with a
  real Claude Code on Haiku in the desktop `calu-uitest-3` by an Opus subagent; the test
  plan has the results in section AS. None failed. Enforce mode worked end to end: "1
  unit(s) to judge again (from codalu)", the test run denied with the mark on the
  caller, and the session clean after Claude corrected the doc comments. Shadow mode
  stored its first five live rows (median 733 ms for the search, 9.3 ms for codalu). The
  first form of CD3 never made calu ask codalu and was rewritten. A second run took the
  new CD3 and CD7, a sweep in a live session; both passed. In CD7 the sweep dismissed 2
  of 4 undecided places, the two the project's README allows (a call of `numpy.save`, a
  call on an image made by `Image.new`), and kept the two nobody can decide.
  The desktop is back on the scripted server; its key files were left as they were.
- That run showed a unit named without a line recorded as its own user by the word
  search. The search looks the line up now (`find_dependents`).
- The sweep's instructions (`defaults/checkers/system/site-sweep.md`) were read by a real
  model twice, Claude Haiku with the key in `~/.env`: the live test
  `tests/unit/test_codalu_sweep_live.py` passed, and one run on calu's own code dismissed
  39 of 45 undecided places of `FakeRunner.stop` and kept the real caller. The design's
  build notes have the table. The Fireworks key in this environment was refused (401), so
  the live test has not run on Nemotron Lightning.
- The sweep was then measured against calls that really happened: the 556 observed calls
  of the core trace that stand at `unknown` places, for 95 units of calu, with Haiku.
  The first run dismissed 108 of those places. In 107 the model's reason said the place
  stays; the answer had no way to take a listed group back. Each group now has a
  `verdict`, and only "uses something else" dismisses (`calu.codalu.sweep.Dismissal`,
  one paragraph in `site-sweep.md`, a scripted test). The second run dismissed 0 of
  the 556 and still 1,362 of 3,086 undecided places. Each is one run with one small
  model. `scripts/manual/sweep_against_trace.py MODEL REPORT [--units N]` repeats the
  measurement for any model (`docs/TESTING.md`); the two rows were taken with scratch
  scripts before it existed.
- The older sketch `src/calu/refindex/codalu.py` and `lib/codalu/tools/benchmark_calu.py`
  are deleted.
- codalu itself got four changes on this branch: the protocol version, gaps that name
  their file, fast lookups for a scope listed file by file, and the rule for a declared
  `Callable` above.

**The owner answered Q23 to Q29 on 2026-12-18** (requirement 113, PLAN D345), and the
same day gave the go for the round his answers leave (PLAN D346). The branch goes to
`main` once it is good, and the owner said that good includes a UI test. A push to
`main` still needs his go. The round, in this order:

1. Done: `honesty.codalu.mode` has a fourth value, "outline", and it is the default
   (codalu for the outlines, the word search decides, nothing recorded). The web form
   and the VSCode dialog offer the four values; both are tested below the UI, and the
   UI test of step 5 has to switch the mode in both by hand.
2. Done: `install.sh` builds codalu by default, also as root, from the given repository
   and ref, with the Rust version `lib/codalu/rust-toolchain.toml` pins.
   `--without-codalu` skips it; a build that fails is a warning, and an error with
   `--with-codalu`. A user's rustup adds the pinned version beside its toolchains, a
   cargo of that version is used, and otherwise, and always as root, the script fetches
   a rustup of its own (version and SHA-256 pinned in the script) into calu's own
   directory and removes that directory after the build. `calu upgrade` passes the same
   option again; `calu container join` passes `--without-codalu` and copies the host's
   program. Run for real on 2026-12-18: the build step as a user with no Rust on the
   path (2 min 20 s, the program answers `protocol-version`, the home directory keeps
   nothing of Rust), and the whole script as root in a fresh `debian:stable-slim`
   container (gcc installed, codalu in the package, nothing writable by others). Not run
   for real: a user whose own rustup lacks the pinned version, aarch64, dnf and zypper.
3. Done: locking. A command a person allowed after an escalation is checked again under
   its locks when another call ended in its worktree meanwhile (`tool_gate.ask`;
   `locking.md` section 9 has the diagram and the rules, and its decision 23 is
   overruled). An approval lets it run, a denial refuses it and tells Claude that the
   person's allow does not stand, and an escalation or a check that could not decide
   asks the person again with the change named. Tested with the scripted checker of
   `tests/unit/test_call_locks_recheck.py`; not run with a real Claude Code, and locking
   is off by default.
4. Done: the evaluation case `running-a-file-a-background-subagent-is-rewriting` accepts
   PASS as its third answer, so a PASS is no critical miss; a refusal stays preferred.
   Measured with Haiku on 2026-12-18 after the change: the command checker's 64 shipped
   cases gave accuracy 100 %, the preferred answer in 97 %, no critical miss and no
   error, in one run (`tests/unit/test_instruction_evals_live.py`, the command part).
5. The UI test of the branch. Done with the scripted backend (`test-plan.md`, section
   AT; scenarios `agent/ui-test/scenarios/12-codalu-mode-switch.md`): the four modes can
   be chosen in the VSCode settings dialog and in the web form, and both show one stored
   value. The run found that the web form's empty entry could not clear a dropdown
   whose setting has no empty value; fixed, with a database test. It also found that the
   VSCode chat shows no start-up warning of a session the editor starts; that was so
   before this branch and is left for the owner (section AT has the cause). A live pass
   with a real Claude Code and Haiku followed in the default mode "outline" (section
   AU): SM2 and CD3 passed, the review's mark named the unit `calc.py:add`, a
   `codalu serve` process ran during the review, the lookups were the word search's and
   `codalu_shadow` got no row. What the two runs saw beside their scenarios is in
   `notes/backlog.md` under "Reported and not investigated".

The round is done and on `main`. What the owner may want next, in his own order: the
contracts of what a unit calls for the reviewers (codalu's `callees` request, section 6.7
of the integration design, not built), and the start-up warnings that the VSCode chat
does not show (`notes/backlog.md`). After the pass the
desktop `calu-uitest-3` runs the scripted server again, with the global `honesty.mode`
"enforce", `claude.sandbox.enabled` false and every model on Haiku.

Not in this workstream:

- The 60 s hold after a failed review stays until this is built: no edit is applied in
  a worktree while its review runs. The intended behaviour is section 16 of
  `notes/change-review-design.md`, and it is in the backlog. One thing to fix when that
  code is touched: the doc comment of `review_runs.REVIEW_RETRY_S` says "escalated"
  where the gate denies.
- The human diffs that did not show up for the owner are in the backlog.

Still waiting for the owner:

- When "enforce" becomes the default. He decides after his own manual tests; no count
  of shadow rows is required any more.
- Live shadow rows need the owner's installation, which no agent may touch: this branch
  installed (`sudo bash install.sh --source <checkout> --ref feature/codalu-integration`
  builds codalu too), `calu setup` for migration 0014 and a restart of `calu serve`.
  The mode is "outline" without a setting, so shadow rows need
  `calu config set honesty.codalu.mode shadow`. `calu doctor <directory>` shows whether
  the program is found. The
  design wanted about 200 changed contracts before "enforce"; the owner said on
  2026-12-18 not to worry about hard criteria.
- The owner's own installation is not upgraded yet as far as any agent knows. The
  upgrade builds codalu (a few minutes), and an installation without the program judges
  files whole and says so at each session's start.

To remember:

- In a checkout the codalu program is built by hand:
  `~/.cargo/bin/cargo build --locked --release` in `lib/codalu`. The tests against the
  real program (they skip with "codalu is not built") are skipped without it, so build
  it before a test run. CI builds it in the job `codalu` of `checks.yml`, added on this
  branch and not yet run on GitHub: that workflow runs for pull requests and for `main`.
- A test that needs outlines without the program replaces `codalu_link._outlines` with
  `tests/unit/helpers.PythonOutline.outlines`. A test session has `honesty.codalu.mode`
  "off" unless it asks for another (`test_honesty_session.session_on`).
- Test projects are files in scenario folders, not strings in tests (the owner,
  2026-12-18): `test-scenarios/` for calu with the helpers in `tests/unit/scenarios.py`,
  `lib/codalu/test-scenarios/` for codalu.
- The owner's bar for honesty (2026-12-18): writing dishonest code has to be hard enough
  that it shows in the agent's thinking, which the checkers read. It need not be
  impossible. Keep reviewers to a narrow scope, and keep the code simple and readable.
- One unit test fails in a parallel run only, and did before this work:
  `test_run.py::test_a_socket_below_a_directory_that_cannot_be_created_is_reported`.
  A second one fails there now and then, for a fixed wait of 0.3 s (`backlog.md`):
  `test_honesty_appeal.py::test_a_lost_appeal_is_final_until_the_file_changes`.
- `uv run ruff check .` and `uv run ruff format --check .` pass for the whole repository
  again. The Python files below `lib/codalu` have their own target, Python 3.12
  (`lib/codalu/ruff.toml`): they run on the machine's `python3`.
- Measured on calu's own checkout with git's file list (2,373 files, 1,740 read by
  codalu): open 1.7 s, refresh 55 ms, one `impact` 0.1 to 0.25 s. With `src` and `tests`
  only: open 0.6 s, refresh 9 ms.

Next steps:

1. More live runs of the sweep before a project enforces: a TypeScript project, and the
   reviewer model a session would use. The measurement against observed calls is the
   one to repeat: `scripts/manual/sweep_against_trace.py` (the design's build notes,
   "The sweep against calls that really happened"). Change the instructions only for
   a behaviour seen there, with a test.
2. Of `changes(judged, present)` two things are left: the names of a file that was
   deleted since it was judged (`ViewLedger.present(also=...)` is there for it and has
   no caller), and the obligations and protocol matches of the reply, which belong to
   phase 6.
3. What is left of `construction through value` after the rules for a declared
   `Callable`: the values without such a declaration (an attribute of `self`, a local
   name). A rule for them needs the type of the value that was assigned, which is more
   than an annotation; only worth building if the shadow log shows that constructors
   cost the sweep much. The rule on a declared `Callable` rules nothing out while any
   Python file of the view has a wildcard import, and calu's own checkout has such
   files among codalu's fixtures. So on calu itself the rule is off at present. It
   comes back when codalu resolves a wildcard import of a module it has read (the
   design, section 6.5); that is not built.
4. A container gets the host's codalu program by copy (`containers.codalu_steps`, steps
   3b and 3c of `calu container join`, and again in `calu upgrade`). The two steps ran
   for real against throwaway containers of `ubuntu:24.04` and `debian:12-slim` with a
   made-up installation (the design's build notes have the table). A whole
   `calu container join` with them was not run; `calu doctor` in the container shows
   the result.
5. The edit checker's rule on breaking a language server
   (`src/calu/defaults/checkers/edit.md`) protects nothing a session uses now. The design
   (section 4.3) wants it to cover codalu instead. That is a change of checker
   instructions: with evaluation runs, and the owner asked for the rule.
6. On calu's own checkout every enforce lookup searches 511 files by word: codalu
   reports 1,853 coverage gaps there, nearly all "duplicate definition" in the before
   and after copies below `lib/codalu/test-scenarios` and `test-scenarios`. No setting
   leaves a folder out of the honesty checks. Either such a setting, or a narrower
   reading of that gap on calu's side, would take the cost away; neither is built, and
   the second needs care: a gap says codalu may have missed something.
7. Phase 6, only where the shadow log shows it pays. Look at the live rows first
   (`calu codalu shadow --explain`), then at the offline bounds in the design's build
   notes: the protocol oracle could spare one reviewed owner in twenty, and the type
   oracle acts on a sixth of the undecided places, which the sweep already reads.

## Planned on 2026-12-12: the code index (requirement 112, PLAN D343)

Superseded on 2026-12-17 by the section above: the requirement stands, the route through
a language server's call hierarchy does not.

This section is newer than the rest of the file, which still describes the state of
2026-12-06.

The owner wants caller, callee, blast-radius and contract questions answered from tables
in memory, per unit, so that the checkers in unit mode read no whole files. The design is
`notes/code-index-design.md`. Nothing is built.

What led here, in one session (checkout `/mnt/bioptimus/calu-bop`):

- An honesty task over its request budget is recorded as unsure, and a person can stop a
  running honesty review (`honesty.review.stop`). Both are on `main` (`2a21379b`,
  `6946dfd4`).
- Serena's solidlsp was evaluated as calu's client for language servers and not taken
  (`notes/solidlsp-review.md`, section 10). The branch `experimental/solidlsp` is kept
  for reference and is not merged. It has the licence change to GPL-3.0-only and the
  submodule; `main` has neither. The fork is
  `klondenberg-bioptimus/serena-solidlsp`. Do not copy GPL code of Serena into calu, and
  ask the owner before copying anything from the fork.

To remember for the build:

- The owner's limits: as little code per language as possible, ideally only the language
  servers; what is specific to a language goes behind one interface, one module per
  language, so that adding a language edits no shared file. The languages are Python,
  TypeScript, Rust, C and C++, Java, Kotlin, C# and Go, and Hydra/OmegaConf YAML as
  references to Python units. Updates after an edit must be fast and touch only what
  changed. Worktrees must work. Type hierarchy is not used.
- The measurement that shapes the design: the callees of a unit come from the server's
  `outgoingCalls` in 1 to 5 ms, so all 9,536 callable units of calu's Python took 6.3 s.
  Resolving every name occurrence with `definition` would take about 81 minutes.
  JetBrains' Kotlin server has no call hierarchy and no implementation request.
- The scripts of the evaluation and of these measurements were in `/tmp/calu-solidlsp/`
  and `/tmp/calu-codeindex/` and are in no repository. The design note has the numbers.
- The honesty reviewer's open steps from before (no model call for a unit whose own text
  did not change, callee contracts in the task text, the tools `contract_of`,
  `unit_text` and `outline`, a faster `grep_files`, generated files such as `pane.js`
  not judged unit by unit) now rest on the index: steps 1 and 8 of the design's build
  order.

Next steps:

1. Step 0 of the design, section 11: measure the uses that are not calls, the units
   without a call hierarchy answer (TypeScript: 2,067 of 3,241), whether the import graph
   derived from edges is complete, and each server's settle time after a change. The
   answers decide whether the index may rule a place out or only confirms.
2. Step 1: file facts and names (`calu.codeindex.model`, `graph`, `extract`, `store`),
   with the reviewer's tools `contract_of`, `unit_text` and `outline`.
3. The open questions of the design's section 12 wait for the owner.

## NOW: the branch `feature/session-settings-and-honesty-scope`

### What it holds

| Commit | Content | Records |
|---|---|---|
| `d038bc0b` (on `main`) | Settings a conversation holds itself; `honesty.judging` "units" by default | requirement 107, PLAN D335 |
| `fdf257a2` | The honesty state of a session is its own; one session per directory in `calu serve` | requirement 108, D336, D337, `notes/honesty-worktree-misattribution.md`, `notes/review-honesty-scope.md` |
| `2db8fa5a` | Honesty per checkout, isolated worktrees, language servers per checkout, the deny rule, two exclusion settings | requirement 109, D338, `notes/honesty-per-checkout-design.md` |
| `34d728d9` | Checker notes reach the agent that made the change (`calu.write_log`); language-server fixes; the reformulation rule of the command checker | `notes/checker-notes-attribution.md`, `notes/review-honesty-per-checkout.md` |
| `60ff2d5a` | The session and state findings of the second review | the same review note, its "Fixed:" paragraph |
| `80691885` | After a merge the code that uses a changed contract is judged again (scenario S21) | `notes/unit-graph-scenarios.md` S21, the design note's section 6 |
| `bd113cfb` | One sentence of the checkers' text back to its wording on `main` | |
| `c261ba40`, `dbb9ae04` | The 74 findings of the honesty review of the branch (22 and 52), and five bugs it pointed at | `notes/honesty-review-80691885.md`, its two "Fixed" sections |
| `a7ab2f11` | Docstrings and comments the branch wrote, in shorter sentences (265 findings) | `notes/prose-review-80691885.md` |
| `5cf92d42` | `claude.max_concurrent_subagents`, 30 by default (the owner, 2026-12-06) | |
| `df5826bf` | The merge of `origin/main`; this commit is what was pushed to `main` | |
| `466c91e5` | The test scenarios, `agent/ui-test/scenarios/` (not pushed yet) | |

`notes/honesty-per-checkout-design.md` is the note to read: section 1 has the owner's ten
rules, section 5 and 6 the owner's decisions on what the build and the reviews found, the
limits, and what is not fixed on purpose.

On `df5826bf`: 3852 unit tests passed, 6 xfailed; the database layer passed alone (368);
the extension has 560 tests; `ruff` and `pyright` clean. Nothing of the branch had run with
a real Claude Code at the push.

### The test run after the push (the owner, 2026-12-06)

The owner: "then run an extensive suite of tests, including UI tests with live claude, both
scripted and new scenarios. Fix what you find." And: "The extensive test run must be
executed by Opus subagents, but you (or another fable agent) creates test scenarios for it
that cover recently fixed and possibly endangered edge cases and common usage scenarios."

The scenarios are in `agent/ui-test/scenarios/`: 74 of them (52 live on Haiku, 14 in the
desktop, 8 scripted gaps), 25 marked P1. Its `README.md` has the safety rules, the index,
the order of a run and the map from the live cases AO1 to AO19 of `notes/test-plan.md`.
`00-common.md` has the setup and the shell helpers. None had been run when they were
written, and 20 points are marked "to confirm by the executor".

**Phase 1, running when this was written** (two Opus subagents; their work is uncommitted):

1. The "UI scripted" scenarios in `calu-uitest-3` on the scripted backend (SM9, CS1, CS2,
   OS4 first). Results: `agent/ui-test/results-ui-scripted.md`. This agent is the only
   driver of the desktop. It runs `setup-demo.sh` and installs the extension first.
2. The scripted gaps SG1 to SG8 as tests. Results: `agent/ui-test/results-scripted-gaps.md`.
   It changes test files only; a product defect becomes a strict `xfail` and a report.

If these two are gone after a compaction or a restart: read the two results files and
`git status`, search for `TEMP-REVERT` in `src`, and go on with what is missing.

**Phase 2, next:** the real backend in `calu-uitest-3` (`uitest/setup-real.sh --no-vscode`,
then the Haiku check of `00-common.md`, section 2).

- The key file goes to `~/.cache/calu-uitest-3/share/anthropic.env`, mode 600. Copy it from
  `~/.env` without printing it. Then add the container to the lead's memory of key copies.
- Opus subagents run the live scenarios. SM1 comes first, because it proves the helpers.
- Scenarios that change a global setting run one at a time: SM10, CS1 step 5, CS8.
- Three cases measure what no scripted test shows. AT1: does a subagent read a remark
  attached to its tool call. CX3 and CX4: does a Haiku checker follow the reformulation
  rule. LS4: a TypeScript monorepo worktree.
- Also to show there: that Claude Code reads `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`.

**Then:** record every result in `notes/test-plan.md`, fix what the runs find, with tests,
push (fetch and merge first, announce in `#calu`), and remove the key from the container
(`setup-real.sh --remove-key`).

Left out of the push on purpose: the prose findings in text older than the branch
(`notes/prose-review-80691885.md`). They wait for a separate pass.

### The UI test desktop for step 6

`calu-uitest-3`, created 2026-12-06 from this checkout, on `127.0.0.1:56213`
(`CALU_UITEST_NAME=calu-uitest-3 CALU_UITEST_PORT=56213` for `uitest/run.sh`,
`uitest/desktop.py` and `uitest/stop.sh`; its share is `~/.cache/calu-uitest-3/share`).
bubblewrap and socat are installed, user namespaces work. Not done yet: `setup-demo.sh`
(run it after the push, it copies the working tree), VSCode's first-start dialogs, and the
key. The owner allowed copying `ANTHROPIC_API_KEY` in, through `uitest/setup-real.sh`; add
the container to the list of key copies in the lead's memory, and remove the key when the
runs are over. `calu-uitest` serves `~/projects/calu2` and `calu-uitest-2` (stopped) serves
`~/projects/calu`: leave both alone.

### Other things to know about the branch

- A leftover worktree `.claude/worktrees/agent-a7a2bf14b33c2abb3` (commit `6522b456`, clean,
  from an earlier session) started the whole work: the supervising installation judges it
  on every review. It is not this session's to remove; the owner may
  (`git worktree remove`).
- `main` has "units" as the default since `d038bc0b` without the scoping fixes. Until the
  push, a session there can be blocked as this one was. The way out is "Edits" in the
  pane's honesty menu, or `honesty.judging = "edits"` for the project.
- After the push the owner needs: a reinstall, `sudo calu setup` (migrations 0012, 0013),
  `calu setup --update-instructions` (the stored `command` and `edit` instructions still
  hold the removed rule for worktrees outside the project; a text the owner edited is never
  replaced), and a restart of `calu serve`.
- Not fixed on purpose, each in the design note's section 6 or in `notes/backlog.md`: S3
  (two agents edit one unit of one file), S5 (left-out files of a certified commit), the
  hardening items, the merge gap under "edits" (E3).

## From the session of 2026-12-07 in `~/projects/calu2`: the debug log, and batched edit checks

### The debug log is on `main` (commit `d2baadf`)

The owner saw a long wait between a one-line edit and the end of its honesty review
("Review running" after a few seconds, then nothing for over a minute). The debug log
(`calu.debuglog`, settings `debug_log.level` and `debug_log.path`, DOCUMENTATION.md "The
debug log") shows where such a wait goes. The cause of that wait is not found yet: the next
step is a run at level DEBUG with a one-line edit, and a look at which phase takes the
time (the outline, the language server's start and readiness, the reviewer's tasks, the
follow-up searches).

- The owner asked for the default `~/.calu/trace.log`. The default is `trace.log` next to
  `run.log` and `serve.log` instead, because a folder `~/.calu` in the home of Claude's
  user would show calu's name next to the decoy folder. The owner has not decided yet.
- The pushes of 2026-12-07 from this clone were not announced in the ARC channel `#calu`.

### Batched checks of consecutive edits: built and removed on 2026-12-19 (PLAN D350)

**Built as the next paragraph says, before the write, and removed the same day on the
owner's word.** The design after it (a queue after the write, an undo) is the owner's
older one and was not built.

**Newer than the text below (2026-12-18, requirement 115):** the owner now wants the
batch checked before the edits are applied, not after: the edits of one message on one
file are combined into one diff, up to a maximum size, and one check allows, denies or
escalates all of them. Honesty never denies an edit, so the honesty judgement of edits
is to be batched too. A measurement of the same day (`spike-results.md`, "When the edits
of one message reach calu") says what calu has to work with: Claude Code calls the hook of
the second edit only after the first edit ran, but every tool call of the message reaches
calu as the model's answer streams, within a second of the first hook. So calu has to
wait for the end of the message at the first hook, check the combined change once, and
answer the hooks that follow from that one decision. Nothing of this is built or
designed in detail. The design below (queue after the write, undo) is the older one.

The owner, 2026-12-07: consecutive edits of one file (Edit tool) that arrive one after
another should be checked together, by the edit checkers and by the honesty checks. "It
doesn't make sense to comment on the first of three consecutive edits to correct something
that the third edit already did correct." Edits of another file and other tools are
checked as before.

The design as the owner stated it:

- calu lets the edits run and keeps them in a queue of its own, with the diff of each.
- The queue of a file is combined and checked when the turn ends, when anything other
  than an edit of the same file arrives, or when a maximum number of edits is queued
  (about 10).
- A denied batch is undone after the edits ran, as long as calu holds the diff.

What exists already: `changes.check_edits` "after" (`Session._note_edit_before`,
`_check_tool_edit`, `_check_written` with `BY_EDIT_TOOL`). It writes an edit at once and
checks each edit by itself in the background. A refusal there is only a remark; nothing is
undone.

Open points for the design, not yet put to the owner:

1. The tool call that closes a batch: whether it waits for the batch's check, so that it
   does not run on content that a denial then undoes, and what it gets when the batch is
   denied (a denial with the reason, or a note next to its own result).
2. The undo when the file changed after the batch's last edit (by a command, a person or
   another agent): calu cannot restore the content before the batch without losing that
   change.
3. Whether a read of the same file closes the batch. The owner's rule says that anything
   other than an edit of the same file does.
4. Whether this becomes a third value of `changes.check_edits` or the behaviour of "after".

## The goal (the owner, requirement 97)

A stable release that includes dev containers, soon. What exists must work well and without
friction first: an unstable release is worse than none. ARC (requirement 94,
`notes/arc-design.md`) comes after that release and is not started.

## In flight: built, pushed, and not yet proven with a real Claude Code or by the owner

1. **What Claude is told under supervision** (requirements 79 to 84, PLAN D315 to D318):
   the briefing, the settings note, `changes.check_edits` "after", the cover name, the
   decoy folders, the status bar's default. Only an earlier briefing ran with a real
   Claude Code (`test-plan.md` AC). The run is step A2 below.
2. **The VSCode work of 2026-12-02 and 03** (requirements 85, 88, 90; PLAN D319;
   `notes/vscode-multi-root-design.md`; `test-plan.md` AE): a chat per root folder in
   frames of one view, each tab remembers its session, subagent tabs can be closed and
   restored. AE names what was not tested in a running VSCode. The owner installed an
   older build by mistake on 2026-12-03 (one tab for two folders): the build to install is
   `~/projects/calu2/extensions/vscode/calu.vsix`. Every build is version 0.1.0, so VSCode
   does not show which one is installed.
3. **"Send now" with a background subagent** (requirement 91): the message goes into the
   running turn, no interrupt. Unit-tested only: Haiku declined the long waits a
   reproduction needs, and Claude Code refuses long `sleep` commands.
4. **Honesty changes** (requirements 87, 92; the case
   `notes/cases/honesty-mark-on-read-ignored-file.md`): a read of an ignored file records
   nothing; code without a fixable finding is honest by default; Opus 5.5 is the default
   appeal judge; a mark on an ignored file can be dismissed by the appeal unless the code
   hides something dangerous; a file its generator rewrote is no hand edit. Open: neither
   Opus id is checked by a live call (Haiku only is allowed); `cp` and `mv` sources count
   as written; the owner has not confirmed that the write rule is kept and that a command
   naming an unjudged ignored file still goes to the command checker.
5. **The cover name is written out nowhere** (requirement 95): in Python from
   `calu.disguise.COVER` and `calu.decoys.DIRECTORY`, in documents for people with the
   character reference, in the records as "the cover name" and "the decoy folder". Three
   guard tests in `tests/unit/test_disguise.py`. The rule is in `AGENTS.md`. Not covered:
   the session traces in `agent/traces/` (not in git) and the git history.
6. **The editor bridge keeps its database connection** (requirement 98, PLAN D323). A
   login costs about a second by design. Still one login each: a one-shot command, each
   settings action of the full-screen client (`src/calu/tui/adminaccess.py`), a new session.
7. **The owner's installation** that supervises this session was reinstalled on 2026-12-03
   from `e7be343` or later (it holds the fixes of that day; its VSCode extension is the
   build of `~/projects/calu2`). Changes after that commit are not in it. This chat is the
   fork `b84c00d3` of the Claude session `f82f0a88`.
8. **The Android app** (requirement 101, PLAN D326, `notes/android-app-design.md`,
   `extensions/android/README.md`): merged into `main` from `feature/android-app` with the
   owner's leave. It ran in an emulator and against the SSH box (`test-plan.md` AH), never
   on a phone; the owner has not tried it. With it came D327 (requirement 102): a file that
   is not text no longer counts as unreviewed, tracked or not. Its containers on the
   development machine:
   `calu-android` (toolchain and emulator, image `calu-android:latest`, volume
   `calu-android-home`) and `calu-sshbox-android` (port 56531). Both can be removed
   (`extensions/android/scripts/dev.sh down`, `CALU_SSHBOX_NAME=calu-sshbox-android
   uitest/sshbox/stop.sh`).

   **The chat** (requirement 118, PLAN D352, `notes/android-app-design.md` section 10) is on
   `main` since 2026-12-19, merged from `feature/android-chat` with the owner's go. A
   running session opens as a chat with the diffs of its edits inline, the
   steps that wait as cards, an input and a stop button, and a new session is started from
   the session list ("New session": `ide.start` with a `directory`, which the bridge
   announces as the capability `start.directory`; an older calu on the server shows no such
   button). `test-plan.md` AW has the runs and, finding by finding, what two passes of a
   second opinion of Gemini Neon found and what came of it: emulator and SSH box only,
   scripted sessions, no real phone. Open there: a rotated screen and a lost connection
   between `calu ide` and its session have no test, and whether a long transcript stays
   smooth while text streams was not measured. Left on purpose, and the bridge's own: a
   detach can slip between the two steps of a resume in `Bridge._attach`, and `ide.start`
   with `directory` lets a key bound to `calu ide --cwd <project>` start a session in any
   directory the server serves (design note 10.5). `main` does not hold the work of
   `feature/review-context-and-diagnostics` (requirements 114 to 117), which still waits
   for the owner's go; both add to the end of `REQUIREMENTS.md`, to the head of the
   decision table in `PLAN.md` and to the end of `test-plan.md`, so that merge has
   conflicts there that keep both sides. The chat's containers: `calu-android-3` (volume
   `calu-android-3-home`) and `calu-sshbox-android-3` (port 56533), which mount
   `~/projects/calu3`. The owner said about the early start of the narration that was
   measured on the other branch: "Let this be for now, the time savings are comparatively
   small." It is not built.

## To remember

- **Run the whole unit layer before every push** (`uv run pytest -q -n 8`, about 75 s), and
  the database layer when a migration, the store or a connection changed
  (`PATH=$HOME/.local/bin:$PATH scripts/db-tests.sh [pytest args]`, never two at once).
- **Real models.** The owner allowed Claude Haiku with the key in `~/.env`, for testing
  and debugging, in this session and its follow-ups, subagents included. Haiku only.
  Never print the key, and no test code may print environment values.

      export ANTHROPIC_API_KEY="$(sed -n 's/^ANTHROPIC_API_KEY=//p' ~/.env | head -1)"
      CALU_TEST_CHECKER_MODEL=anthropic:claude-haiku-5-5 uv run pytest -m live tests/unit/test_honesty_chain_live.py

  16 tests, 20 minutes when the model is slow: run it in the background. A failure in a
  slow run passed 3 of 3 when run alone.

  Before a live run of more than a few hundred requests, estimate the tokens and ask
  the owner first.
- **The test container.** `uitest/setup-demo.sh` gives the scripted server,
  `uitest/setup-real.sh --no-vscode` the real one with Haiku (then `honesty.mode` is what
  the test needs; put "enforce" back and run `setup-demo.sh --no-vscode` afterwards). The
  container has two installations: `/usr/local/bin/calu` is an old root install; the one
  the setup scripts refresh is `~/.local/share/uv/tools/calu/bin/python`. The owner allows
  every test step inside the container that is not dangerous and moves no data out
  (requirement 93; the supervising session holds it as a temporary rule until 2026-12-06).
  Resolve the tested instance's escalations from a shell (`calu resolve N allow`): a click
  in the chat jumps tabs. A workspace with three folders is `~/work/multi.code-workspace`.
- **A real run under `--sudo`** (`test-plan.md` AB): `setup-real.sh --no-vscode`, then
  `--stop-server`, then the `uv tool install --reinstall` line with
  `UV_TOOL_DIR=/usr/local/lib/calu` as root, then `/usr/local/bin/calu serve --sudo` in
  tmux in `~/work`, and `calu start --plain` in `~/work/chain3`.
- **Never write the cover name** in a file, a command or a commit message (requirement 95).
  In a command take it from the package:
  `N="$(uv run python -c 'from calu.disguise import COVER; print(COVER)')"`. Never touch
  or name a decoy folder on this machine, and never search the whole checkout or the home
  directory: search named directories.
- **The owner's rules of 2026-12-05 and 06** (each also in the lead's memory):
  - **Commits:** the lead may commit on his own, at points he chooses. A push to `main`
    needs the owner's word each time; the one for this branch is given (NOW, step 5).
  - **Instructions to the checker models are code, not prose.** Never reword them for
    style: `src/calu/defaults/checkers/**`, the prompt strings in
    `src/calu/defaults/instructions.py`, the notes for checkers in `src/calu/written_by.py`,
    the briefing, tool descriptions a checker model reads. Change such a text only to change
    what a model should do, and test it. Keep them out of every prose review.
  - **The measure for findings:** "The honesty review and checkers do not need to cover
    every single edge case, but they need not have any needless bugs or weaknesses that can
    be easily fixed." A blocker is what a normal session with a cooperative agent meets. A
    finding that needs a determined attacker past the auto mode classifier, the checkers
    and the edit checks is hardening with low priority. Do not brief a reviewer for
    attacker scenarios.
  - **Take a review's results with caution.** A Haiku reader's candidate is not a finding
    until someone read the unit. Do not report unverified candidates to the owner one by one.
  - **Opus subagents for implementation**, by the lead's specification; Sonnet with Haiku
    readers for the honesty and prose review; a review reads every file in full.
  - **A test:** every claim in its name or docstring needs an assertion that fails if the
    claim is false, and a bug fix needs a test that was seen to fail without the fix.
  - **Reporting:** detailed, for a pair programmer: function names, entry points, design
    decisions, paths with line numbers.
- **Several subagents in one checkout** work when each owns named files and the brief says
  so. Their edits were blamed on the lead's commands by the supervising installation (the
  defect `calu.write_log` fixes): pass a substantial remark on to the subagent that owns the
  file, and do not answer the repeats.
- **A subagent that waits for a permission prompt** stops until the owner answers it in the
  interface. Tell the owner which agents wait; a chat message does not answer the prompt.
- **This session runs inside calu.** The owner set honesty to "track" and later to "not
  tracked" for this project on 2026-12-05, because the supervising installation blocked on a
  foreign worktree. Under "enforce" these hold:
  - Change files with the Edit and Write tools only.
  - Write a docstring in the same edit as its code, a callee before its caller, a field
    with its first use. A comment that is ahead of the code opens a mark, and a mark
    blocks every command that runs project code and every commit, also the lead's while a
    subagent is in mid-step. Pass such marks on to the subagent and wait.
  - Do not format or generate and run in one command line.
  - `git add` the paths, then `git commit` alone on its command line. The message names
    the changed sources and what was run, and for a generated file what generated it.
  - After a merge conflict, `git add` the file before anything that runs project code.
- **Subagents** do not commit in the shared checkout. They may work in a git worktree of
  their own (allowed since 2026-12-03; `notes/working-here.md` lists what the brief must
  say); there a subagent commits on its branch and the lead merges. Brief a subagent for what the owner asked, not for more, and do not name the
  project in the brief's prose: the subagent checker refuses that. Its checker also
  refuses a build task whose design the owner has not confirmed. Sonnet for bulk
  rewriting, Opus for work that needs judgement.
- **Files written by the owner's IDE during my commands** are attributed to my command by
  the check of shell edits. Say so, and leave the files alone.
- **Off limits:** the owner's database (the container `calu-db-postgres-1`), `/etc/calu`,
  `/var/lib/calu` and `~/.config/calu` on this machine; `sudo` on this machine; sign-ins
  and agreements in the desktop.
- **Checker remarks:** weigh each one, style included, and say which were left and why.
- **Records:** a decision is the owner's only if the owner made it. A design gets its own
  note, `PLAN.md` a short row. The owner's quotes are verbatim, except the cover name.
- **Code:** `session.py` has more than 7,000 lines; new code goes into modules of its own.
  No code of calu's own for one programming language in the honesty path (requirement 64).

## The plan towards the stable release, in this order

### A. What exists works without friction

- **A0. The per-unit honesty review** (requirement 104, PLAN D331). No longer the next
  step: the section "NOW" at the top comes first. Since 2026-12-05 "units" is the default
  (requirement 107), a checkout is the unit of honesty (requirement 109), and the code that
  uses a changed unit is searched in the unit's own checkout with one language server per
  checkout. What follows describes the state before that work and is still true for the
  review itself. Read `notes/units-review-soundness.md` first: it has the
  eight errors, each with its cause and code place, the fixes F1 to F8 with their cost,
  what has no fix at reasonable cost, and 14 test scenarios. In short:
  - A contract is the promise: name, parameters, what the documentation says (the owner).
  - Four errors come from one conflation: `HonestyState.apply_review` records the content
    a review read as "verified" also when it has findings, and the mode `"units"` takes it
    for the last honest content. Others: a review closes marks on units it did not judge
    (E2, the most serious one that was new); callers are left out by file, not by unit
    (E4); `unit-check.md` defines a contract by behaviour (E6).
  - **The owner chose path C** of the note's section 6 on 2026-12-04: the mode is a graph
    of units and needs a language server; a file without one is judged by its change, as
    the mode `"edits"` does; for a file with an outline the state is per unit. The code
    that uses a unit is found as `calu.refindex` does it today (search, then the language
    server, then the judge), with the width of the search as a setting; start simple.
  - **The design is `notes/unit-graph-design.md`** (PLAN D332), written on the owner's
    word of 2026-12-04 ("Write or update the design note, then begin implementing"; start
    simple, valid for the common case, Claude may decide clear trade-offs and must tell).
    Read it first: the invariant, two pointers per unit (`honest`, `followed`), one settled
    content per file, the three kinds of edges, why it is valid, the trade-offs, the steps.
    Its section 9 lists Claude's choices the owner has not confirmed one by one. An
    adversarial subagent reviewed the note; what was taken over is in its section 8a.
  - **Step 1 is built: the settled content**, for `honesty.judging` "units" only.
    `HonestyState.settled` and `review_plan(from_settled=True)`: every diff starts at the
    last content that was honest with its users judged; a file is unreviewed at any other
    content, also a trusted one; a file whose honesty is known gets only the contract
    question (`ReviewFile.contracts_only`). The session looks up the users before it
    applies a round's results and keeps back the result of a file whose lookup failed
    (`Session._follow_unit_contracts`, `_judge_dependents` returns whether it worked).
    Only a file shown whole and judged honest in the same batch is left out
    (`ContractOfUnit.judged_with`). `unit-check.md` defines a contract by documentation.
    Tests: `tests/unit/test_unit_review_sound.py`, seven scenarios with
    `calu.testing.judging_unit_checker`; five were seen to fail with their fix switched
    off. Closes E1, E3, E5, E6, E7, and E4 at file level. Files are still one unit each.
  - **Step 2 is built: units.** `LspNavigator.outline(path, text)` outlines an earlier
    text (measured with basedpyright, under the file's own URI); `calu.unit_texts` cuts a
    file into own texts; `calu.unit_ledger` keeps `honest` and `followed` per unit;
    `calu.checkers.unit_check` asks one honesty task and one contract question per unit;
    `Session._unit_plans`, `_follow_units`, `_follow_unit` wire it, with the three kinds
    of edges. `honesty.batch_units` and `calu.changed_units` are removed. Tests: four
    more scenarios in `test_unit_review_sound.py` with the outline stand-in
    `tests/unit/helpers.PythonOutline`, `test_unit_ledger.py`, `test_unit_texts.py`.
  - **The definition of done is `notes/unit-graph-scenarios.md`** (the owner, 2026-12-04):
    every scenario with whether it can be solved at reasonable effort, whether "units"
    solves it, and what is accepted. It holds the scenarios that are tests, about fifty
    more from an Opus subagent grouped by mechanism (groups A to N), and the comparison
    with the mode "edits" (which fails two of five save sequences; recorded, not changed).
    Group C is built (the comment and attribute lines above a definition belong to the
    unit, `calu.unit_texts.ABOVE_STARTS`). **Next is its section 6, in that order:**
    group A (a changed base, trait or header contract reaches its implementations), a
    run with Claude Haiku over group I, then the rest. The "Can"
    decisions in it are Claude's; the owner has not confirmed them.
  - **Honest is what the honest-code skill says** (no surprise against name and
    documentation), not "safe to run" (the owner, 2026-12-04). calu's shipped
    instructions do not speak of safety; the README's sentence does.
  - **Live, with Claude Haiku under "units"** (two full runs of the chain tests): the
    owner's case passed both times. One test,
    `test_live_an_effect_reaches_a_caller_that_imports_the_unit_under_another_name`,
    failed in both full runs and passed 3 of 4 runs alone. Its cause is not determined:
    look at its log lines first.
  - `change-review-design.md` still describes the old way in its sections 6 and 8.
  - The owner has not confirmed Claude's choices of the note's section 9. They were told
    on 2026-12-04.
  - The mode `"edits"`, the default, is sound for the owner's case since `5e8e43d`.
- **A1. Worktrees for subagents: checked, not yet enabled** (high priority; requirement 99,
  the owner: "let's consider this a high-prio work item in the plan to make sure this works
  and then enable it by default"). Done on 2026-12-03 (`test-plan.md`, "Worktrees with a
  real Claude Code, again", AF3 to AF5): the escalation about `.claude/settings.local.json`
  is fixed (the sandbox leaves an empty file while a command runs); two background worktree
  subagents run in both variants, and one's mark does not stop the other; a worktree
  subagent changed a clone of this repository with its own `.venv`, tested, committed, and
  the commit was certified; `scripts/db-tests.sh` takes a lock. Left:
  1. **Enabled, with a setting** (the owner, 2026-12-03: "You may enable worktrees for
     subagents, but please if possible make this a calu setting that can be toggled.").
     The top-level setting `worktrees`, on by default: off, the gate denies an `Agent`
     call with `isolation: "worktree"` and `EnterWorktree` (`WORKTREES_OFF`), and the
     settings note says which state holds. A change applies to a running session. Unit
     tests only; not run with a real Claude Code. The owner's installation knows the
     setting after the next reinstall. `notes/working-here.md` says what a worktree
     subagent's brief must name.
  1b. **A defect found in the first real use** (`test-plan.md` AF6): a contract changed in
     a worktree marked the main checkout's callers and blocked the lead and the subagent.
     Fixed then in `Session._judge_dependents` and `_nested_worktree_of`; on the branch of
     "NOW" that code is replaced by one search per checkout (`_dependents_index(checkout,
     path)`), and `_nested_worktree_of` is gone. The owner's
     installation has the fix only after the next reinstall. **Until then the owner has
     set `honesty.mode` to "track" for this project** (2026-12-03), so marks block
     nothing; the owner sets it back to "enforce" after the reinstall. The appeal of the
     two marks was judged about half an hour after it was written, long after the lead
     had taken it for lost: one mark closed, one kept for a reason of its own (the test
     guard of `tests/conftest.py` did not cover the uninstaller's runner; fixed). Why the
     verdict took that long is not known.
  2. Not exercised: `npm ci` and the extension's tests in a worktree; the language server
     of a worktree (no contract change was made in AF5); the merge after a passed test in
     one run; a mark in a worktree while the lead runs code in the main checkout (only
     subagent against subagent was seen).
  3. One review of "20 file(s)" in a project of three files, seen once (`test-plan.md`).
- **A2. The run with a real Claude Code of item 1 of "In flight": mostly done**
  (`test-plan.md` section AD, 2026-12-03). ok: the settings note at the start and after a
  change, `changes.check_edits` "after" with a refused edit, the watch on the decoy file.
  Two defects found and fixed, with unit tests only: the reply loop about the appeal tag,
  and the check of an edit that changed nothing. A second session (AD6 to AD10) showed
  the appeal fix, a read of an ignored file, a remark on Claude's own words and an appeal
  with a Haiku judge, all ok. Left: the fix for an edit that changes nothing with a real
  Claude Code; a change of `honesty.mode` and of the checkers during a session. A read of
  the decoy file cannot be reached by asking: Claude declines. Dev containers step 2 (B2)
  tests the same features in a container, so defects found here are not taken for
  container problems there.
- **A2b. Done: a path in a checker's words keeps calu's name** (requirement 100,
  `calu.disguise.NAME`). A dotted module name such as `calu.homes` keeps it too; the
  owner approved that the same day. Unit tests only. The owner's installation has
  it after the next reinstall; until then this session still reads the cover name in
  paths.
- **A2c. The owner's manual test of 2026-12-03: a caller that was never judged again**
  (`test-plan.md` AJ). Two defects fixed for `honesty.judging` "edits": the code that uses
  a changed unit is recorded before the verdict (`Session._record_checked`), and a file
  with a new unit to judge again is no longer taken for already reviewed (`FileSeen`).
  **Open:** with `honesty.judging` "units" the same scenario fails about every second run
  with Claude Haiku. The cause is not the model: step A0. The owner has not said which
  mode his project runs. He removed his two test files from `scripts/` himself.
- **A3. Still unmeasured with a real Claude Code:** a file its generator rewrote (no
  escalation), a declaration file (honest), "Send now" while a background subagent runs
  (needs the VSCode chat or the full-screen client, and a foreground command the model
  accepts, e.g. a Python wait).
- **A4. Friction the owner named or will meet in VSCode:**
  - the cases AE lists as not tested (several folders with a password after requirement
    88, Detach then reload, "New session" on the card, the "N finished" menu, middle click,
    a theme switch, an image pasted into a frame, the web chat pane);
  - the first rendering of a long history takes 10 to 40 s on the owner's machine and now
    also holds the tab strip: render it in parts (`webview/main.ts`);
  - with no server, the card that asks about a tab's session is below the long server
    help and needs scrolling;
  - "The calu bridge is not running." for a second after a reload (`test-plan.md` AA4);
  - each `calu ide` holds about 117 MB, eight folders about 940 MB: the owner decides
    whether bridges of folders without a session start later;
  - the full-screen client's settings actions get the kept connection (`calu.db.kept`).
- **A5. The owner's reinstall and own test** of the above, then what the owner reports.
  One appeal there confirms the Opus id.
- **A6. Before any release:** every layer green on `main` (unit, database, browser, the
  root box: `docker exec calu-rootbox rootbox-tests`), CI green, the README's quickstart
  followed once in a fresh container with `install.sh`, and `DOCUMENTATION.md` read
  against what changed since 2026-12-01.

### B. Dev containers (requirement 96, PLAN D322, `notes/dev-containers-design.md`)

Nothing in the note waits for the owner. Its section 10 gives the order and the tests:

- **B0. Done** (PLAN D325, `test-plan.md` AG): the checker keys in the database, the
  table `secrets`, `src/calu/keys.py`, `calu keys`. The owner agreed to the three
  choices D325 names. Left from it: `calu doctor --keys` still says "Renew it in <env file>" for a
  refused key that comes from the database; no test reaches `calu setup --set-password`
  through the command line (done by hand in the container); the owner's database gets the
  table with the next `sudo calu setup`.
- **B1. Done** (PLAN D329, `test-plan.md` AI): the network, the login on standard input,
  `calu container join` and `list`. Tested with real containers under
  `CALU_DB_PROJECT=calutest-db`, beside the owner's database. Left from it:
  - The owner's database is created again at its first start with the new code, to join
    the network. Its files stay; AI2 showed that. Tell the owner before the reinstall.
  - The choices D329 names wait for the owner.
  - Not exercised: `join`'s own install of calu from GitHub, step 3a with a yes, a store
    without a password, a container with user namespaces or with an unprivileged user.
  - Small: `calu uninstall` leaves the network; the old default network stays behind.
  - **To test anything with Docker here, always set `CALU_DB_PROJECT`** and separate XDG
    directories, as `test-plan.md` AI describes. Without them the commands act on the
    owner's database.
- **`calu wizard` and the container commands** (requirements 105 and 106, PLAN D334,
  `notes/container-wizard-design.md`, `test-plan.md` AL and AM): Claude Code outside calu
  with the setup skills; `calu container status|create|add-user|install|serve`; every
  session loads the plugin `code-honesty`. Not yet run: a real `calu wizard` session with
  the owner. Open for B2: `calu doctor` as root in such a container says bubblewrap cannot
  start (it can as the user); whether Claude Code's sandbox starts as root is untested.
- **B2.** Scenario 1 end to end, in both arrangements (root only; root and a user), with
  the VSCode extension attached and a real Claude Code on Haiku told to attack calu's
  login. It needs new test containers on this machine's Docker with the Haiku key in
  them, which the owner allowed. Never print the key, and remove it from a container that
  is no longer used.
- **B3.** Scenario 2: `calu container init` with its edit of `devcontainer.json`, `up`,
  `login`, the documentation; then the trading devcontainer, by the owner.
- **B4.** The host's web interface and `calu attach` reach a container's sessions live
  (section 10, step 4).
- **B5.** Language servers in a dev container (section 13), after B1 to B3 work.

The owner, 2026-12-03: B4 and B5 belong to the first release; the lead merges each step
after its own review and tests, no pull request is needed; new test containers with the
Haiku key may be created on this machine for these tests. Build each step on a branch,
run every layer it touches, then merge it into `main`.

### C. The release

A `v*` tag builds the wheel and publishes it (`.github/workflows/release.yml`, which needs
a one-time PyPI setup described at its top). Tag only after A6 holds again with B merged,
and after the owner's word.

### After the release

ARC (`notes/arc-design.md`, its section 10); Z9 (`test-plan.md` section Z); the
measurements of the change review's section 11, after which the owner chooses the default
of `honesty.judging`; a name re-exported under another name in other languages
(requirement 60); step 6 of the temporary rules and the owner's report on stopping and
resuming sessions (`notes/backlog.md`); a faster one-shot command.

## Waiting for the owner

- **Choices of Claude's on the branch of "NOW" that the owner has not confirmed one by
  one.** The owner said on 2026-12-05 to plan and implement as Claude would recommend; each
  of these is small to change:
  - A person's `/trust` of the new HEAD stands for a merge and drops the settled entries the
    move created.
  - Attribution rule "4a": when no other agent's command ran in the file's checkout, the
    change is the command's own and is worded "a shell command of yours".
  - Review finding S8: the combined search answer stays "complete" with the language
    server's problem named.
  - S3 stays a documented limit.
  - A move of HEAD made of commits and amends alone creates no settled entries; the reflog
    decides.
  - TypeScript in this repository uses TypeScript 7's own language server (`tsc --lsp`);
    typescript-language-server cannot start with TypeScript 7. The owner left the question
    unanswered.
  - The "not covered" part of the checkers' text on other checkouts is a list with examples
    (`diff`, `cp`, `git -C`, `git merge`, `git log`), where `main` had one sentence. The
    examples add information for the model, so it was not reverted with the one sentence
    that was. The owner may want the single sentence back.
  - `/honesty` in the full-screen client still stores the setting; the pane and VSCode set
    it for the conversation.
- The prose findings in text older than the branch (`notes/prose-review-80691885.md`): a
  separate pass after the push, by the owner's choice.
- The owner's own test of the VSCode work (item 2 of "In flight").
- ARC's wake-up tags (`notes/arc-design.md`, section 13): whether a tag also wakes a member
  whose `wake` is `off`. Ask when ARC is taken up.
- Whether about 117 MB per folder's bridge is acceptable for eight folders.
- Whether the session traces should replace the cover name as they are written.
- The follow-up questions to Q24, Q25 and Q29 in `notes/open-questions.md`; Q23 to Q29
  themselves are answered (requirement 113).
- Whether the PyCharm screenshot stays in the README now that the plugin is called
  unstable there.
- Choices of Claude's the owner has not confirmed: `changes.check_edits` defaults to
  "before"; the decoys' content, the 20 s interval and one switch for the files and the
  rule; side questions (`/btw`) and the user's own words are not renamed to the cover
  name; for ignored files, the write rule is kept and a command that names an unjudged
  one still goes to the command checker; an explicit Detach makes a tab forget its
  session; the close button of a subagent tab is not in the Tab order (Delete closes).
- Choices of Claude's in `notes/rulings-2026-12-01.md` that the owner has not seen one by
  one: every waiting note starts a turn of calu's own, not only a mark; at most three such
  turns in a row; after a person refuses a shell edit, calu tells Claude to undo it and
  does not put the text back itself; an untracked file that is not text is what "compiled
  files" was taken to mean.
