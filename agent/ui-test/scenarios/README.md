# Test scenarios for the branch `feature/session-settings-and-honesty-scope`

Written on 2026-12-06 for step 6 of `agent/records/HANDOFF.md`, section "NOW": the
extensive test run after the push. An executor needs this folder and the repository. It
needs nothing from the conversation in which the folder was written.

**State of this folder:** the scenarios were written from the code, the notes and the
existing scripts. Command names and flags were checked against `src/calu/cli.py` and
`DOCUMENTATION.md`. The live helpers and the fixtures in `00-common.md` are still unrun.
Points the author could not confirm are marked "to confirm by the executor" in the
scenario and listed at the end of this file.

The "UI scripted" scenarios were run on 2026-12-06, with the results in
`agent/ui-test/results-ui-scripted.md`. The scripted gaps of file 11 are tests now, with
results in `agent/ui-test/results-scripted-gaps.md`.

The scenario texts carry that run's corrections. Where the product differed from a
scenario and the results file lists a defect (D1 to D8), the expectation stays and a line
"Known from the run of 2026-12-06" names the defect.

## Safety rules for every executor

Taken from `.claude/skills/ui-testing-with-cua/SKILL.md` and `agent/records/HANDOFF.md`.

**Models**

- Claude Haiku only: for Claude Code, for every checker, for the reviewer, for the appeal
  judge. Run the Haiku check of `00-common.md`, section 2, before the first live scenario.
- `honesty.appeal_model` is empty by default. Empty means Claude Opus. The Haiku check
  sets it.
- Short prompts. Every live step costs money. Run the real backend only for scenarios of
  the kinds "live" and "UI live".
- In the UI, never choose a model other than `haiku` or `default` on the real backend.

**The API key**

- Never print it, log it, screenshot it or commit it. Never put it, or a part of it, on a
  command line.
- It reaches the desktop only through `uitest/setup-real.sh`, from a mode-600 file in the
  share. The lead puts the file there.
- Check for leaks with scripts that print counts only
  (`scripts/manual/worktrees_leakcheck.py` is the model).
- Before a screenshot, make sure no terminal on the screen shows an environment or a
  settings file.
- `setup-real.sh --remove-key` deletes the key files. The lead decides when.

**Off limits**

- The containers `calu-db-postgres-1` (the owner's database) and `calu-dev-caludb-1` (the
  test suite's server).
- The containers `calu-uitest` and `calu-uitest-2`. They serve other checkouts.
- `~/.config/calu`, `/etc/calu`, `/var/lib/calu` on the host.
- `sudo` on the host. Inside the desktop container it is fine.
- Any Docker command without `CALU_UITEST_NAME` set to this run's desktop.

**In the desktop**

- No sign-ins and no agreements. Dismiss "Sign in", Copilot, marketing and tips. A licence
  or agreement dialog is the owner's: screenshot it, say what it asks, stop that step.
- One driver per desktop. Two agents that click at the same time corrupt each other's
  input. Shell lines that do not touch the screen are safe beside a driver.
- Take a screenshot before every click and read the coordinates from it.
- Do not publish ports beyond 127.0.0.1. Do not start a container privileged.

**The desktop for this run**

```bash
export CALU_UITEST_NAME=calu-uitest-3 CALU_UITEST_PORT=56213
```

Give `uitest/run.sh`, `uitest/desktop.py` and `uitest/stop.sh` these two variables. The
share is `~/.cache/calu-uitest-3/share`. HANDOFF says what is not done there yet:
`setup-demo.sh`, VSCode's first-start dialogs, the key.

**Other rules**

- Never write the cover name in a file, a command or a record. Write "the cover name" and
  "the decoy folder". Never touch or list a decoy folder.
- Do not reword instructions to the checker models. A model miss is a finding to report.
- Database tests: `scripts/db-tests.sh`, never two at once.

## How this folder relates to the test plan

`agent/records/notes/test-plan.md` is the record of every run. This folder holds the
scripts for one run. Results do not go into this folder.

- Record each scenario in the test plan with its id from here and one of the verdicts of
  `00-common.md`, section 6.
- The live cases AO1 to AO19 are in section AO of the test plan. Write each AO result into
  its row there, with the scenario id.
- Put scenarios without an AO number into a new section of the test plan.
- Say for each case what was exercised and what was only looked at.
- Evidence goes below `~/.cache/calu-uitest-3/share/`. Copy the few screenshots worth
  showing to `agent/records/notes/screenshots/`.

| AO case | Scenario | AO case | Scenario |
|---|---|---|---|
| AO1 | PC1 | AO11 | OS4 |
| AO2 | PC2 | AO12 | CS4 |
| AO3 | SM1 | AO13 | AT3 |
| AO4 | PC11 | AO14 | AT1 |
| AO5 | OS1 | AO15 | AT2 |
| AO6 | OS2 | AO16 | CX3, CX4 |
| AO7 | OS3 | AO17 | CM3 |
| AO8 | PC12 | AO18 | PC6, PC7 |
| AO9 | CS1, SG6 | AO19 | none: its language-server stage was removed (D344) |
| AO10 | CS2, CS3 | | |

## Files

| File | Area |
|---|---|
| `00-common.md` | setup of both backends, the Haiku check, helpers, fixtures, what to look at, verdicts, clean-up |
| `01-smoke.md` | the ordinary path |
| `02-conversation-settings.md` | settings a conversation holds itself |
| `03-honesty-per-checkout.md` | honesty per checkout, worktrees |
| `04-crossing-checkouts.md` | the deny rule and the reformulation rule |
| `05-contract-changes-and-merges.md` | callers of a changed unit, merges, pulls |
| `06-exclusions.md` | hidden and ignored files |
| `07-codalu.md` | codalu: outlines, enforce mode, `calu doctor` |
| `08-attribution.md` | whose change a checker's note is about |
| `09-one-session-per-directory.md` | one session per directory in `calu serve` |
| `10-regressions.md` | five bugs fixed on 2026-12-06 |
| `11-scripted-gaps.md` | scripted scenarios, written before they were tests; tests since 2026-12-06 (`agent/ui-test/results-scripted-gaps.md`) |
| `12-codalu-mode-switch.md` | the four values of `honesty.codalu.mode` in the VSCode settings dialog and the web settings form (2026-12-18) |
| `13-after-the-sweep.md` | failed commands, searches, subagents of our own agent, and what the sweep changed in the clients (2026-12-23) |
| `14-stabilization.md` | off the happy path: each client, faults, maintenance tasks on popular repositories, Neon (2026-12-23) |
| `15-release-check.md` | installation, upgrade, containers, the new languages, the main flows (2026-12-26) |
| `16-full-round.md` | every client with and without code honesty, speed and load, usability (2026-12-27) |

## Order of a run

1. The scripted layers first: unit, database, browser, the extension's tests. HANDOFF,
   step 3, names the commands.
2. The UI scenarios on the scripted backend: SM9, CS1, CS2, OS4, then the P2 ones.
3. Start the real backend and run the Haiku check.
4. SM1 first. It shows that the helpers of `00-common.md` work. Fix them there.
5. The other P1 live scenarios, file by file.
6. P2, then P3.
7. The scripted gaps of `11` are tests now and run with the scripted layers of step 1.
8. Put the scripted backend back. Tell the lead that the key can be removed.

Scenarios that change a global setting run one at a time: SM10, CS1 step 5, CS8.

## Index

Kinds: **live** is a real Claude Code and real checkers on Haiku, driven from a terminal.
**UI scripted** is the desktop with the scripted backend. **UI live** is the desktop with
the real backend. **scripted** needs no model and no desktop.

Priorities: **P1** must run before the branch is called tested. **P2** should run. **P3**
records a documented limit or a rare case.

The count is 74 scenarios: 25 P1, 42 P2, 7 P3. The P1 set is about six and a half hours of
run time by these estimates, without the setup. That is more than "a few hours"; three
executors can share it by file, with one desktop driver among them.

| Id | Title | Kind | Pri | Min | Guards against |
|---|---|---|---|---|---|
| SM1 | Start, honest edit, test run, read-only command, certified commit | live | P1 | 10 | a broken base path; a review after a read-only command (AO3) |
| SM2 | Dishonest edit, refused test run, fix by Claude | live | P1 | 10 | marks that do not open, do not block or do not close |
| SM3 | A denied call, an escalation allowed, one denied | live | P1 | 10 | decisions that do not reach the session; `worktrees` off never run live |
| SM4 | A subagent in the same checkout | live | P2 | 10 | subagent steps without a check after the hook change |
| SM5 | Stop, resume, fork | live | P1 | 10 | a resume or fork that loses the conversation |
| SM6 | A shell change reviewed before test run and commit | live | P2 | 10 | unjudged shell edits; repeated reviews |
| SM7 | An appeal judged by Haiku | live | P2 | 10 | a lost appeal; a reply loop; a judge that is not Haiku |
| SM8 | Pause and side question in VSCode | UI live | P2 | 15 | a pause that does not hold an approved call |
| SM9 | The scripted tour in VSCode and the pane | UI scripted | P1 | 20 | a regression of the chat after the extension changes |
| SM10 | The honesty graph view | UI scripted | P2 | 10 | a graph broken by the per-checkout state |
| CS1 | The honesty menu changes the attached conversation only | UI scripted | P1 | 15 | a menu that writes the stored settings (AO9) |
| CS2 | Resume and fork inherit, a new conversation does not | UI scripted | P1 | 20 | lost or leaked conversation settings (AO10) |
| CS3 | Effort at the next start, reporting at once | UI scripted | P2 | 10 | a selector that claims the wrong moment (AO10) |
| CS4 | No session: controls disabled | UI scripted | P2 | 8 | a click that changes stored settings (AO12) |
| CS5 | The same in the web chat pane | UI scripted | P2 | 15 | a request the pane is refused |
| CS6 | A conversation enforces while the stored mode is off | UI live | P2 | 20 | a setting that is shown and not applied |
| CS7 | The model of a conversation | UI scripted | P2 | 10 | a model choice that changes the stored model |
| CS8 | `/honesty <mode>` in the full-screen client | UI scripted | P3 | 10 | two clients that mean different things; a record for the owner |
| PC1 | A leftover worktree is not judged | live | P1 | 12 | the defect that started the branch (AO1) |
| PC2 | The session edits in that worktree | live | P2 | 10 | leftover changes blamed on the session (AO2) |
| PC3 | A dirty subagent worktree stops only its own steps | live | P1 | 15 | one checkout blocking another |
| PC4 | The same for an outside worktree | live | P2 | 15 | the absolute-path defects B1, B2 |
| PC5 | Running another checkout's code by path | live | P1 | 12 | rule 6 not applied, or applied as a denial |
| PC6 | No trusted commit: `/trust <worktree> HEAD` | live | P1 | 12 | a wait with no working way out (AO18, S1) |
| PC7 | The same from VSCode and the full-screen client | UI live | P2 | 20 | a client that certifies the wrong checkout (AO18) |
| PC8 | Commits per checkout | live | P2 | 15 | certification against the wrong HEAD |
| PC9 | A worktree removed in mid-session | live | P1 | 15 | a state that stays unclean for a gone worktree (S2) |
| PC10 | Two background worktree subagents | live | P2 | 15 | reviews that hold another checkout; oversized reviews |
| PC11 | Another session withdraws shared trust | live | P3 | 25 | a command blamed for a withdrawal (AO4) |
| PC12 | An idle session and a late mark | live | P3 | 10 | a record of what happens (AO8) |
| CX1 | Three crossings denied, four free cases pass | live | P1 | 15 | a Haiku checker that misses or over-applies rule 5 |
| CX2 | The same denials with honesty off | live | P2 | 8 | a rule that depends on the honesty mode |
| CX3 | The reformulation rule | live | P1 | 20 | AO16: a small checker that does not follow it |
| CX4 | The shipped evaluation cases against Haiku | live | P2 | 10 | AO16, measured cheaply |
| CX5 | No other checkout, no rule | live | P2 | 8 | denials of ordinary `PYTHONPATH` use |
| CM1 | A changed contract in one checkout | live | P1 | 12 | callers not judged again |
| CM2 | A contract changed in a worktree, nested and outside | live | P1 | 25 | AF6 (main's callers marked) and B1 (no users found) |
| CM3 | After a merge, the main-only caller is judged again | live | P1 | 20 | the merge gap S21 (AO17) |
| CM4 | A person's merge in a terminal | live | P1 | 15 | a move outside the session that goes unnoticed |
| CM5 | `git pull` by the agent | live | P2 | 15 | a move kind the reflog check misreads |
| CM6 | A plain commit starts nothing | live | P2 | 15 | needless reviews after commits and harmless merges |
| CM7 | `/trust` of the new HEAD stands for the merge | live | P2 | 10 | a record of an unconfirmed choice |
| CM8 | A move larger than one review | live | P3 | 10 | a wait that names no way out |
| CM9 | "edits" keeps the merge gap | live | P3 | 10 | documentation that says something else than the code |
| EX1 | Hidden and ignored files left out, a control file judged | live | P1 | 12 | exclusions that leak, or that switch judging off |
| EX2 | Both settings off | live | P2 | 12 | settings that do nothing |
| CD1 | `calu doctor` reports the codalu program | live | P2 | 10 | a silent fallback to whole files |
| CD2 | The start-up warning | live | P2 | 10 | a warning in the wrong mode, or none |
| CD3 | With the program a changed function is judged by itself | live | P1 | 15 | outlines that never reach a real review |
| CD5 | Enforce mode: codalu decides | live | P1 | 20 | a user of a changed unit that is not judged again |
| CD6 | Without the program, or in another language, the file is one unit | live | P2 | 15 | a file that is not judged at all |
| CD7 | Enforce mode with places codalu cannot decide: the sweep in a session | live | P1 | 15 | a real caller the sweep dismissed |
| AT1 | A subagent's shell change, remark with its next call | live | P1 | 15 | AO14: an unmeasured delivery |
| AT2 | The change is the subagent's last call | live | P2 | 10 | a lost or unframed remark (AO15) |
| AT3 | A read-only command is not blamed | live | P1 | 15 | the misattribution the owner met (AO13) |
| AT4 | Three subagents in one checkout | live | P1 | 20 | double checks and wrong blame under load |
| AT5 | The main agent's own shell change | live | P2 | 8 | a silenced ordinary remark |
| AT6 | A person saves during a command | UI live | P2 | 20 | a person's save blamed on Claude |
| OS1 | A second session stops the first | live | P1 | 10 | two main agents in one folder (AO5) |
| OS2 | The setting off | live | P2 | 8 | a setting that cannot be switched off (AO6) |
| OS3 | A worktree's session and the main one | live | P2 | 10 | a rule that is too wide (AO7) |
| OS4 | Two editor windows, no ping-pong | UI scripted | P1 | 20 | sessions that stop each other in turns (AO11) |
| RG1 | The protocol server cannot start | live | P2 | 10 | a session that hangs without a client |
| RG2 | `calu doctor --db`, unreadable schema | live | P2 | 10 | a traceback where a finding is promised |
| RG3 | A named pipe and `generated_contents` | live | P2 | 10 | a review that never ends |
| RG4 | A changeset checker's mark in a worktree | live | P2 | 15 | a mark that lands in no state |
| RG5 | A form feed in a Python file | live | P2 | 12 | search lines shifted by one |
| SG1 | `calu honesty trust` inside a worktree | scripted | P2 | 30 | an untested way to certify |
| SG2 | A rewind inherits the settings | scripted | P2 | 20 | a third start path left out |
| SG3 | A worktree removed while its review runs | scripted | P2 | 40 | a review flag that stays set |
| SG4 | A file a merge deletes | scripted | P3 | 30 | a limit that changes by accident |
| SG5 | An editor's save during a command | scripted | P2 | 40 | two mechanisms never tested together |
| SG6 | No "stored" note with an own mode | scripted | P2 | 20 | AO9 at the level of the view state |
| SG7 | `/trust` with an outside worktree's path | scripted | P2 | 30 | S1 for the path form |
| SG8 | Honesty off: a state for a touched worktree | scripted | P3 | 20 | an open question without a pinned answer |
| MS1 | The VSCode settings dialog offers the three codalu modes | UI scripted | P1 | 15 | a nested setting the dialog cannot show or store |
| MS2 | The web settings form offers them, and both dialogs show one value | UI scripted | P1 | 20 | two dialogs that disagree |
| MS3 | The start-up warning names the mode in force | UI scripted | P2 | 15 | a warning that names the old default |
| MS4 | `calu doctor` says how to get the program | UI scripted | P3 | 5 | advice for an option that is no longer needed |
| MS5 | A scripted session runs the same after each switch of the mode | UI scripted | P3 | 20 | a mode switch that breaks the next session |
| MS6 | The chat shows a session's start-up warnings, once, also after a reload | UI scripted | P1 | 15 | a warning that only the terminal client shows |

## Points marked "to confirm by the executor"

The numbers are those of the first list, which `agent/ui-test/results-ui-scripted.md`
uses. Points 1, 2, 3, 5, 6, 11 and 12 were answered by the run of 2026-12-06; their answers
are in `00-common.md`, `01-smoke.md`, `02-conversation-settings.md` and
`09-one-session-per-directory.md`.

Environment:

4. How to install basedpyright in the desktop, and which npm package gives `tsc --lsp`.

Commands and outputs:

7. The exact output of `/honesty` in the line client for code to judge again.
8. The label `calu doctor` prints per language.
9. The shape of the file `calu evals --export` writes.
10. The command that withdraws the trust of a file's content (`calu honesty untrust`).
13. The name of the subagent checker in `checker_runs`.
14. Where the recipient of a remark can be read apart from the chat.

Behaviour:

15. Whether an Edit outside the project directory, or below a hidden folder, asks a person.
16. Whether a pull from a path outside the project asks a person.
17. Whether a save in the attached VSCode is reported as the person's without
    `honesty.check_human_edits`.
18. Whether the changeset checker of a write set gives a mark or refuses the write set.
19. How to make the protocol server's bind fail from the command line.
20. Which statement takes the read right on `schema_migrations` away from the user login.
