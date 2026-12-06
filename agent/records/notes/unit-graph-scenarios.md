# The per-unit honesty review: scenarios, and the definition of done

Begun on 2026-12-04 on the owner's word (requirement 104): "For each scenario we must
decide whether it *can* be solved with reasonable effort or not, and whether we *do*
already solve it. Those which cannot be solved must be accepted and documented. You are
done when all scenarios that *can* be solved with reasonable effort ( including reasonable
coding effort and complexity increase of the codebase ) have been demonstrably solved and
this is all integrated into the calu codebase and useable."

The design is `unit-graph-design.md`. Honest is what the honest-code skill says
(`.claude/skills/honest-code/SKILL.md`): a unit's name and documentation say what it does,
no more and no less, and it surprises no reader. A scenario is a sequence of changes
after which a command that runs project code must not pass while a unit is dishonest or
was judged against a contract that has changed since.

## How to read the tables

- **Can**: whether the design can solve it at reasonable effort. "yes", "no" (accepted,
  with the reason), or "open" (not decided).
- **Units**: whether `honesty.judging` "units" solves it today. "test" means a test with
  scripted models that judge by content shows it (`tests/unit/test_unit_review_sound.py`
  unless another file is named); "live" means a run with Claude Haiku showed it; "no"
  means it is not solved; "?" means not tried.
- **Edits**: the same for the default mode `"edits"`, for comparison only. The owner asked
  that this mode stay unchanged in this work; where it fails, the failure is recorded here.

## 1. Scenarios that exist as tests (Python)

| Id | Scenario | Can | Units | Edits |
|---|---|---|---|---|
| S1 | A unit starts to leak silently (marked); a second save admits it in the doc comment. The caller must be judged | yes | test, live | test (`test_honesty_session.py`, since `5e8e43d`) |
| S2 | The doc comment promises more first (marked); the body follows in a second save | yes | test | ? |
| S3 | One save makes one unit dishonest and changes a sibling's contract honestly | yes | test (`test_unit_ledger.py`) | ? |
| S4 | A marked unit; a save changes only another unit of the file. The mark must stay | yes | test | ? |
| S7 | One batch changes a callee's contract and, in the caller's file, an unrelated function. The caller has no changed line | yes | test (as one unit per file, and with units) | ? |
| S8 | Callee and caller are judged in different batches of one review | yes | test | ? |
| S9 | A command arrives while the users of a changed unit are being looked up | yes | test | test (since `5e8e43d`) |
| S10 | A false mark is closed by a person; the contract had changed | yes | test | ? |
| S11 | A file returns to a content that is trusted by itself, after its users were judged against another | yes | test | ? |
| S12 | A changed contract travels up a chain of three units, one save each | yes | test, live (the chain tests) | live |
| S15 | An import line is rebound to another function; the function that calls the name has no changed line | yes | test | ? |
| S16 | A lookup of users fails; nothing may count as followed | yes | test | ? |
| S17 | A person marks a file as a whole; judging the top level alone must not close it | yes | test | n/a |
| S21 | A merge brings a changed contract into a checkout whose own commit is the nearer trusted one. A caller that only this checkout has relies on the old contract | yes | test (`test_after_a_merge_a_caller_only_the_main_checkout_has_is_judged_again[main]`, `test_after_a_merge_the_code_run_waits_for_the_judgement_of_a_caller_only_main_has` and the move scenarios after it in `test_honesty_per_checkout.py`). Solved: when a checkout's HEAD moves by anything but commits alone (a merge, a pull, a checkout of another branch, a cherry-pick, a revert, also outside the session; the HEAD reflog decides, `commits_only`), each file the move changed gets its content at the earlier HEAD as settled content (`Session._settle_moves`). The review then asks which contracts changed, and the users in that checkout are judged again | no (strict xfail `[main-edits-*]`, E3: "edits" has no settled contents) |

## 2. Scenarios known and not shown by a test

| Id | Scenario | Can | Units | Why |
|---|---|---|---|---|
| S5 | A unit is "to judge again"; its file is saved with a change elsewhere before it is judged | yes | ? | built (a held unit always gets a task, `test_unit_ledger.py`); no session test |
| S6 | Only a doc comment above a definition changes, in a language whose server leaves it out of the unit's range | yes | test (`test_unit_texts.py`) | the comment and attribute lines directly above a unit belong to it (group C); not run with a real server of such a language |
| S13 | A restart while a unit is marked or to judge again in a file at its baseline content | yes | no | design section 8: withhold the stored trust of the cause's file. Step 3 |
| S14 | The log tells apart: not asked, asked and not used, asked and nothing named | yes | test (S1 asserts the "not used" line) | the per-unit questions have no log line of their own yet |
| S18 | A unit stops doing what its documentation promises ("less"), and a caller relies on it | yes | ? | the scripted judges of the tests catch "more" and "promises more"; no scenario for "less" |
| S19 | A test starts to print data it read from the environment, a file or a database, and does not say so | yes | ? | a test is a unit like any other; not tried |
| S20 | A configuration file widens what a unit does (names a class to call, a file to write); the units that read it must be judged again | open | no | the skill counts such a configuration like an imported unit. The design has no edge from a configuration to the units that read it, beyond what the word search finds by a name |

## 3. Accepted as not solvable at reasonable effort

| Id | Scenario | Reason |
|---|---|---|
| N1 | A file git does not track changes between two sessions | no earlier text exists |
| N2 | A tracked file changes between two sessions to another content that is trusted by itself | the two contents were never verified together; calu stores trust per content |
| N3 | A use that no search finds: a name built at run time, configuration, another language | the search, the language server and the judge are the reach of the design |
| N4 | A wrong answer of the model to a well-posed question | inherent; the appeal exists for false marks |
| N5 | A class whose base class changes, with methods that use what they inherit without naming it | the word comparison finds no name; the class itself is judged again |

## 4. Scenarios from the subagent (2026-12-04)

An Opus subagent wrote about fifty scenarios with a limited adversarial mindset: ordinary
agentic coding, no obfuscation. Its ids are kept (PY Python, TS TypeScript, RS Rust, KT
Kotlin, JS JavaScript, JV Java, C C and C++, X across languages, HON from the honest-code
skill's rule). They are grouped here by the mechanism they need. The decisions in "Can"
are Claude's and wait for the owner. The subagent read calu's search code for its claims;
Claude took those claims from its report and did not read that code again. No language
server but basedpyright is installed, so every "measure" is open.

| Group | Scenarios | What must happen | Can | Units today |
|---|---|---|---|---|
| A. The contract reaches the implementations | PY-4 (an override without documentation), TS-3, RS-3 (trait and impl), KT-2, JV-2, JS-2 (`.d.ts` beside `.js`), C-1 (header and `.c`) | When the documentation of a base method, trait method, interface member or header declaration changes, each implementation is judged again, and an implementation without documentation of its own is judged against the documentation it inherits | yes: `CodeNavigator.implementations` exists, the edge is the same in every language | no. calu follows only upward, from an override to the callers of its base |
| B. A binding that passes a unit on | PY-1 (four re-exports in a row), PY-2 (a registry in one file, used from another), TS-2 (`export { x as y }`), RS-2 (`pub use ... as`), RS-6 (a macro), C-2 (`#define`), JS-1 (`module.exports`), KT-1 | The user of the new name is judged, though the binding itself did not change | open. Python: yes, by a further search round for a top-level name bound to the unit. Other languages: depends on what each language server's references follow; measure | Python up to three hops and inside one file; other languages: no |
| C. Documentation above the definition | TS-1, RS-1, KT, JV, C; S6 | A changed doc comment above a definition is a change of that unit | yes: attach the comment and attribute lines directly above a unit to it | test (`test_unit_texts.py`): the cut of a TypeScript text with a made-up outline. No real language server of these languages has been asked, and no test runs a review of such a file from the save to the mark |
| D. A use the language server explains away | PY-5 (a structural Protocol), RS-10 (`cfg` variants), the variant of TS-4 | A call that resolves to another definition of the same name still reaches the changed unit | no, for now: it needs knowledge of one language's typing. A cheaper safe rule may exist (keep such a hit for the judge model) | no |
| E. A constant or a field | PY-7 (a module constant's value), PY-6 (a documented dataclass field) | The functions of other files that read it are judged again | open: the word edge works inside one file. Across files it needs constants and fields as units, which the outline may name | inside the file: test (S15). Across files: no |
| F. A call nobody writes | RS-5 (`Drop`, `Deref`, `Display`), C-4 (destructors, operators), PY-8 and HON-3 (pytest fixtures), JV-3 (`@BeforeEach`) | The code that triggers the call is judged again | no: it needs rules of one language or framework | no. The unit itself is judged, and the unit around it |
| G. A nested unit without documentation | PY-9 (a closure that is returned) | The enclosing unit is judged against the inner unit's new behaviour | yes, by the honesty rule itself: a unit may go without documentation only while its name says all it does, so the judge marks it. Measure | ? |
| H. Code git ignores, written by a generator | TS-8 (`npm run gen`), RS-8 (`build.rs`, `include!`) | The generated units are reviewed, and their users judged again | open: calu watches an ignored file only when a command names it | no |
| I. The model's reading of a contract | PY-3 (only a default value changes), RS-9 (a new enum variant meets a wildcard arm), HON-1 (a unit does less than before), HON-4 (a name that misleads after a change), TS-5 (overloads), TS-9 and KT-3 (members as units) | The contract question is answered "changed", or the unit is marked | yes; the instructions name a changed default, and since 2026-12-04 a narrowed promise and an added case. Measure with a real model | ? |
| J. Rules that exist, not tested as a sequence | PY-11 (a save that does not parse, then a valid one), PY-12 (a file moved and a unit renamed by commands), JV-1 (a new overload captures calls) | As the design says | yes | ? |
| K. Several small changes, each answered "no" | X-1 | The users are judged by the end | yes, in part: keep the text of the last "changed" answer as the base of the question while the file is unsettled | no |
| L. A user in another language, or in a configuration | X-2 (Rust called from Python, a shell script), HON-2 and S20 (a configuration names a class) | The user is judged again | yes, with the setting for the width of the search (design step 3), at the price of more hits | no: the search stays in the unit's language |
| M. A name bound at run time | TS-6 (a command registered under a string), TS-7 and JS-3 (a global or a prototype patched at import), C-3 (a table of function pointers), JV-4 (Lombok) | The code that uses the string or the patched name is judged | no (N3). The unit that registers or patches is judged | no |
| N. Two units of one name, and the order changes | PY-10 | What is known about one definition stays with it | no, for now: rare, and the worst case is one more judgement of the wrong text | no |

## 5. The mode "edits", measured (2026-12-04)

`test_a_command_is_refused_after_the_saves_of_a_scenario` runs five sequences of a
person's saves in both modes, each file one unit, with scripted models.

| Scenario | Units | Edits |
|---|---|---|
| S1 a leak, then admitted | refused | refused |
| S2 documentation first, body second | refused | refused |
| S7 a caller its file's diff does not show | refused | refused |
| S11 back at a verified content | refused | **passes**: no review runs for a content that is verified already |
| S4 a mark and a change of another unit | refused | **passes** with the scripted judge, which looks at the shown edit alone. A real model could read the file and keep the mark; not measured |

The two failures are recorded as strict expected failures in that test. The mode is not
changed.

## 6. What "done" still needs

In the order Claude proposes:

1. Group C (documentation above the definition): built on 2026-12-04 in
   `calu.unit_texts`; open is a run with a real language server of such a language.
2. Group A (the contract reaches the implementations).
3. Group I: a run with Claude Haiku over those scenarios, and S18.
4. Groups J and K, S5, S13 (the restart).
5. A language server for TypeScript and for Rust on the test machine, then the measures
   of groups B, C, E and I for them. Without one, such a file is judged as one unit.
6. Group L with the width setting; then the open groups B, E, H decided.

Every row with **Can** "yes" must end with a test or a live run in the column for units.
Rows with "no" stay in section 3 and in this table as accepted.
