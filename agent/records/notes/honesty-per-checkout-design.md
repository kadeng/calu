# Honesty per checkout: the rules of 2026-12-05 and what they change

The owner's decisions of 2026-12-05 (requirement 109), after the diagnosis in
`honesty-worktree-misattribution.md` and the review in `review-honesty-scope.md`. This note is
the brief for the work. It builds on commit `fdf257a2` of the branch
`feature/session-settings-and-honesty-scope`.

## 1. The rules

1. **A checkout is the unit of honesty.** The main checkout and each git worktree have their
   own state. One can be dirty while another is clean.
2. **A command and a commit need the checkout they belong to clean.** Which agent runs them
   does not matter. Steps in other checkouts are not held back, also not by a review that
   runs for another checkout.
3. **Edits are never held back.** One agent may edit in several checkouts. An edit is judged in
   the checkout of its file and makes only that checkout dirty.
4. **A checkout's check never looks beyond the checkout.** The search for the code that uses a
   changed unit reads the checkout's own files only. A worktree nested in a checkout is not
   part of it.
5. **Code does not cross checkouts.** A step that makes code of one checkout import, load or
   run code of another is denied: an import or require path, `PYTHONPATH`, `sys.path`, a
   symbolic link. This holds for edits and for commands, also while honesty is off.
   Reading, comparing, copying and git commands across checkouts stay free.
6. **A command that runs another checkout's code by path belongs to that checkout too.**
   `pytest .claude/worktrees/b/tests` from the main checkout needs `b` clean. It is not denied.
7. **Left out of honesty checking by default, each by a setting:** files in hidden paths (any
   path part that starts with a dot, counted from the checkout's root) and files git ignores.
   They join `honesty.excluded_extensions` and `honesty.excluded_paths`.
8. **Language servers are used where installed, per checkout:** TypeScript and JavaScript,
   Python, Rust, Kotlin, Java, C#, C and C++.
9. **A place the search cannot settle is a use to be judged.** The review of that unit clears
   it when it is not real. The judge's answers stay cached in memory only.
10. **A staged content counts through stored trust only if it equals the working file's
    content** (tightens F8.4; the review's method section and nit N5).

The owner accepted what rule 7 costs: code in hidden directories (`.github/workflows`, git
hooks, `.claude` skills) and ignored files are not judged by default. Honesty becomes less a
security feature and more a development feature.

Known gap, accepted: a worktree without its own virtual environment runs with the main
checkout's interpreter, which imports the main checkout's code through an editable install.
calu does not detect this. A worktree's language server falls back to the main checkout's
installed tools.

Deferred: one honesty state per checkout in the clients (a protocol change). The clients keep
the combined view.

## 2. What the scan found (2026-12-05)

Against today's code:

- **Breaks rule 2.** `_gate_honesty` sets `review_due` for any step while any review runs
  (`_changes.busy`, `_review_running`, `_marker_running`). One review runs at a time for the
  whole session (`_review_run`), and `_review_failed` with its retry pause and `_last_review`
  are shared. All of these go per checkout root.
- **Bug.** After `cd wt && git commit` the certification uses `step_checkouts(step)[0]`, the
  main checkout, so the wrong HEAD is compared.
- **Bug.** A worktree outside the project gets no users of a changed unit: the search runs in
  the main checkout and a filter drops every hit.

## 3. The work, in three parts

### Part A: the session and the state

1. Reviews per checkout: the flags, the one-at-a-time rule, the failure pause and the last
   review are kept per checkout root. Reviews of different checkouts may run at the same time.
   A step waits only for a review of its own checkouts.
2. The two bugs of section 2.
3. Rule 6: a command that names a path in another checkout as what it runs belongs to that
   checkout too.
4. Remove the tracking of created worktrees (`Creating`, `_creating`, `_adopt_created`,
   `_creation_runs`, `creates_worktree`, `added_worktree`). A worktree enters the state at the
   first step that runs there, or by a write or a finding (the fixes of B1 and B2 stay).
   `asks_for_worktree` stays.
5. Remove the special rules for a worktree outside the project (`_trust_needed`,
   `needs_person` for `outside`, the skips). Root the checkers' read tools and the honesty
   reviewer at the step's checkout; allow marks relative to the checkout.
6. `#do-honesty-review` reviews the asking agent's checkout.
7. F5: a unit that was judged leaves the list. `add_recheck` keeps the unit and its id when
   the same cause names it again, and a unit judged honest against the present contract is not
   recorded again.
8. Rule 10 in `_staged_source`.

### Part B: the reference index and language servers

1. One index per checkout: `_dependents_index(checkout)`, with the search, the language
   server and the judge rooted at the checkout. Navigators are keyed by (root, language).
2. Remove the word-search-only path for nested worktrees and the filter after the search.
3. `SearchIndex` leaves out nested worktrees, and what rule 7 leaves out.
4. Server lookup: also in nested package folders of the checkout (`extensions/vscode/
   node_modules/.bin`), and for a worktree in the main checkout's tool folders.
5. Readiness for servers without a known log line, so that they can dismiss a place: the
   seven languages of rule 8. Per server where a signal is known, else the end of the server's
   progress reports, else a bounded wait. A server that is not ready dismisses nothing, as
   today.
6. `calu doctor` and the start-up warnings name each language the project has files of and no
   server for.
7. A TypeScript language server as a development dependency of `extensions/vscode`.

### Part C: the rules for checkers and the exclusions

1. Rule 5 as a DENY in the checkers' general instructions for commands, edits and changesets,
   no longer in the honesty-only part. The header that names the other checkouts is sent
   whenever there are any.
2. Rule 7: the settings `honesty.exclude_hidden` and `honesty.exclude_ignored`, both on by
   default, applied where `honesty.excluded_paths` is (`ExcludedFiles`). With
   `exclude_ignored` on, the watching of ignored files a command writes or runs is off.
3. `docs/CONFIGURATION.md` regenerated.

## 4. Tests every part needs

Scripted scenarios, in the style of `tests/unit/test_unit_review_sound.py` and
`tests/unit/test_honesty_scope.py`:

- a dirty worktree holds only its own steps; a review of worktree B does not delay a command in
  the main checkout; two reviews of two checkouts run at the same time;
- a commit in a worktree is certified against that worktree's HEAD;
- a changed unit in a worktree, inside or outside the project, gets its users from that
  worktree only, and the same name in another checkout is not a user;
- a command that runs a path of another checkout needs that checkout clean;
- a unit to judge again that was judged honest leaves the list, also when its cause is named
  again in the same or the next round; the gate then passes;
- hidden and ignored files: left out by default, judged with the setting off;
- a staged content verified elsewhere with a different working file is not accepted;
- after a merge of a worktree into the main checkout, a caller that only the main checkout has
  is judged again for a contract the worktree changed (expected to hold through the settled
  contents in "units" mode; this test proves or refutes it);
- a TypeScript project with its server: a non-exported function, a private method and a name
  in a string or a comment are not users.

No existing scenario test is weakened. A changed test is named with its reason.

## 5. Built, and the owner's decisions on what the build found (2026-12-05)

Parts A, B and C are built. What each changed is in its commit message and in PLAN D338.

Decided by the owner on the builders' findings:

- **Worktrees outside the project** lose their special rule ("Remove it, remember to create
  ways to certify them to unblock subagents."). Any checkout is certified with
  `/trust <worktree>`, `/trust-file PATH` (relative to the worktree, to the session directory,
  or absolute) or `calu honesty trust` inside it. The text for a waiting step names the
  worktree and the command.
- **A commit that holds left-out files is certified.** The left-out files are not looked at.
  A certified commit says nothing about its hidden, ignored and excluded files.
- **A person's `/trust-file` settles the file** in "units" mode: the code that uses the file is
  not judged again because of it.
- **All seven language servers may rule a place out**, also those whose readiness rule is not
  measured on a real server: "if something does not work, that will be found during beta
  testing. Without enabling them, we won't find out." Measured: basedpyright, TypeScript 7's
  `tsc --lsp`, and typescript-language-server in a scratch project. From documentation only:
  rust-analyzer, jdtls. A general rule, not measured: clangd, kotlin-language-server,
  csharp-ls.
- **TypeScript in this repository** uses TypeScript 7's own server. typescript-language-server
  cannot start with TypeScript 7 (no `tsserver.js`) and is not a dependency here. The owner
  left this question unanswered; it is built as the builder recommended.
- **The merge gap** (scenario S21 of `unit-graph-scenarios.md`): a known gap for now. "Do
  this, but do it last, once everything else works and is pushed."
- **Subagent edits and checker notes**: `checker-notes-attribution.md`, section 7. Built after
  Parts A to C as a fourth part.

## 6. After the second review (2026-12-05)

The second Opus review is `review-honesty-per-checkout.md`; a Sonnet honesty review in two
passes is `honesty-review-2db8fa5a.md`.

The owner's measure for the findings: "The honesty review and checkers do not need to cover
every single edge case, but they need not have any needless bugs or weaknesses that can be
easily fixed." And on the security findings: they are "defense against a determined attacker
who first needs to breach three lines of defence (auto mode classifier, checker agent, edit
checks)". Such findings are hardening with low priority, not blockers.

To fix, because a normal session meets them and the fix is cheap: B1, B2, B3, B4, S1, S2, S7,
S8, the gap in `_check_dirty_edits`, the tests that claim more than they check. This list is
the plan; the commit that fixes them says what was done.

- **S1:** the text for a waiting step and the documentation say `/trust <worktree> HEAD`. All
  clients read one word as a revision of the main checkout.
- **B3, S7, S8:** when in doubt a place stays a use to be judged. A definition outside the
  index's checkout, a declaration file and a failed lookup rule nothing out.
- **B1 and B2 share a cause.** A file of a worktree outside the project has an absolute path.
  Several places assume a path relative to the session directory. The review found two such
  places, and there may be more. So the main scenarios run twice: for a nested worktree and
  for an outside one. That is meant to catch the class, including places nobody found yet.

Decided by the owner:

- **S4 (rule 6 misses run forms) is closed by the command checker, not by more parsing.** "These
  can be prevented with the command checker and denied with a request for reformulation, no?
  Doesn't an LLM parse the command? Do we assume we have an exhaustive way to parse commands?
  ( I don't think so )." The rule in `system/checkouts.md`: a command that runs another
  checkout's code while "Checkout:" does not name that checkout is denied, with the request to
  rewrite it with `cd` or with the path named directly.
- **The merge gap (S21) is fixed in this work**, after the session and state fixes: "The merge
  gap should be addressed, do it when you think it makes most sense, I revoke my order to do
  it last."

**The merge gap as built** (`HonestyState.settle_moved`, `Session._settle_moves`,
`calu.honesty.commits_only`). When the HEAD of a checkout moves, each file that differs
between the old and the new HEAD gets its content at the old HEAD as settled content. With
"units" the next review then asks the contract question for those files, and the code of that
checkout that uses a changed contract is judged again. A move made of commits and amends
alone creates nothing, certified or not: a commit changes no working file. The checkout's
reflog decides that; when it cannot be read, the move counts. A person's `/trust` of the new
HEAD drops the entries of the move.

Its limits:

- "edits" has no settled contents. The gap stays there (E3 of `units-review-soundness.md`).
- A file that a move deletes gets no entry. Code that still uses it is not judged again
  because of the deletion.
- A move that changed more files than one review reads waits for a person.

Tests changed for it: `test_after_a_merge_a_caller_only_the_main_checkout_has_is_judged_again`
lost its strict xfail for "units".
`test_a_repeated_marker_with_nothing_done_in_between_starts_no_second_review` waits for its
conditions, no longer for fixed times; its assertions are unchanged.

Limits, documented and not fixed:

- **S5:** a commit that holds left-out files is certified, and commit trust is global. Those
  files count as reviewed also after the exclusion settings are switched off. A fix would
  store, per certified commit, which files were left out.
- **S3** (two agents edit one unit of one file, with a late lookup) and **S6** (the main
  checkout's checkers walk nested worktrees): fixed only if the fix is one condition.
- The hardening items of the review: backlog.

Corrected against section 2: `cd wt && git commit` is never certified, because only a plain
`git commit` is. The "wrong HEAD" bug of the scan does not occur in that form.

Limits the builders named:

- Rule 6 does not see a path inside `bash -c "..."`, in a variable, or a module name
  (`python -m b.tests`).
- A command checker is rooted at the working directory's checkout. For
  `cd <other worktree> && ...` from the main checkout it cannot read the other worktree's
  files; the honesty review of that worktree can.
- The honesty graph is still built over the main checkout. A worktree's units get no
  neighbours from their own checkout in the view.
- `calu honesty trust` inside a worktree is not tested. (Tested since 2026-12-06:
  `test_trust_inside_a_worktree_certifies_that_worktrees_head` in `tests/db/test_trust.py`.)

## 7. After the test run of 2026-12-06

Found by the scripted gaps of `agent/ui-test/scenarios/11-scripted-gaps.md` and fixed:

- A worktree removed while its review runs gets no state again. The review ends for a
  checkout git no longer lists (`Session._listed_state`, `_gone_review`).
- A file a person saved in the attached editor during a command is nobody's change (rule 3a
  of `calu.write_log.attribute`). `checker-notes-attribution.md`, section 7, has the rule.
- The escalation without a baseline offers no `/trust` command for a worktree whose path
  holds whitespace. No client can read such a command.

The owner's decision of 2026-12-06: with `honesty.mode` "off" the session keeps an honesty
state for each worktree it touched ("Keep them"). The states are the session's honesty
scope. When honesty is switched on for the conversation in mid-run, the worktrees touched
before are in scope at once. The test is
`test_with_honesty_off_the_session_keeps_a_state_for_an_outside_worktree_it_used`.
