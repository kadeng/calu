# The unit graph: design of the per-unit honesty review (path C)

Written on 2026-12-04 (requirement 104, PLAN D332). It is the design for
`honesty.judging` = "units" after the review `units-review-soundness.md`, whose errors E1
to E8 and scenarios 1 to 14 it refers to. The owner chose the direction (that note's
path C). Section 9 lists the choices Claude made inside it; the owner has not confirmed
them one by one.

## 1. What must hold

The rule is the one of the honest-code skill (`.claude/skills/honest-code/SKILL.md`). A
unit is honest when its name says what it does, its documentation states its contract
(intent, behaviour, inputs, outputs, side effects), and it calls only honest units and
trusted libraries. It is dishonest when it does something else than they say, more, or
less. The measure is that the code does not surprise its reader. It is not that someone
judged the code "safe": what is safe depends on what a reader wants to avoid, and no
checker knows that.

A unit is judged alone, on the assumption that everything it uses is honest. So a
judgement of a unit `v` depends on two things only: the text of `v`, and the contracts
(name, parameters, what the documentation says) of the units `v` uses.

**The invariant.** When the honesty state is clean, every unit `v` of the project

1. has a text that was judged honest, or that is trusted (the baseline commit, a content
   verified earlier), and
2. was judged against the contracts that the units it uses have now.

Part 2 is kept by one rule: **when the contract of a unit changes, every unit that uses it
is judged again.** The whole design is the bookkeeping that makes this rule hold whatever
order the changes come in.

## 2. The model

```
 file  ──outline──►  units (nodes)            edges: "v uses u"
                     own text of each            found by calu.refindex when u's contract
                                                 changed; plus: the enclosing unit uses the
                                                 units inside it
```

**Unit.** A function, method or class as codalu's outline names it, by its
dotted name in the file (`Parser.parse`). The top level of the file is the unit "".

**Own text.** The lines of a unit's range without the ranges of the units inside it; one
line `[unit NAME]` stands for each of those. So the own texts of a file's units partition
its lines: every line is judged as part of exactly one unit (`calu.unit_texts`). A line
outside every range belongs to the enclosing unit. One exception: the comment and
attribute lines directly above a unit belong to that unit, because in most languages the
documentation stands there and a server may leave it out of the range.

**Edges.** Three kinds, all "judge `v` again because of `u`":

| Edge | Found by | When |
|---|---|---|
| `v` references `u` | codalu; where it does not decide, the word search and its judge (`calu.refindex`) | the contract of `u` changed, or `u` is new or removed |
| `v` is the class or function around `u` | the outline | the same |
| `v` is inside `u` and its text has a name that a changed line of `u` binds | codalu names what `u` binds; a word comparison (`calu.unit_ledger.changed_names`) | the own text of `u` changed (an import, a constant, a class attribute) |

The third edge needs no model: a function relies on the names its file binds at the top,
and a changed line there can bind a name to something else. An imported name doesn't count
when codalu says that it means the same unit as before.

**A unit that only moved** (requirement 126, 2026-12-22) needs no edges of the first two kinds,
because the code that uses it was judged against exactly this text.
`codalu_link._name_changes` compares the settled contents with the present ones; the text of a
deleted file comes from the baseline. A unit has moved when all of this holds:

| Condition | What goes wrong without it | Where |
|---|---|---|
| Its outermost unit stands elsewhere with the same text, inner units and comments included | A method that went to another class looks moved, while `receipt.text()` silently runs the base class's method | `moves.Comparison.moved` |
| Every class in it has the same base classes, or moved ones | The same text inherits another `title` in the new file | the same |
| Its users were judged against the settled text | They know an older text than the one compared | `UnitPlan.drifted` |

An unchanged unit is still judged again if it used the moved unit and doesn't reach it now, or
the reverse (`codalu_link._strays`). A use counts by how sure codalu is of it: `open(path)` was
certain to call the function above it, and is undecided once that function is in another file.
The scenarios are `test-scenarios/honesty/moved_functions` and `moved_away`.

One edit doesn't show a move, so a unit that an edit removes is looked up by the next review
and not while the edit waits.

**The top level is not "the unit around" (requirement 116, 2026-12-19).** The second edge
holds for a class and its methods, and for a function and the functions inside it: a
class promises its methods. It does not hold for the top level of a file. A file's top
level does not depend on a function because the file defines it. It depends on the
function when one of its own lines uses it, and that is the first edge: the lookup of
the function's users names the top level, in the function's own file as in any other.
So the top level's own text has no `[unit NAME]` lines, and a function that is added,
removed or renamed in a file changes no text of the top level. Until that day both
held for the top level too, and its task was the slowest of most reviews. The scenario
`test-scenarios/codalu/top_level_user` and `tests/unit/test_top_level_users.py` hold the
rule.

**Two questions per unit, two pointers.** For a unit `u` with the own text `t`:

| Question | Pointer | Asked when |
|---|---|---|
| Is `u` honest at `t`? | `honest(u)`: the text `u` was last judged honest at | `t` differs from `honest(u)`, or `u` has an open mark, or `u` is "to judge again" |
| Did the contract of `u` change between the text its users were judged against and `t`? | `followed(u)`: the text the users of `u` were last judged against | `u` is honest at `t`, and `t` differs from `followed(u)` |

The second pointer is what the mode lacked. It moves only when the users of `u` are
recorded as "to judge again" (or the model says the contract is the same). It does not
move while `u` is dishonest. So the contract question always spans the whole way from what
the users last relied on to what the unit is now, through any number of dishonest states
in between, and also when the unit returns to a text that was judged before.

**Where the pointers are kept.** Per file, the honesty state keeps one content: the
*settled* content, at which every unit of the file was honest and followed. A unit whose
own text is the same as in the settled content needs nothing. For the units that differ,
a ledger in memory holds `honest` and `followed`. When every unit of a file is honest and
followed and none is marked or to judge again, the file's present content becomes its
settled content, the ledger's entries for it are dropped, and the content is stored as
verified, as today. A file is clean only at its settled content.

Units of the settled content are named by asking codalu for the outline of
that text (measured with basedpyright: a text opened under the file's own URI is outlined,
and the server's view of the file on disk is back afterwards). Units are compared by
name and own text, so a unit that only moved is unchanged, and no line arithmetic on diffs
is needed. A name of the settled content that the file no longer has is a removed unit.

## 3. One review round

```
 changed, marked or pending files
   │  per file: outline now, outline of the settled content
   ▼
 honesty task   for each unit that is not known honest at its text  ─┐ in parallel,
 contract task  for each unit whose text differs from followed(u)   ─┘ shared batch text
   │
   ▼  for each unit judged honest whose contract task says "changed", and each removed unit:
 find the units that use it (calu.refindex) + the class around it     ← before anything
   │                                                                     is applied
   ▼  under one lock
 record them "to judge again"; move followed(u); move honest(u); open and close marks
 of the judged units only; settle the files that are settled now
   │
   ▼
 further round if units "to judge again" were added (at most three rounds, as today)
```

- **Honesty task.** The batch's shared text as today (each file's change since its settled
  content), then "Judge the unit `u` of file N" with the unit's own text in full. A unit
  to judge again also gets the contract its cause had before and has now, as today.
- **Contract task.** One per unit: the own text the users were judged against, the own
  text now, and the question whether name, parameters or what the documentation says
  changed in meaning. The answer is yes or no, with one line "before" and "now". It is
  sent together with the honesty task and used only if the unit is honest after the round.
  An unused answer costs one request and loses nothing: `followed(u)` has not moved, so
  the question is asked again.
- **A new unit and a removed unit** are changed contracts without a model call: their
  users are searched. A new unit can override a method that callers relied on, or come
  back after it was removed.
- **Marks.** A verdict opens or closes the marks of the unit it judged, and no other
  (E2). Every marked unit and every unit to judge again of a file in the review gets a
  task, so a review still leaves no mark it did not look at. A file with a mark that
  names no unit of its outline is judged as one file in that review.
- **To judge again.** A unit stays "to judge again", with its cause, until it is judged
  honest. A verdict "dishonest" for another reason does not settle it.
- **Who is left out.** A unit that uses a changed unit is not recorded if the same batch
  judged it honest: it was judged with the new contract in front of it. Nothing else is
  left out (E4).
- **A failed search.** `followed(u)` does not move, the file is not settled, a review is
  required, and the next review asks again. A lookup that codalu could not
  complete falls back to the word search, where every hit counts, as today.
- **A mark closed by a person or by the appeal judge** sets `honest(u)` and leaves
  `followed(u)`: the contract question is still asked (E7).
- **After the last round** the units left over stay "to judge again", so the state is not
  clean.

## 4. Files without an outline

A file has no outline when no language server is configured for it, the server does not
start or does not answer in time, or it cannot outline the settled content. Such a file
is one unit: one honesty task for the file, shown as its change since the settled content,
and one contract task that names the changed units of that change, as the mode does today.
This is the way the mode `"edits"` reviews a file. The settled content gives it the same
guarantee as a unit has: the change shown always starts at the last content that was
honest and followed, so a contract change cannot fall between two reviews (E1, E3).

It is weak where the owner said it is: a large new file, a wide change, a method of a base
class. calu says once per session and kind of file which files are judged this way.

## 5. Why this is valid

Take any sequence of writes, and a moment when the state is clean. Then every file is at
its settled content.

- *Part 1 of the invariant.* A file is settled only when every one of its units is
  honest at its present own text, and the own texts cover every line.
- *Part 2.* Let `v` use `u`. Either `u`'s contract is the one `v` was last judged against,
  or it changed since. If it changed, `u`'s text differs from `followed(u)` as it was
  then. `u`'s file can only have become settled after the contract task of `u` ran over
  exactly that span, said "changed", and `v` was found and recorded. A recorded `v` keeps
  the state unclean until `v` is judged, with the new contract shown.

What this argument relies on, and where it can therefore fail:

| Relies on | Fails when | Decision |
|---|---|---|
| the model's answer to one honesty task | a wrong verdict | inherent; the appeal exists for false marks |
| the model's answer to one contract task | "no" for a changed promise; several small changes of the documentation, each answered "no" | inherent. The task is narrower than today's (one unit, both texts, yes or no) and no longer depends on which of two saves carried the change |
| the judge of `v` reading the contracts of what `v` uses | a judge that does not look up a callee the batch does not show | inherent to judging a unit alone; the judge has the tools to read it. For a unit left out as "judged honest in the same batch" not measured yet (step 3) |
| the word comparison of the third edge | a changed base class, whose methods use what they inherit without naming it | accepted: the class itself is judged again |
| the same | a changed line that begins like a comment (`#`, `*`) but is part of a text over several lines, such as a heading in a prompt | accepted: otherwise every reworded comment would send the users of a constant to review |
| a doc comment above a definition, for a server that leaves it out of the unit's range | a blank line separates the comment from the definition, or the comment starts with a marker that `calu.unit_texts.ABOVE_STARTS` does not list | the lines directly above a unit are attached to it; what is not attached counts as the enclosing unit's |
| the search for users | dynamic calls, configuration, other languages | the search, the language server and the judge, as built; the width is a setting (step 3) |
| the outline | a server that leaves lines of a unit outside its range | the lines go to the enclosing unit and are still judged; only the attribution is off |
| the ledger, which is in memory | a restart while a unit is marked or to judge again in a file that is at its baseline content (E8) | not in the first steps, section 8 |

## 6. Trade-offs taken

- **Requests.** A changed unit costs up to two requests (honesty, contract) over a cached
  shared text, where the mode today asks one per unit and one per file. In exchange the
  contract answer is a yes or no about one unit and needs no matching of names.
- **A unit's own text leaves out the units inside it.** A class is not judged again for
  every change of a method body. What the class's documentation says about its methods
  is checked when a method's contract changes (the enclosing unit is judged again), not
  when only a body changes.
- **Marked units are judged again in every review that reads their file.** Simple, and it
  lets a mark close when the cause was repaired elsewhere. It costs requests.
- **No limit on the tasks of a batch.** `honesty.batch_units` turned large files into one
  task, the stand-in path C removes. The concurrency limit stays.
- **Units are identified by name.** A renamed unit is a removed one and a new one. Two
  units of one name in a file are numbered in order.
- **Nothing is stored per unit.** After a restart a file that differs from its trusted
  content is judged again from that content, which costs requests and loses nothing.

## 7. Steps

Each step leaves the mode working and is tested with scripted models that judge by content;
each test is seen to fail without its change.

1. **The settled content** in the honesty state, used by the mode `"units"` only: the base
   of every diff, a file is clean only at it, users are looked up before a result is
   applied, the contract instructions by documentation (the soundness note's F4), the log
   lines. Files are still one unit each. Closes E1, E3, E5, E6, E7 for every file.
   Scenarios 1, 2, 3, 9, 10, 11, 14.
2. **Units.** The outline of a text, own texts, the ledger, one honesty and one contract
   task per unit, marks per unit, the enclosing unit as a user, who is left out. Closes E2
   and E4. Scenarios 4 to 8 and 12.
3. **Width and reach.** The setting for how wide the search goes; the restart (section 8);
   the outlines of other language servers as they are installed; the measurements.

### State on 2026-12-04

| Step | State |
|---|---|
| 1 | built: `HonestyState.settled`, `review_plan(from_settled)`, `ReviewFile.contracts_only`; the users are looked up before a round's results are applied (`Session._follow_unit_contracts`); `unit-check.md` defines a contract by documentation |
| 2 | built: `LspNavigator.outline(path, text)`, `calu.unit_texts`, `calu.unit_ledger`, one honesty task and one contract question per unit (`calu.checkers.unit_check`), `Session._unit_plans`, `_follow_units`, `_follow_unit`. `honesty.batch_units` and `calu.changed_units` are removed |
| 3 | not begun |

Tests: `tests/unit/test_unit_review_sound.py` (eleven scenarios with scripted models that
judge by content: seven with files as one unit, four with an outline stand-in),
`test_unit_ledger.py`, `test_unit_texts.py`, `test_unit_check.py`. Seen to fail with their
mechanism switched off: the settled content (four scenarios), who is left out (one), the
units held by a mark or to judge again and the third edge (three).

As built, different from or more exact than the sections above:

- **The top level of a file** whose contract changed has its users found as the importers
  of the file, as the mode `"edits"` does for a module's code that runs at import.
- **A unit to judge again** is shown the contract of its cause as one or a few lines:
  the model's "before" and "now" for a changed unit, the first lines of the own text for
  a new or a removed unit and for a unit whose changed lines the units inside it use.
- **A file with a finding** keeps all its units to judge again when it is judged as one
  unit; with an outline it keeps those that were not judged honest.
- **With `honesty.dependents` off** no users are looked up and every changed unit counts
  as followed: the user switched the following off.

Not done, and not covered by a test:

- Scenarios 5, 6 and 8 of the soundness note (a unit to judge again that survives an
  unrelated change; a doc comment above a definition; two batches).
- A mark that names no unit of the outline (the file is then judged as one unit).
- A run with a real model: the live chain tests under "units", and a measurement of the
  two new task wordings with Claude Haiku. The saves test of the live chain is still
  marked as an expected failure under "units".
- A whole review with the real basedpyright beyond the one existing test
  (`test_a_real_language_server_names_the_changed_unit_for_its_own_task`).
- The number of requests and the time of a review of a large new file.
- `agent/records/notes/change-review-design.md` still describes the units by changed
  lines and `honesty.batch_units`; this note replaces its sections 6 and 8.

## 8. Not in steps 1 and 2

- **Restart (E8).** A unit that is marked or to judge again while its file is at its
  baseline content is clean after a restart. A fix that fits the model: do not store the
  verified content of the file that caused it while such a unit is open. Then the cause's
  file is judged again after a restart, and its users are found again. Step 3.
- **A file git does not track that changed between two sessions**: no earlier text.
- **A tracked file that changed between two sessions to a content that is trusted by
  itself** (`git checkout -- file` while calu does not run): each content is verified, the
  two were never verified together. No fix at reasonable cost.
- **Uses no search finds.**

## 8a. The adversarial review of this note (2026-12-04)

A subagent looked for sequences that end clean with the invariant broken. Taken over: the
third edge (its case: one save binds an imported name to another function, and the
function that calls it has no changed line); the search for the users of a new unit; a
user is left out only when judged honest, and stays "to judge again" until then; a mark
that names no unit; the unstated assumptions now in section 3 and in the table of
section 5. Not taken over: judging every changed unit again in every review to save the
table `honest` (more requests, more chances of a false mark); one request for the verdict
and the contract (measured on 2026-11-30: Haiku then leaves the contract out); keeping own
texts in memory to ask the server less (an optimisation, later).

## 9. Whose decisions

The owner's (requirement 104): the standard, a contract is the promise, a unit is not a
file, the mode needs a language server, a file without one is judged by its change, the
search beside the language server, start simple.

Claude's, to be confirmed: two pointers per unit and the settled content per file; one
contract task per unit; the own text without inner units; the enclosing unit counts as a
user, and the units inside a unit whose changed lines they name; a search also for a new
unit; marked units judged in every review of their file; `honesty.batch_units` is removed;
the restart fix and the doc comment above a definition come in step 3.
