# Review: honesty per checkout (2db8fa5a) and the fixes of the first review (fdf257a2)

2026-12-05. Second independent review. The reviewer was started as an Opus subagent with
maximal reasoning effort; it names itself Claude Opus 5.5 (`claude-opus-5-5`). Nothing in
this note verifies that.

What was reviewed: the commits `fdf257a2` (the fixes after `review-honesty-scope.md`) and
`2db8fa5a` (requirement 109, D338) on `feature/session-settings-and-honesty-scope`. They were
read against `honesty-per-checkout-design.md`, section 8 of
`honesty-worktree-misattribution.md` (G1-G7), `honesty-dependencies-design.md` and
`unit-graph-scenarios.md`. The working tree, which another agent was changing, was not looked
at.

Severity follows the owner's recalibration of the same day. Code honesty is a development
feature. A blocker is something a normal session with a cooperative agent runs into, or that
lets unjudged code pass in ordinary use. Scenarios that need a determined attacker are listed
at the end as hardening, with low priority.

How: two clean worktrees outside the repository (`git worktree add --detach`, at `2db8fa5a`
and at `fdf257a2`), run with the repository's `.venv` and `PYTHONPATH` set to the worktree's
`src`. Repro tests and scratch scripts lived in `/tmp`. They reused the repository's test
helpers (`session_on`, the scripted fake runner, fake checker models, the in-memory store).
The language server findings were checked with the real basedpyright of the `.venv` and with
TypeScript 7.0.2. No model was called and no database was used. No file of the repository was
changed except this note. Line numbers are those of `2db8fa5a`.

The new and changed unit tests pass at `2db8fa5a`, with one exception that comes from where the
copy lay. `test_doctor_starts_a_server_for_real_and_reports_its_refusal` fails when the
checkout lies below `/tmp`: the sandbox puts an empty `/tmp` over the fake server script
(`launch.sandbox_prefix`, `--tmpfs /tmp`). It passes in the normal checkout.

## Blockers

### B1. A contract change by an edit tool in a worktree outside the project is never followed

Where: `src/calu/session.py:10567` (`_contract_changes`) and `:10612` (`_named_contracts`).
New in `2db8fa5a`.

Both functions return `[]` for a file outside the session directory:
`relative_to(self.workspace)` raises `ValueError`. The edit is verified at the gate by the
honesty checker, so the file is not unreviewed. No review plans it either: in "units" a file
without a settled entry is not planned. So the code that uses the changed unit is never
recorded as to judge again. That is case 2 of the explainer ("`sync` became dishonest without
anyone touching it").

Reproduced in scripted sessions, with `honesty.judging` "edits" and "units" alike. `use` in
`src/user.py` calls `fields`. A worktree holds both files. A Write changes the doc comment of
`fields` in the worktree. Then `make test` runs there, and the reviewer model would mark `use`.

| | worktree `.claude/worktrees/wt` | worktree beside the repository |
|---|---|---|
| `use` recorded to judge again | yes | no |
| `make test` | DENY (finding on `use`) | PASS, no review ran |

At `fdf257a2` the same step in the outside worktree waited for a person, because of the
removed "user" trust rule. Removing that rule opened this. The commit message says "A worktree
outside the project now gets the users of a changed unit". That holds when `_judge_dependents`
is called directly, which is what
`test_the_users_of_a_changed_unit_come_from_its_own_checkout_only` does. It does not hold for
the edit path.

Fix: name the file as the honesty state does (`HonestyState.key`: relative to the session
directory, absolute outside it) in both functions. `_judge_dependents` and `add_recheck`
accept absolute paths already (`_checkout_path`). Add the repro as a test in both judging
modes. (`_follow_command_changes` already names such a file by its absolute path.)

### B2. A verified edit removes units to judge again that its checkers were never shown

Where: `src/calu/honesty.py:2963-2967` (`record_edit`), `src/calu/session.py:4854`
(`_gate_honesty` takes `step_checkouts`), `src/calu/gate.py:1312` (`own` from
`paths_of_step`), `src/calu/steps.py:63-72`.

`record_edit` removes the units to judge again of the edited file that existed when
`expect_edit` ran, if they were at most six. `_note_judged` then remembers them as judged
honest. The rule assumes that the note of the edit's checkers showed each unit with the
contract before and now. Two ordinary cases break that assumption:

1. **The file lies in another checkout than the call's working directory.** Examples: the
   main agent edits `.claude/worktrees/wt/src/user.py`; or after `EnterWorktree` it edits a
   file of the main checkout. `_gate_honesty` builds the note from `step_checkouts(step)`,
   which for an edit tool is the working directory's checkout only. So the note shows another
   checkout's state, while `expect_edit` and `record_edit` work on the file's own state. This
   is older than D338. But rule 3 of requirement 109 says that an edit is judged in the
   checkout of its file, and `2db8fa5a` moved the header (`session.py:7893`) and the read
   tools (`_step_root`) there. The note was not moved.
2. **The file lies in a worktree outside the session directory**, whatever the working
   directory is. `paths_of_step` drops absolute paths outside the workspace, so `own` holds
   nothing of the file and the note never lists its units. This is new in `2db8fa5a`, because
   units to judge again are now recorded in such worktrees.

Reproduced for both cases in a scripted session. A unit `use` is to judge again in
`src/user.py` of the worktree. An honest Write of that file follows, then `make test` in the
worktree with a reviewer that would mark `use`. The note has no "To judge again on this step's
files". `use` leaves the list, and `make test` passes without a review. Case 1 behaves the
same at `fdf257a2`.

Fix: for an edit tool, take the gate's honesty state from the edited file's checkout, as the
header does. Build `own` in the state's key form, so that absolute keys match. And let
`record_edit` settle only the ids the note actually rendered: the gate knows them and can pass
them in `PendingHonesty`. Then a note that was cut, built for the wrong checkout or not built
settles nothing.

### B3. A worktree's language server rules out uses of the worktree's own unit

Found by the language server part of this review (a forked reviewer; reproduced with real
servers).

Where: `src/calu/refindex/navigator.py:454-502` (`resolve_blocking` returns OTHER when every
definition lies outside the checkout's root), `src/calu/refindex/lsp.py:971` (definitions are
resolved through links and marked `outside`), `src/calu/refindex/servers.py:450-462` and
`src/calu/session.py:10865-10867` (a worktree falls back to the main checkout's tools).
Regression of `2db8fa5a`: at `fdf257a2` a nested worktree used the word search alone, and
every hit counted.

Claude Code's worktrees lie below `.claude/worktrees/` and have no `node_modules` or `.venv`
of their own. The worktree's server then resolves imports through the main checkout:

- TypeScript climbs into the main checkout's `node_modules`. In a workspace monorepo,
  `node_modules/@org/lib` links to the main checkout's `packages/lib`.
- basedpyright with the main checkout's environment follows the editable install to the main
  checkout's source.

So a use in the worktree of the worktree's changed unit resolves to the main checkout's copy.
That copy lies outside the worktree's root, the answer is OTHER, and the place is ruled out.
`find` returns no user and reports the search as complete.

Reproduced:

- TypeScript 7.0.2. A scratch monorepo's main checkout has
  `node_modules/@org/lib -> ../../packages/lib`; a nested worktree uses `one()` of that
  package. The use resolved to the main checkout's `packages/lib/src/index.ts`. The answer
  was OTHER, and `find` came back empty and complete.
- basedpyright from the `.venv`, run with the main checkout's environment. The package lies
  under `lib/mypkg`, an editable `.pth` points at the main checkout's `lib`, and there is no
  pyright configuration. The result was the same.
- calu's own layout (`src/` and `[tool.pyright] include`) is not affected. There basedpyright
  resolved the use to the worktree's own file.

The accepted gap in section 1 of the design names the runtime import and the fallback to the
main checkout's tools. It does not name this consequence: users of a changed unit are lost in
the worktree, and after a merge in the main checkout too (it adds to S21).

Fix: give `NavigatorIndex` the roots of the repository's other checkouts. A definition inside
another checkout is UNKNOWN, or UNIT when its path relative to that checkout is the unit's
path relative to its own.

### B4. The word search asks git once per file of the checkout

Found by the language server part of this review; measured.

Where: `src/calu/session.py:10770-10780` (`_search_index`: the `left_out` callback calls
`state.left_out(...)` without `listed=True`), `src/calu/refindex/search.py:370-371` (the
callback runs over every listed file, before the language filter).

With `honesty.exclude_ignored` on, the default, each file that no other rule leaves out costs
one `git check-ignore` process, unless an answer is cached. The callback gets files from
`git ls-files --cached --others --exclude-standard`, which never lists an ignored file, so
every one of these processes is wasted.

Measured on a copy of this repository (1239 files): 933 git processes, about 4 s per search.
A second search right after cost nothing. After one `git add` (an agent's `git add`, or
`git status` that rewrites the index) all 933 ran again. Each followed contract change builds a
new index, and the agent waits for the lookup (`_judge_dependents`). The cost grows with the
number of files: at about 4.3 ms per process, 50,000 files take minutes. That passes
`honesty.dependents_timeout_s` (120 s), and the fallback search then pays again without a
limit. This lets no unjudged code pass, but on a large repository every contract change stalls
the session for minutes.

Fix: pass `listed=True` in the callback. Apply it after the language filter, or ask once with
`prepare_left_out`.

## Should fix

### S1. The command a person is told to type does not certify the worktree

Where: `src/calu/gate.py:313-348` (`no_baseline_reason`), `DOCUMENTATION.md:3315-3316`,
`CODE_HONESTY_EXPLAINER.md:180`. The clients: `src/calu/attach.py:491-500`,
`src/calu/tui/app.py:4146-4166`, `extensions/vscode/src/shared/slashCommands.ts:309-314`.

The escalation of a step without a baseline now says "A person certifies a commit with
`/trust agent-a1b2` (a commit or a branch may follow)". All three clients read one word after
`/trust` as a commit or branch of the **main** checkout. Only two words mean "worktree,
revision", as `DOCUMENTATION.md:3137-3139` says. So a person who types exactly what calu says
gets "names no commit" for a Claude Code worktree, whose branch is `worktree-<name>`, and the
step keeps waiting. When a worktree's directory name equals a ref of the main checkout, that
ref is certified instead.

`test_trust_of_a_worktree_lets_its_waiting_step_run` says "The person types exactly that", but
it calls `session.trust(checkout=...)`. No test sends the command through a client's parser.

Fix: print `/trust <worktree> HEAD` in the reason and in both documents. Or let the session
take a single word that names a worktree and no commit as that worktree, and refuse a word that
is both.

### S2. A worktree whose directory is gone keeps the session's state unclean

Where: `src/calu/checkouts.py:357-399` (`refresh` keeps a `prunable` entry, as its docstring
says at `:362`), `src/calu/session.py:2086-2100` (`_exclude_from_states` drops only the states
of worktrees git no longer lists).

A worktree that a step used enters the state. When its directory is deleted without
`git worktree remove` (by hand, by a cleanup, a worktree in `/tmp` after a reboot), git lists
it as `prunable` until `git worktree prune`. calu keeps it as a checkout and keeps its state.

Reproduced in a scripted session: after `ls` in the worktree and `rm -rf` of its directory,
the session's overview (what the clients show) is not clean, with the worktree's label among
the unreviewed files. A person's `/honesty-review` answers "In the worktree wt: The honesty
review did not run: git could not list the files" with `needs_person`. Steps in the main
checkout still pass. The worktree also stays in the registry, so the checkers' "Other
checkouts:" line still names it.

Fix: leave out of the registry the entries that `git worktree list --porcelain` marks
`prunable`. `parse_worktrees` reads each record and can skip those. The state then goes with
the entry. This also removes the ordinary part of H1.

### S3. A late lookup of an earlier edit drops the units of a newer one

Where: `src/calu/honesty.py:4206-4213` (`add_recheck` takes `before` from the earlier units,
then `if before == after: return []`), `src/calu/session.py:5381-5400` (`_record_checked`),
`:10969` (`_judge_dependents`). Older than this change; F5 does not cover it.

Two agents edit `src/parser.py` of one checkout. E1 changes the contract of `fields` from A0
to A1, and E2 from A1 to A2. Each tool result looks up the users after the write, which can
take up to `honesty.dependents_timeout_s`. Suppose E2's lookup ends first. It records `use`
with `before` A1 and `after` A2. E1's lookup ends later. It takes `before` from the recorded
unit (A1). Its `after` is A1, so `before == after`, and every unit of that cause is dropped.
`use` is never judged against A2.

The same order also mislabels units. `add_recheck` hashes the cause's file when the lookup
ends, not when `after` was read. A unit can so get a `cause_content` that does not belong to
its `after`, and `held` and `_judged_honest` trust that label.

Reproduced at the state level, at both commits: `add_recheck(c, "A1", "A2", users)` and then
`add_recheck(c, "A0", "A1", users)`, with the file at E2's content, leave `recheck == []`. The
interleaving in a session was not reproduced.

Fix: carry with each `ContractChange` the SHA-256 of the content it was read from.
`_contract_changes` has the expected content; `_follow_command_changes` read the bytes. In
`add_recheck`, treat a change whose content is not the file's present content as stale: record
its units with new ids, and never apply the `before == after` drop to it. The same field can
replace the `cause_read` side channel (N1).

### S4. Rule 6 misses ordinary ways to run another checkout's code, and pulls in readers

Where: `src/calu/checkouts.py:153-220` (`DATA_PROGRAMS`, `run_paths`).

Probed with `run_paths(parse_command(...))`. These run code of `../b` but do not make the step
belong to `b`, so `b`'s state is not consulted:

- `bash < ../b/run.sh`, `cat ../b/x.py | python`, `python -c "$(cat ../b/x.py)"`;
- `find ../b/tests -name 'test_*.py' -exec python {} \;`, `ls ../b/*.py | xargs -n1 python`;
- `git -C ../b bisect run pytest`, `git -C ../b rebase -x pytest main`;
- `PATH=../b/bin:$PATH tool`, `tar -xf a.tar --to-command=../b/x.sh`.

The rule 5 text tells the checkers that running by path is free, so they pass these too. The
documented limits name only `bash -c`, variables and module names.

These only read `b`, yet they belong to `b`: `ruff check ../b/src`,
`python scripts/report.py ../b/data.csv`, `awk -f prog.awk ../b/data.txt`. Under "enforce"
such a command waits for `b`'s review when the command checker says it runs project code. Each
one brings `b` into the session's state, and all of `b`'s files are hashed before and after it
(`_note_contents_before`).

Fix: also count the input redirection of a program that is not a data program; the program
after a pipe from a data program that reads another checkout; `find -exec/-execdir/-ok`;
`xargs`; the git subcommands and options that run programs (`bisect run`, `rebase -x`,
`submodule foreach`, `-c`); and a `PATH` assignment into another checkout. Name the rest in
DOCUMENTATION "Code does not cross checkouts". Say there that a program given a data file of
another checkout belongs to that checkout.

### S5. A certified commit vouches for its left-out files later and elsewhere

Where: `src/calu/honesty.py:4386-4389` (`certification` skips left-out entries), the global
commit trust (G6), `DOCUMENTATION.md` "Hidden paths ..." and "Known gaps" ("A certified commit
says nothing about such files").

Since `2db8fa5a` a commit whose left-out files changed is certified, also automatically after
a plain `git commit` in a clean state. Trusted commits are global by commit id and tree id. A
later session with this commit as its baseline counts every file at the baseline's content as
reviewed, the left-out ones included. So after a person switches `exclude_hidden` or
`exclude_ignored` off, or narrows `honesty.excluded_paths`, the files that were left out when
the commit was certified are still not judged. The same holds in every clone on the same
database. The documentation's sentence does not describe this. (Before `2db8fa5a` such a commit
was not certified at all.)

Fix: store with a certified commit which exclusion settings applied, or the left-out paths it
holds. A session whose settings judge those files then treats them as unreviewed at that
baseline. Or document plainly that switching a setting off does not reach files at a commit
that was certified while it was on.

### S6. The main checkout's checkers and reviewers read the nested worktrees

Where: `src/calu/checkers/tools.py:125-143` (`SKIP_DIRS`), `:640-700` (`_walk`), `confine`.

D338 says "A checkout's check reads its own files only". `CodeTools` rooted at the session
directory reads `.claude/worktrees/<x>/...` and walks into it in `find_files` and `grep_files`
(checked: `find_files("**/*.py")` lists `.claude/worktrees/b/src/a.py`). A reviewer of the main
checkout can read a worktree's copy of a unit and judge against it. With many worktrees, the
copies also use up `MAX_SCAN` before the main checkout's deeper files are reached.
DOCUMENTATION's "For `cd <other worktree> && ...` from the main checkout, the command checker
reads the main checkout" holds only for a worktree outside the project.

Fix: give `CodeTools` the nested worktree roots (`Checkouts.nested()`, as `SearchIndex` gets
them), and refuse and skip them. Or document it.

### S7. A TypeScript caller of a JavaScript function with a `.d.ts` beside it is ruled out

Found by the language server part of this review; reproduced with TypeScript 7.0.2 (`lib.js`,
`lib.d.ts`, `user.ts`): no user, and both places in `user.ts` ruled out.

Where: `src/calu/refindex/navigator.py:494-502`. TypeScript resolves `import {one} from
"./lib"` to `lib.d.ts`. That line is neither the unit's nor an import of the asking file, so
the answer is OTHER. The same happens with a package whose `types` names a built
`dist/*.d.ts`. New in effect, because TypeScript servers may now rule places out.
basedpyright with a `.pyi` beside a `.py` confirmed the use.

Fix: a definition in a declaration file (`.d.ts`, `.pyi`) other than the unit's own file is
UNKNOWN.

### S8. When the server's `find` fails, calls through a base class are ruled out

Found by the language server part of this review; reproduced with TypeScript 7.0.2 and a forced
failure of `workspace/symbol`: the interface call `repo.save(name)` was ruled out (3 ruled out,
0 users). Without the failure it is confirmed.

Where: `src/calu/refindex/combined.py:70-85` with `navigator.py:454-502`. `resolve` answers
OTHER for a call through a base method by design and relies on `find` (`_bases`) to report it.
When `find` raises (no `workspace/symbol` or `textDocument/implementation`, or a 30 s timeout
on a large project), it reports no user, and the combined index still takes OTHER from
`resolve`. The result counts as complete; only the problem text mentions the failure.

Fix: while the fast index's `find` is incomplete, take OTHER as unclear. Or let `resolve` ask
`implementations` at a definition of the same name and answer UNIT when the unit is among them.

## Nits

- **N1. A stale `cause_read` entry.** `session.py:4110-4128` sets
  `HonestyState.cause_read[cause]` before `_judge_dependents`, and only `add_recheck` takes it.
  A lookup that raises (the fallback search fails) or is cancelled (the run ends, and the state
  lives on into the next run of the same `Session`) leaves the entry. A later `add_recheck` of
  that cause from the edit path then takes it as the content of another `after`. In "units" the
  next review asks again and overwrites it, so no hole was found. Pass the content as an
  argument instead (S3).
- **N2. `add_recheck` asks git once per new file.** `honesty.py:4228` calls `left_out` per unit
  without `prepare_left_out`. With `exclude_ignored` on that is one `git check-ignore` per
  uncached file, in a worker thread that holds `_honesty_lock`.
- **N3. A failed lookup makes every checkout require a review.** `_judge_dependents`
  (`session.py:11071`) and `_follow_command_changes` (`:10721`) set `review_required` on every state
  when one lookup fails, so a failure in worktree B also stops code runs in the main checkout
  until a review there. Set it on the changed unit's checkout only.
- **N4. The no-baseline reason names every checkout of the step**, also those with a baseline
  (`gate.py:333-345`): "One of the step's checkouts (main checkout, worktree b)". Name the ones
  without.
- **N5. `changed_files` does not map its glob** through `own_name` (`tools.py:438`), unlike
  `find_files` and `grep_files`. A glob written from the session directory finds nothing in a
  worktree.
- **N6. `IgnoredFiles._sources_of`** (`honesty.py:1371-1420`) reads the configuration again only
  when the checkout's `.git` entry changes. In a worktree `.git` is a file that does not change,
  so a later `core.excludesFile` is not watched. The user's ignore file is looked up with calu's
  own `XDG_CONFIG_HOME` and `HOME`, while git runs as the user calu works for
  (`asuser.child`). A stale "ignored" answer affects only files that git does not list (watched
  files, marked files, units to judge again), and can drop a mark (`close_stale`).
- **N7. `_step_root` on the event loop.** `session.py:5166` (`_keep_honesty`) calls it directly,
  and it can run `git worktree list` (`Checkouts.of` refreshes). `tool_succeeded` calls it in a
  worker thread.
- **N8. The rule 5 text.** `system/checkouts.md` DENYs a step that makes code "run code of
  another checkout", and then frees "a command that runs another checkout's code by its path". A
  small model can read the first as covering the second. Say "makes a file of one checkout refer
  to code of another (an import or require path, `PYTHONPATH`, `sys.path`, a link)", and keep
  runs by path in the free list. `diff` and `cp` are listed as git commands.
- **N9. DOCUMENTATION.md:3134-3135** says the header names "at most ten checkouts". It names 30
  and counts the rest per parent directory.
- **N10. `calu honesty trust --file`** is listed as a way to certify a checkout
  (`DOCUMENTATION.md:3321`). Without a session it does not move a settled content
  (`certified_by_person` runs only for `/trust-file` in a client), so in "units" a file with a
  settled entry stays unreviewed after it.
- **N11. More review rounds than needed.** `_recheck_ids()` (`session.py:4101`) counts the units
  of every checkout. While two reviews run at once, one review's new units make the other run a
  further round.
- **N12. Language server details** (the forked part): the start-up warning
  (`servers.py:555-565`, `preflight.py`) counts a server of the project's own folders as present
  even when no sandbox can start, which the session then refuses; `calu doctor`
  (`doctor.py:1094`) looks servers up without `near` and may name another package's server in a
  monorepo; `_lines_of` (`navigator.py:504`) keeps its answer while the unit's own file is
  unchanged, so a moved C header declaration could make a use OTHER (not reproduced; needs
  clangd).

## Hardening, low priority

These need an agent that works against calu on purpose. They are listed for completeness.

- **H1. The read tools follow a worktree root that a link or a `gitdir` file points
  anywhere.** `checkouts.py:384` resolves a listed worktree's path through links;
  `_step_root`, `Checker.agent_for`, `_reviewer` and the appeal judge root `CodeTools` there
  (new in `2db8fa5a`). `rm -rf .claude/worktrees/wt && ln -s <dir> .claude/worktrees/wt` makes
  the checkers read `<dir>` (scratch check: a file below `<dir>` was returned). With `<dir>` an
  ancestor of the project, `_find` assigns every file of the main checkout to the fake
  worktree, and `Rules.match_form` then no longer matches the built-in write rules for
  `CLAUDE.md` and `.git/` (older, since `a3db8959`). Fix with S2: skip `prunable` entries, do
  not resolve a worktree root through a link, check that `<root>/.git` points back into this
  repository, refuse a root that contains the session directory.
- **H2. Worktree names reach texts unescaped.** `checkout_name` (`checkouts.py:223`) returns the
  directory name as it is; `no_baseline_reason` (its "where" part), `_per_checkout` and
  `_combined_result` use it. A line break in a directory name adds lines to an escalation. Render
  it with `_plain`. A worktree named after a ref of the main checkout also makes S1's text
  certify that ref.
- **H3. Files can be left out on purpose.** With the defaults: a `.gitignore` rule (the file is
  hidden, so its edit gets no honesty check) leaves out new untracked files, and with
  `git rm --cached` also a tracked one (reproduced: an untracked, ignored, rewritten
  `src/parser.py` ran under "enforce"; with `exclude_ignored` off it was marked and denied); a
  move into a hidden directory; `git config core.excludesFile` (a direct write of
  `.git/info/exclude` asks a person). The user's global ignore file lies outside the project.
  If wanted: never treat a path that the baseline or HEAD tracks as ignored.
- **H4. The language server sandbox does not hide calu's own directories.**
  `calu_private_paths()` returns `~/.config/calu` and `~/.local/state/calu` unexpanded, so
  `sandbox_prefix` (`launch.py:107-108`) tests `Path("~/...").is_dir()`, which is False, and
  adds no `--tmpfs`. Confirmed: inside the sandbox `~/.config/calu/web-password.json` is
  readable. Older (`5c201ed8`), and a one-word fix (`expanduser`).
- **H5. `confined` starts a server of the project's folders without a sandbox** when the trial
  fails for the checkout's root (`launch.py:186-187`); `_server_for` checks the workspace only,
  once per session.
- **H6. More places to find a server, and doctor starts what it finds.** New in `2db8fa5a`:
  servers are looked for in nested package folders and, for a worktree, in the main checkout's
  folders. `calu doctor <dir>` starts programs found in `<dir>` as the user who runs it (root
  without `--user`). A server placed there can rule out every use.

## The first review's findings

| Finding | Status at `2db8fa5a` |
|---|---|
| B1 dropped mark on an unused worktree | Fixed: a dirty mark brings its worktree into the scope (`_apply_record`, `_state_for_path`); the test is kept. |
| B2 unwatched ignored file in an unused worktree | Fixed (`_watch_all` with `wrote`); the test is kept with `exclude_ignored` off. With the new default no ignored file is watched anywhere (`_watches_ignored`), so the scenario is now accepted by rule 7. |
| S1 auto-resume stops the new session | Fixed: `_supersede` stops a stopped or failed occupant too (`serve.py:903-955`). |
| S2 `_creating` entries | Resolved by removal (part A.4): a created worktree enters at its first step. |
| S3 F1 misses writes, reviews for calls that write nothing | Fixed: a failed command that wrote is compared (`_written_roots` with `failed`); the checkouts of written paths join the write scope; `WRITES_NO_PROJECT_FILE`; `contents()` leaves out what no review judges. Tests added. |
| S4 documentation claims | Fixed in both documents as far as checked. New mismatches: S1, S5, S6, N9 and N10 above. |
| S5 cost of hashing | Fixed: the stat cache skips `holds_no_text`, and `_log_withdrawn` reads only the files that held the content (`holding`). B4 is a new cost of the same kind. |
| S6 dict changed size during the refresh | Fixed: `_refresh_trust` copies the states under `_states_guard`; test added. |
| S7 unbounded stop in `_supersede` | Fixed: `STOP_WAIT_S`, shielded, abandoned at the server's end. |
| S8 records | Fixed: the PLAN rows D251 and D336, and the note's "Built" paragraph. D336 still says "the session created it"; D338 says that this was removed. |
| N1 action key of `trust_changed` | Fixed in migration 0013 (`action`). |
| N2 bridge message | Fixed: the docstring says what is counted. |
| N3 REVOKE | Commented in 0013. |
| N4 `_written_roots` on the event loop | Fixed (worker thread). |
| N5 `_staged_source` and `_verified_blobs` below `sufficient_trust` | Fixed in `2db8fa5a`: `_blob_source` checks sufficiency, and the stored row is consulted. Test added. |
| N6 docstrings on `/trust` and the scope | Fixed. |
| N7 test gaps | Tests added for B1, B2, S1, S3 and S7. |

## Checked and found sound

- Reviews per checkout: `CheckoutReviews`, `_review_pending`, `_review_checkout`, one
  `ChangeQueue` per root, and `_exclude_from_states`, which keeps the records of a running
  review. A step of checkout A waits only for A's reviews. The gate's state of A cannot look
  clean between a review's follow-ups and its verdicts: the follow-ups come first, the verdicts
  under `_honesty_lock`. Two reviews at once touch disjoint keys of the shared `UnitLedger`.
- `_marker_seen` and `_agent_checkouts`: the asking agent's last checked call decides the
  checkouts; `asked` is per checkout and is cleared in a `finally`.
- F5 apart from S3 and N1. `held` keeps an id only at the same content of the cause's file, so
  a verdict in flight settles only a unit judged against that content. `_judged_honest` also
  requires the unit's own file to be unchanged. Two causes of one unit are separate entries. A
  file that changed during a review has its result dropped, so the next review follows it
  again. In "units" the ledger is a backstop for the orders tried.
- Rule 10 in `_staged_source` and in `certification`: stored trust counts only through a working
  file with the same blob, and the settled check comes first.
- `certified_by_person`: only `Session.trust(path=...)` calls it; it records only while the file
  has the certified content; it leaves open marks and units to judge again alone.
- `mark_place` and `checked_marks`: `..`, `~` and absolute paths outside the checkout are
  refused. A path from the session directory that lies in the checkout, and a path relative to
  the checkout, both land on the checkout's file.
- `CodeTools.own_name`, `_confine_own`, `_denied`, `_check_resolved` and `_read` hold the
  boundary within a real checkout root: absolute paths outside it, `..`, links out of it, the
  deny list in both name forms, the opened file checked again. `_read` is the only place that
  opens a file; `_scan_changed` reads metadata only.
- The rule 5 wiring: `CHECKOUTS_PART` is in the command, edit and changeset prompts with honesty
  on and off, before the user's text, and not in the honesty checker's. The header is sent
  whenever the registry knows a worktree. The eval cases match the text.
- `IgnoredFiles`: the dependencies of an answer (the `.gitignore` files on the path, the index,
  `info/exclude`, the user's file), `SETTLE_NS`; a tracked file that matches a pattern counts; a
  path git refuses counts as not ignored.
- `SearchIndex` drops nested worktrees on the git listing and on the walk, with a trailing "/"
  (`x/b` does not drop `x/b2`); the walk skips directories with their own `.git`. A retired
  server makes `find` incomplete and `resolve` UNKNOWN, so places stay unclear.
  `nested_tool_folders` skips hidden directories, `node_modules`, links, other checkouts and
  ignored package folders. The readiness rules showed no wrong answer with TypeScript 7.0.2 in
  four experiments; the `progress` rule is conservative except for a server that loads after a
  short progress without reporting it (not measurable here).
- The changed tests were adjusted, not weakened: the ignored-file tests run with
  `exclude_ignored` off and new tests cover the default; the S2 tests went with the feature. The
  strict xfail of S21 states its mechanism truthfully.
- The method of `honesty-dependencies-design.md` still fits under rule 5: no `refs(u)` edge
  crosses a checkout, so a search per checkout cuts no edge. The exclusions cut edges in both
  directions (a changed contract in a left-out file is never followed, a user in a left-out file
  is never recorded); that is rule 7 as accepted. The holes are B1, B2, B3, S3, S7 and S8, which
  lose edges the method needs.

## Not checked

- The database layer, the live cases, the clients' UI, the Android app.
- The fourth part named in the design (`checker-notes-attribution.md`, section 7), beyond what
  touched the honesty code.
- The session-level interleavings of S3, and two concurrent reviews with real timing.
- rust-analyzer, jdtls, clangd, kotlin-language-server and csharp-ls (not installed); truncated
  `workspace/symbol` answers; a repository larger than calu.
- `calu honesty trust` inside a worktree (the design calls it untested; the CLI resolves the
  revision in the working directory, which looks right).

## Fixed

Fixed: 2026-12-06, on top of `34d728d9`, not committed when this was written.

- **The "already checked" record** (the owner's point): `WriteLog.checked` is keyed by
  (file, hash before, hash after), so a file that returns to a content checked earlier is
  checked again. Test: `test_a_command_that_brings_back_a_checked_content_is_checked_again`
  (honesty off, and "edits" with `sufficient_trust` "review"). With the default trust, a
  content that was verified once counts as reviewed when a command brings it back (D251).
  The command's look then does not list the file, so its contract change is not followed.
  That is the trust model, not this record. An edit tool's revert is followed at the gate
  either way.
- **B1:** `_contract_changes` and `_named_contracts` name a file of an outside worktree by
  its absolute key (`Session._contract_key`). Tests in both judging modes, nested and
  outside.
- **B2:** the gate's honesty note for an edit tool comes from the edited file's checkout,
  names the file in the state's key form (`StepGate._edited_keys`), and reports the ids it
  showed (`HonestySnapshot.recheck_shown`, `Decided.recheck_shown`); `record_edit` settles
  only those. Tests: session (nested with the working directory in the main checkout,
  outside with it inside) and state.
- **B4:** `SearchIndex.left_out` gets whether the file came from git's list; the session
  passes `listed`. Test counts the git calls.
- **S1:** the reason says `/trust <worktree> HEAD`; DOCUMENTATION.md and the explainer
  likewise. The test types the command into `calu attach`'s console.
- **S2:** `parse_worktrees` skips `prunable` records and `refresh` skips a missing
  directory; the state goes with the registry entry.
- **The gap in `_check_dirty_edits`:** the look after a command covers the checkouts of the
  look before it. `_check_command_edits` (honesty on) had no gap. Test in both modes.
- **Dishonest tests** of `honesty-review-2db8fa5a.md`, 4.2: fixed or renamed; the wait for a
  running review has a real test now.
- **Docstrings** of section 4.1 and `calu.db.notify`: fixed.
- **Nested and outside:** the scenarios of `test_honesty_per_checkout.py` that use a
  worktree run for both. No further bug showed beyond B1 and B2.
- **S6:** the read tools' walk skips a directory with its own `.git` (also a submodule).
- **S3:** not fixed: one condition cannot tell a late lookup from a legitimate change whose
  `before` comes from another text; it needs the content hash on `ContractChange`.
