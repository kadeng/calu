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

## 2. Scenarios known and not shown by a test

| Id | Scenario | Can | Units | Why |
|---|---|---|---|---|
| S5 | A unit is "to judge again"; its file is saved with a change elsewhere before it is judged | yes | ? | built (a held unit always gets a task, `test_unit_ledger.py`); no session test |
| S6 | Only a doc comment above a definition changes, in a language whose server leaves it out of the unit's range | open | no | the change counts as one of the enclosing unit; needs the server's comment ranges, per server |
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

## 4. Scenarios from the subagent (Python, TypeScript, Rust first)

Not merged yet: an Opus subagent is writing them (2026-12-04).

## 5. What "done" still needs

- Every row with **Can** "yes" has **Units** "test" or "live".
- The rows of section 4, each decided.
- The column **Edits** filled by running the same scenarios in that mode.
- For TypeScript and Rust: a language server on the test machine, or an outline stand-in
  for the tests; neither exists yet. Without one, such a file is judged as one unit.
