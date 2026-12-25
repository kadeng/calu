# Integrating Codalu into Calu

> Status: being built. The table in section 8 says which phases are done; the appendix
> "Build notes" says where the build departed from the concept and why.
> Codalu's own spec is [DESIGN_FINAL.md](DESIGN_FINAL.md); its status is [TODO.md](TODO.md).
> This document replaces [CALU_TODO.md](CALU_TODO.md) as the Calu-side plan.

Before this plan Calu didn't use Codalu at all. The only Calu code that knew about it was an
adapter sketch, `src/calu/refindex/codalu.py`, which nothing but its own test imported. This
document says what we remove from Calu first, what we keep, and how we wire Codalu in so
that it ends up deciding which code gets judged again after an edit.

Sections 1 and 2 are background for a reviewer who can't see the repository. The plan
starts in section 3.

---

## 1. What a reviewer needs to know about Calu

### 1.1 Code honesty in three paragraphs

Calu supervises Claude Code sessions. One of its checks is **code honesty**: can you tell
from a unit's name, signature and doc comment what it does? A **unit** is a function,
method or class, plus each file's top-level code. Those three things together are the
unit's **contract**. A checker model judges units and leaves a **mark** on a dishonest one;
depending on `honesty.mode` (`off`, `track`, `enforce-commit`, `enforce`) open marks block
nothing, block a commit, or block every command that runs project code.

The part this document is about: when an edit changes the contract of `save()`, the diff
can look fine while the promise of an unchanged caller `backup()` just became false. So
after a contract change Calu has to find the units that use the changed unit and judge them
again ("to judge again" units, `RecheckUnit` in `src/calu/honesty.py`). Finding those users
is the job we want to hand to Codalu.

There are two review styles (`honesty.judging`). With `"edits"` the checker judges each edit
at the gate. With `"units"` (the default) changed files are reviewed in the background, one
model task per changed unit, driven by a queue (`src/calu/change_queue.py`) and a ledger
(`src/calu/unit_ledger.py`) that remembers for each unit the text it was judged honest at
and the text its users were judged against.

### 1.2 How Calu finds the users of a changed unit today

Everything goes through one function, `_judge_dependents` in `src/calu/session/dependents.py`,
and one interface, `ReferenceIndex` in `src/calu/refindex/model.py`:

```python
class ReferenceIndex(Protocol):
    async def referrers(self, unit: Unit) -> Referrers: ...   # never raises

Referrers(referrers: places confirmed, unclear: places undecided,
          dismissed: int, complete: bool, problem: str)
```

The index in use is `CombinedIndex(search, fast, judge)`, three stages in a row:

```
  SearchIndex            word search over the checkout's files; every hit is "unclear"
       │
       ▼
  NavigatorIndex         a language server (basedpyright, tsserver, rust-analyzer, ...)
  (the "fast" stage)     confirms a hit or explains it away. It may dismiss a hit only
       │                 when the server reported that it has read the whole project.
       ▼
  MatchJudge             a small model sees 12 lines around each leftover hit and answers
                         yes / no / unsure
```

Whatever is confirmed or still unclear is mapped to its enclosing unit and recorded with
`HonestyState.add_recheck`. If the index fails or runs past `honesty.dependents_timeout_s`
(120 s), Calu retries with the word search alone and every hit counts. That fallback is the
safety net we keep.

The language server does a second job. Per-unit review needs each file's outline (which
lines belong to which unit) for two contents of the file: the present one and the last
settled one. Today both come from the server's `documentSymbol` request
(`NavigatorIndex.outline_of`). Without a server the file is judged whole.

Where a contract change is detected: for Python, Calu parses the edit itself
(`calu.dependents.contract_changes`); for other languages and in per-unit review the
checker model says whether a contract changed.

### 1.3 What this fork has that upstream Calu doesn't

The branch this plan is built on is ahead of `main`. `lib/codalu/`, the adapter sketch and
its test are the same on both. The branch's additions that matter here:

| Addition | What it does | Fate under this plan |
|---|---|---|
| `calu.session` package | The 12,900-line `session.py` became a package: a state class in `core.py` and topic modules of plain functions that take the session (`dependents.py`, `review_runs.py`, `honesty_gate.py`, `honesty_states.py`, ...). | Kept. It's what makes the cleanup in section 4 tractable: the index wiring sits in one module. |
| `honesty.review.stop` | You can stop a running honesty review; a stopped review verifies nothing, and Calu starts none by itself until you ask. | Kept. Codalu requests made on behalf of a review must be cancellable the same way. |
| Over-budget task is "unsure" | An honesty task that exceeds `honesty.reviewer_request_limit` (now 50) twice is recorded as unsure and no longer fails the whole review. | Kept. |
| Old mark's reason | A recorded reason describes the code as it was; a "dishonest" answer whose reason calls the code honest goes back to the model once. | Kept. |
| Read tools log each call | The checkers' file tools write tool, arguments, answer length and duration to the debug log. | Kept, and the new Codalu-backed tools (section 6.7) log the same way. |
| Language-server client fixes | A server under another OS user is told no process to watch; a server that died is started again with a warning. | Kept. The type oracle (section 7) uses this client. |
| `honesty.unconfined_project_servers` | A server from the project's own tool folder runs without a sandbox where bubblewrap can't start, as the session's user and without Calu's keys. | Kept for the type oracle's server. |
| `honesty.warm_language_servers` | Starts the main checkout's servers in the background at session start so the first review doesn't wait. | Deprecated in its present form; replaced by opening the Codalu view at session start (section 4). |
| Edit checker rule on language servers | The edit checker escalates an edit that looks designed to break a language server or its setup. | Kept and extended to the Codalu binary and its configuration. |
| Checkers' AWS credentials as root | Under `calu serve --user`, checker models resolve root's AWS credentials as root. | Kept. The protocol oracle and the site sweep are checker-model calls and go the same way. |
| Branch `feature/code-index` (not merged) | A call graph per unit built from a language server's call hierarchy: `src/calu/codeindex/`, plus `LspNavigator.units`, `callees`, `hover`, `hold` and a URI-to-path cache. | The index is superseded by Codalu and won't be merged. Four pieces are salvaged for the type oracle: `hover`, `hold`, the path cache, and the measurements. |

Numbers from that branch are worth keeping in mind as the baseline Codalu replaces. With
basedpyright on Calu's `src/calu` (260 files), a full build of the call graph took 25 s, a
first "who calls this" question took 25 ms in the median and up to 13 s, and a refresh
after an edit took 2 to 3 s (2 s of it a fixed settle wait). Callers from that index
matched the server's `references` on 400 sampled units with nothing missing.

---

## 2. What Codalu brings

Codalu is a Rust worker (`codalu serve`, JSON-RPC over stdio) that parses Python,
TypeScript/JavaScript and Rust itself, plus YAML/JSON/XML config references such as Hydra
`_target_`. It needs no language server and no model. Three properties matter for Calu.

**Four answers per site, with a reason.** For a changed unit it lists every place that
might use it and classifies each one:

| Answer | Meaning | What Calu does |
|---|---|---|
| `reaches` | The site uses the target. | Judge the owning unit again. |
| `covered` | The site can dispatch to the target but sees another declaration, e.g. a base method or protocol. | Skip the site while the obligation `impl <= declaration` holds a passing verdict. |
| `unknown` | Codalu can't prove either way. | Triage it (section 6.5); never drop it. |
| `ruled_out` | Proven to refer to something else. | Nothing; the reason is kept for audit. |

Every reply also carries `coverage_gaps` (a parse error, a missing dependency, a budget cap)
and the active `limits`. A reply with a gap is incomplete, whatever its site list says.

**Two views.** A view is an immutable snapshot of a checkout. `changes(old, new)` reports
changed units, changed bindings, obligations that appeared or disappeared, and protocol
matches and unmatches. `impact` searches both views. That catches edits a present-only index
can't see: a re-export that now points elsewhere, a swapped base class, stacked edits
`A -> B -> C` while `B` is still under review.

**Obligations instead of fan-out.** If a hundred callers hold a `Shape` and `Circle.draw`
changes, Codalu doesn't send a hundred callers to review. It emits one obligation,
`Circle.draw <= Shape.draw`, to be judged once.

What we measured on Calu itself on 2026-12-17 (release build, `src` and `tests`, 520 files,
10,920 units, the built JavaScript bundle excluded):

| Operation | Time |
|---|---|
| Cold open | 0.22 s |
| `callees`, `unit` | 0.5 ms |
| `impact` for one target | 21 ms median, 139 ms worst of 300 |
| View with one added function (a declaration change, so a full rebuild) | 133 ms |
| `changes(old, new)` | 36 ms |
| Disk refresh, nothing changed | 4 ms |

Codalu's Rust tests and its 449 Python scenario tests pass on this checkout.

The numbers that shape this plan come from asking `impact` for 300 random functions and
methods of `src/calu`:

| | |
|---|---|
| Targets where Codalu's answer needs no further triage (no owner that is only `unknown`) | 207 of 300 |
| Owners to review per target (`reaches` or `covered`) | 2.0 mean, 1 median |
| Owners that are only `unknown`, per target | 11.7 mean, 0 median, 299 worst |
| Sites: `reaches` / `covered` / `ruled_out` / `unknown` | 682 / 26 / 2,560 / 6,322 |
| Coverage gaps | 0 |

| Cause of `unknown` | Sites |
|---|---|
| `construction through value` (a constructor reached through a class value, `cls(...)`) | 2,699 |
| `cannot establish destination of <expr>` | 2,191 |
| `unresolved member on ?` (untyped receiver) | 588 |
| `unresolved member on <type>` | 581 |
| `cooperative super` | 262 |

So Codalu settles two thirds of the targets outright, and the rest has a heavy tail. If we
sent every `unknown` owner to a full honesty review we'd spend more model calls than today.
That's why the triage in section 6.5 is part of the core plan and not a later extra: one
grep-style listing of all a target's `unknown` sites, judged by a model in one call, with
the type oracle of section 7 in front of it where a server is available.

---

## 3. Duck typing, and why Codalu needs an LLM's verdict

This is the piece that's easy to get wrong, so here it is with an example.

```python
class Drawable(Protocol):
    def draw(self) -> None: ...        # "Draw on the local canvas."

class Circle:                          # no base class
    def draw(self) -> None: ...        # <-- its contract changes

class Deck:                            # a deck of cards
    def draw(self) -> None: ...        # takes the top card

def render(d: Drawable) -> None:
    d.draw()
```

`Circle.draw` changes. Does `render` have to be judged again? At runtime `d.draw()` may well
run `Circle.draw`, since nothing in the code says which classes get passed as a `Drawable`.
A language server can't tell you either: `Circle` never names `Drawable`. The classic ways
out are both bad. Chasing every value through assignments, containers and wrappers to find
out what reaches `render` is a dataflow engine nobody finishes. Treating every `x.draw()`
on a protocol-typed receiver as `unknown` floods the reviewer.

Codalu does something smaller. When it builds a view it checks every class against every
named protocol: does the class have all the protocol's methods with call signatures that
fit? That's a **structural match**, and it's cheap. `Circle` matches `Drawable`. So does
`Deck`, by coincidence. Which match is meant is a question about intent, and intent is what
a language model reads well: *is a `Deck` supposed to be a `Drawable`?* One question per
`(class, protocol)` pair, asked once, cached.

```
                 structural match (C, P) found in a view
                                │
                                ▼
                 ┌───────────────────────────────┐
                 │  pending   (protocol_matches) │   sites on P-typed receivers: covered,
                 └───────┬───────────────┬───────┘   pending the verdict
          oracle: "bound"│               │oracle: "unrelated"
                         ▼               ▼
        ┌────────────────────┐   ┌──────────────────────┐
        │ bound              │   │ excluded             │
        │ declared_bindings  │   │ excluded_bindings    │
        │ obligation         │   │ sites on P-typed     │
        │ C.m <= P.m,        │   │ receivers: ruled_out │
        │ judged once        │   │ for C                │
        └─────────┬──────────┘   └──────────┬───────────┘
                  │ C stops matching P      │ a direct typed hand-over of a C
                  ▼ (protocol_unmatches)    ▼ as a P appears
        ┌────────────────────┐   ┌──────────────────────┐
        │ unbound: review    │   │ bound again; the     │
        │ what still relies  │   │ hand-over is the     │
        │ on C as a P        │   │ witness              │
        └────────────────────┘   └──────────────────────┘
```

The states and transitions, exactly:

- **Pending.** `changes`, `impact` and `bindings` list the pair in `protocol_matches` with
  the matched methods. A site `d.draw()` on a `Drawable` receiver is `covered` for
  `Circle.draw`, pending the verdict. Nothing is skipped on the strength of a pending match.
- **Bound.** Calu passes `(Circle, Drawable)` in `declared_bindings` on `open`/`view`.
  `Circle` and its subclasses are now bound to every member of `Drawable`, and each
  `Circle.m <= Drawable.m` is an obligation Calu judges once. All the `d.draw()` sites are
  `covered` by it. A binding also exists without the oracle when the class inherits from the
  protocol, carries `# codalu: implements Drawable`, or a value declared as `Circle` is
  passed directly where a `Drawable` is declared (a **direct hand-over**).
- **Excluded.** Calu passes `(Deck, Drawable)` in `excluded_bindings`. Sites on
  `Drawable` receivers are `ruled_out` for `Deck.draw`. A direct hand-over of a `Deck` as a
  `Drawable` overrides the exclusion, so a wrong "unrelated" verdict is corrected by the code
  itself the moment the code contradicts it.
- **Unbound.** If `Circle` deletes or renames `draw`, or changes its signature so it no
  longer fits, `changes(old, new)` reports `protocol_unmatches(Circle, Drawable)`. For a
  bound or pending pair that's a real event: something may still pass circles as drawables.
  Calu runs one focused review of where `Circle` values go. For an excluded pair it's noise
  and is dropped.

Why this is the right trade: duck typing costs one model question per pair instead of one
per call site, and the answer is a durable fact about the design that we can show to a
person and that the code can overrule. On Calu's own `src` Codalu reports 263 obligations
and **19 pending matches**, for example `MemoryArcStore` against `ArcStore`. Nineteen
questions settle duck typing for the project.

Three things stay out on purpose. Anonymous `Callable[...]` never matches structurally,
because it has no domain contract and would match hundreds of functions. Empty marker
protocols and classes that only define `__getattr__` don't auto-match. A receiver typed
`Any` stays `unknown`.

Codalu can't place the model call itself and shouldn't: it's a read-only worker with no
network and no keys. **Calu asks.** Section 6.4 specifies the oracle.

---

## 4. What goes, what stays

We clean up before we build, so we don't end up with three ways to find a caller. The rule
for the cut: the word search and its judge stay as the enforcing fallback and as the
baseline that shadow mode compares against. The language server stops being a reference
index; its client stays as the type oracle's transport.

### 4.1 Removed

| What | Where | Why |
|---|---|---|
| `NavigatorIndex` as a reference index: `find`, `resolve_blocking`, `_bases`, `_lines_of`, `units_around`, `warm`, `outline_of`, the readiness rule that lets a server dismiss a place | `src/calu/refindex/navigator.py` | Codalu's `impact` replaces confirm-or-dismiss, with reasons and gaps instead of a per-server readiness heuristic. `_bases` alone cost 33.7 s for one `__init__`. |
| `CodeNavigator.references`, `implementations`, `symbols` and their `LspNavigator` code | `navigator.py`, `lsp.py` | Only the reference index used them. Codalu's design rules out a server's `references` list as evidence. |
| The fast stage wiring: `_navigator_for`, `_server_for`, `_warm_servers`, `_warn_unconfined` as used for references, the session fields `_navigators*` | `src/calu/session/dependents.py`, `core.py` | Replaced by the Codalu service (section 6.1). |
| `honesty.warm_language_servers`, `honesty.dependents_navigator`, `honesty.dependents_navigator_auto` | `src/calu/config.py` | They configure the removed stage. |
| `CbmIndex` | `src/calu/refindex/cbm.py`, its test and fake | Already unused in production. |
| Python-only contract parsing at the gate for command changes: `_follow_command_changes` | `session/dependents.py` | `changes(old, new)` reports changed contracts for every language Codalu parses. `change-review-design.md` section 10 already slated it to go. |
| The plan D343 / requirement 112 implementation route (`code-index-design.md`, branch `feature/code-index`) | records, branch | Codalu answers the same questions faster and with before/after. The requirement itself stands; Codalu is how we meet it. |

### 4.2 Kept

| What | Role from now on |
|---|---|
| `ReferenceIndex`, `Unit`, `Place`, `Referrers` (`refindex/model.py`) | The interface of the fallback and of the shadow comparison. Section 6.3 says why the Codalu path doesn't go through it. |
| `SearchIndex` (`refindex/search.py`) | Baseline for shadow mode, and the fallback whenever Codalu times out, crashes, has no facts for a file, or doesn't parse the language. |
| `MatchJudge` and `JudgeCache` (`refindex/judge.py`) | Judge for the fallback's word-search hits. Codalu's `unknown` sites don't go through it: they get the sweep (section 6.5), which may later replace it for the fallback too. |
| `CombinedIndex` (`refindex/combined.py`) | Shrinks to search plus judge when `NavigatorIndex` goes; nothing fills its `fast` slot, because `_judge_dependents` calls the Codalu service directly (section 6.3). |
| `launch.py` (bubblewrap confinement, clean environment) | Starts `codalu serve` and the type oracle's server. |
| `LspClient`, a slimmed `LspNavigator` (start, readiness, `hold`, `hover`, `definitions`), `servers.py` discovery | Transport for the pointwise type oracle only (section 7). |
| `honesty.language_servers`, `honesty.unconfined_project_servers` | Name and permit the type oracle's server. |
| `HonestyState`, `RecheckUnit`, `add_recheck`, `UnitLedger`, `ChangeQueue`, `unit_texts`, `UnitReviewer`, `HonestyReviewer` | Unchanged. They consume "these units, because of this change" and don't care who found the units. |
| `_judge_dependents` | Stays the single entry point; its inside changes. |
| `calu.dependents.contract_changes` (Python AST) at the edit gate | Stays for now: the gate needs an answer before the write, and it works. Revisit once overlay views serve the gate (section 6.2). |
| `calu.callees` (Python AST) | Stays until `callees` from Codalu feeds the honesty graph and the task text (section 6.7), then goes. |

### 4.3 Changed

- **Outlines** come from Codalu's `outline` on the old and the new view, not from a
  language server. This is the first production use of Codalu and the lowest-risk one: an
  outline can't hide a caller. `OutlineUnit` moves from `navigator.py` to `unit_texts.py`.
- **Two more users of `NavigatorIndex`** move to Codalu before it's deleted. The honesty
  graph gets its index from `_navigator_for` (`session/honesty_states.py`); it takes callers
  from the service instead. `calu.dependents` maps a word-search hit in a non-Python file to
  its enclosing unit with `units_around`; it takes the unit from Codalu's `outline`, whose
  entries carry `line` and `end_line`. Otherwise the fallback would lose its unit names for
  TypeScript and Rust.
- **`calu doctor` and the start-up warnings** report the Codalu binary first (found, version,
  mode) and the language servers only as the type oracle's optional helpers.
- **The edit checker's rule** on breaking a language server also covers the Codalu binary,
  its settings and inline `# codalu: implements` comments added to dodge a review.

### 4.4 A regression we accept, and its limit

For languages Codalu doesn't parse yet (Kotlin, Java, C#, C and C++, Go), removing the
language-server stage means hits go from "confirmed or dismissed by a server" back to "word
search plus judge", and files in those languages are judged whole because no outline
exists. That's slower and noisier, never less safe: the search over-reports. The fix is a
Codalu adapter per language, which may itself sit on a native tool or language server
behind Codalu's adapter interface (DESIGN_FINAL.md section 8). We don't keep or rebuild the old
stage in Calu for them: one code path is worth more than interim precision in languages
we'll cover properly later.

### 4.5 Cleanup order

1. Delete `cbm.py`, its test and fake.
2. Move `OutlineUnit` to `unit_texts.py`.
3. Land the Codalu service and switch outlines, the honesty graph and the
   fallback's enclosing units to it (phases 1 and 3 in section 8).
4. Only then delete `NavigatorIndex`, the three settings and the server warm-up, in one
   commit with their tests (`test_refindex_per_checkout.py` shrinks, `test_refindex_lsp.py`
   keeps the client tests).

Steps 1 and 2 are safe today. Step 4 waits for step 3 so that per-unit review never loses
its outline source in between.

All four steps are done (2026-12-18). The appendix "Build notes" says where step 4
departed from the tables above: `_follow_command_changes` stayed, and neither `calu
doctor` nor the start-up warnings report language servers.

---

## 5. Target picture

```
 session (one per conversation)                 per checkout or worktree
 ───────────────────────────────                ─────────────────────────────────────────
  edit gate ──┐                                  CodaluService
  unit review ┼──► _judge_dependents ──────────►   worker: codalu serve (confined,
  human saves ┘        │                                   as the session's user)
                       │                           ViewLedger:  judged ──► present
                       │                           scopes, exclusions, search roots
                       │                           protocol verdicts (bound / unrelated)
                       │
                       │   changes(judged, present) ──► changed contracts, bindings,
                       │                                obligations, matches, unmatches
                       │   impact(judged, present, targets) ──► sites + obligations + gaps
                       ▼
               ┌───────────────┐   reaches ───────────────────────────► add_recheck
               │  site triage  │   covered ──► add_recheck, until an obligation verdict
               │  (6.5)        │               discharges it (6.6, built later)
               │               │   unknown ──► sweep ──► add_recheck
               └───────────────┘   ruled_out ─► audit log only
                       │
                       │  timeout, crash, a file without facts, unsupported language
                       ▼
               SearchIndex + MatchJudge   (the fallback: every surviving hit counts)
```

The core is two new components, `CodaluService` and `ViewLedger`, plus the sweep. With
those three Calu can enforce on Codalu's answers. `ProtocolOracle`, `ObligationLedger` and
`TypeOracle` only make the result cheaper: without them a `covered` site is reviewed like a
`reaches` site and an `unknown` site goes to the sweep. So they're built after `enforce`,
and only where the shadow log shows they pay (section 8).

---

## 6. The design

### 6.1 `CodaluService`: one worker per checkout

Lives in `src/calu/codalu/` : `worker.py` is the process and the JSON-RPC exchange,
`binary.py` finds the program and checks its version, `scope.py` builds the scope, and
`service.py` is the service itself. The adapter sketch `refindex/codalu.py` was the
starting point for the worker; it goes when shadow mode has taken its comparison.

- **One worker per checkout** of a session, keyed like honesty state is today (the main
  checkout and each worktree the session touched). Codalu shares per-file facts by content
  hash inside a worker, not across workers, so we take the memory cost (about 95 MB for
  Calu) in exchange for crash isolation between worktrees. Sessions of one `calu serve`
  process that work in the same checkout share the worker.
- **Start.** Through `calu.refindex.launch.confined`: as the session's OS user, never root,
  without Calu's keys, inside bubblewrap when it's available. The binary is the one named
  by `honesty.codalu.binary`, else the one shipped in the wheel. Nothing else is searched:
  not `$CODALU`, not `PATH`, not the checkout. That's less code than a search order, and
  it keeps a stray or agent-written `codalu` on the path from answering for us.
- **Version handshake.** Before the first start the service runs `codalu protocol-version`
  once as a confined one-shot process and compares the number with the one Calu was
  written for. Codalu raises that number with every change to its requests, its replies or
  their meaning, and a test in `lib/codalu` ties the hash of `codalu schema` to it, so a
  changed request can't keep the old number unnoticed. A mismatch switches Codalu off for
  the session with one warning. Calu never guesses at a different protocol.
- **Scopes.** `open` gets what Calu already computes for honesty:

  | Codalu parameter | From |
  |---|---|
  | `analysis` | Every file of the checkout, from the one function the word search lists its files with (`checkout_files`: `git ls-files --cached --others --exclude-standard`, without nested worktrees). |
  | `judgement` | `analysis` minus what the honesty checks leave out (`HonestyState.left_out`: `honesty.excluded_paths`, `excluded_extensions`, hidden and ignored files). These are the files the word search reads. |
  | `source_roots` | The Python import roots, derived from the judged files alone: the first directory above a file that holds no `__init__.py` (`calu.codalu.scope.import_roots`). |

  The scope names every file one by one, so a file added or removed changes it. Codalu
  refuses an overlay for a path outside `analysis`, and a disk refresh doesn't see a file
  the list lacks. So the ledger lists the files again before every batch and opens the
  checkout anew when the list changed (section 6.2).

  Sharing the file list has a reason beyond less code. If Codalu's scope came from its
  own heuristics, a file could fall out of it (a `git init` in a subfolder, an edited
  ignore rule) and Codalu would report no gap, because it never knew the file. With one
  list the fallback and Codalu can't disagree about what the project is, and the sketch's
  `discover_excludes` isn't needed. A file the honesty checks leave out, such as Calu's own
  minified `src/calu/web/static/pane/pane.js`, is still read, so imports and types resolve
  through it, and no user is reported in it.

  Two parameters aren't passed yet. `search_roots` (the project's `site-packages`) made
  the open of Calu's own checkout take 32 s where it takes 2 s without, and every disk
  refresh 1.4 s where it takes 0.06 s; it waits for Codalu's dependency loading to get
  cheaper. `projects`, which a checkout with several Rust crates needs for exact
  `crate::` paths, waits for a project that needs it. Without either Codalu answers
  `unknown` more often and never `ruled_out` wrongly.
- **Failure rule.** A request ends in one of three ways, and two of them mean *this
  answer is incomplete*, so the batch goes to the fallback:

  | Outcome | Exception | The worker |
  |---|---|---|
  | No reply: a timeout (60 s per request), a crash, a worker that wouldn't start | `CodaluLost` | is stopped; the next request starts another one |
  | A JSON-RPC error, such as "unknown file" for a language without an adapter | `CodaluRefused` | goes on; its views are intact |
  | No usable program at all: missing, or another protocol version | `CodaluUnusable` (a `CodaluLost`) | is never started |

  Coverage gaps are handled per file (section 6.3). The service never returns an empty
  success. Each start of a worker raises a **generation number**. Views die with the
  worker, so each session's `ViewLedger` rebuilds its views when it sees a new generation
  (section 6.2). A session switches its checkout to the fallback for the rest of the run
  after two requests of its own got no reply; a neighbour's failure doesn't count, and
  neither does a refused request.
- **Cancellation.** The worker is synchronous (one request line, one reply line) and may be
  shared, so a stopped review (`honesty.review.stop`) doesn't kill it. For a query the
  caller stops waiting and the reply is discarded when it arrives. Requests take 21 to
  139 ms, so that costs nothing. A request that makes or frees a view (`open`, `view`,
  `release`) is waited for, otherwise a view would stay in the worker that nobody knows of.
  Only the request timeout kills the worker.

### 6.2 `ViewLedger`: which state is "old"

Codalu compares two views; Calu has to say which two. The honesty state already has the
right notion: the **settled content** of each file, the content at which all its units were
last judged. So:

```
  judged view   = the checkout with every file at its settled content
  present view  = the checkout on disk now (or with an overlay, at the edit gate)
```

`ViewLedger` (`src/calu/codalu/views.py`) holds one view, the present one, and makes every
other view from it for as long as a batch needs it:

```
  present()             the disk now: refreshed, or opened anew if a file was added or removed
  derived(base, files)  `base` with some files replaced or removed, freed when the caller's
                        `async with` block ends
```

- **The judged view is derived, per batch.** It is the present view with the judged text
  of each file that differs from it: `derived(present, {path: judged_text})`. The honesty
  state knows those texts, so the ledger keeps none. For a clean checkout the overlay is
  empty and both views are the same.
- **The judged text of a path** is one function, because the honesty state doesn't keep
  every settled text. `HonestyState.settled` holds hashes; the text is kept in
  `_settled_text` only while the file differs from it, and `settle_moved` drops texts
  beyond `texts_kept`. So the function returns the kept settled text, else the baseline
  text from the trusted commit when its hash is the settled one, else "absent" (`null` in
  the overlay) for a file with no earlier content. If the settled hash is known and no text
  with that hash can be had, the batch is incomplete and goes to the fallback.
- **A file settles only after the batch that covered its content was applied**, by Codalu
  or by the fallback. This is an order the session keeps, not a flag in the ledger: the
  judged view follows the honesty state, so the state mustn't move first. Without the
  rule there's a silent miss: a file whose only change is a re-export or a base-class swap
  would settle as soon as its units are judged honest, and if the batch for that binding
  change was dropped or timed out meanwhile, the next `changes(judged, present)` would be
  empty and the callers would never be asked for.
- **A file deleted since it was judged** is in the judged view and not on disk. Codalu
  refuses an overlay for a path outside its scope, so the caller names such files in
  `present(also=...)` and the scope holds them. The same goes for a file an edit is about
  to create.
- **Outlines don't need the judged view.** Per-unit review outlines the exact two texts
  the review read (`file.text`, `file.earlier` in `_unit_plans`), which needn't be the disk
  content. It derives one throwaway view per text, takes the outline and lets it go.
- **With `honesty.judging = "edits"`** nothing settles, so the judged view would never
  advance and `changes` would grow for the whole session. In that setting `changes` isn't
  used: `impact` runs on the contract changes the gate found, against the present view.
- After a write: `present()` refreshes from disk (9 ms on Calu when little changed).
- At the edit gate, before the write: `derived(present, {path: text_after})` gives the
  view the edit would produce, without touching disk.
- After a worker restart (a new generation): the ledger drops its view and the next
  `present()` opens the checkout again. The judged texts come from the honesty state, so
  nothing depends on the worker's memory. This is why Codalu's persistent cache isn't a
  prerequisite.
- Stacked edits `A -> B -> C` are handled by construction: the judged text stays at `A`
  until a review settles something.
- Before a result is applied, the caller calls `present()` again and compares the view id.
  If a write arrived meanwhile, the result is dropped and the batch runs again. This is
  the same rule per-unit review follows today.
- A caller holds `ViewLedger.lock` for a whole batch. `present()` frees the view it
  replaces, so a second task that refreshed in between would take the first one's views.
- Before a commit is certified under `enforce-commit` or `enforce`, the refresh uses
  `full_hash: true`.

### 6.3 Inside `_judge_dependents`

Today the function takes contract changes and asks an index for referrers, one unit at a
time. With Codalu a batch looks like this:

```
 1. present = ledger.present(checkout)        judged = ledger.judged(checkout)
 2. delta   = changes(judged, present)
 3. targets = contract changes Calu already holds        (the gate's, the checker's)
            ∪ delta's changed units whose contract parts differ
            ∪ delta's changed bindings                   (re-export, base class, param type)
 4. Calu decides which changed contracts changed in meaning (existing checker question);
    changed bindings skip this step and always count
 5. reply   = impact(old=judged, view=present, targets)
 6. files without facts  ──►  word search on those files, hits added   (rule below)
 7. triage reply.sites                                   (6.5)
 8. add_recheck(...) for the owners that survive triage
 9. mark the delta's files as applied in the ledger      (6.2)
```

Once the oracle and the obligation ledger exist, step 7 also feeds them the reply's
obligations, matches and unmatches (sections 6.4 and 6.6).

Rules that keep this honest:

- **One hop.** A batch never follows callers of callers. If judging a caller changes the
  caller's own contract, the next batch picks that up. That's Calu's present rule too
  (`UnitLedger.to_follow`).
- **Targets Codalu doesn't know** (a file it can't parse, a language without an adapter)
  go to the fallback. The decision is per target, so a Kotlin file in a Python project
  doesn't switch the project to word search.
- **Gaps are handled per file.** Nobody can know that a file Codalu couldn't read is
  unrelated to a target: the agent leaves files half-written all the time, and a shell
  script or a TOML file can name a Python function. So for every file in scope that Codalu
  has no facts for (a parse error, a language without an adapter), Calu runs the word
  search for the targets' names on those files only and adds the hits to the batch. A gap
  that names no file (`path: null`) sends the whole batch to the fallback. The files
  without facts are the files a gap names plus the files of the shared list that Codalu
  didn't index: a file in a language without an adapter produces no gap, Codalu just
  skips it. A gap path that starts with `@deps/` names a dependency's declaration outside
  the checkout and takes no word search. This replaces the sketch's
  `_is_blocking_gap`, which guesses from the gap's text.
- **Decorators.** A site of kind `decorate` carries `on_definition`. The unit to judge
  again is the decorated one, since the decorator's new behaviour applies to every call of
  it, and also the module's import-time code that owns the site.
- **Config owners.** A Hydra `_target_` site has no code unit; its owner is `(file, key
  path)`. Calu records the config file's top-level unit for review and shows the key path in
  the task.
- **The interface grows.** `ReferenceIndex.referrers` returns places. Triage needs the
  answer, reason, kind, owner and expression span of each site, so `_judge_dependents` calls
  the service directly when Codalu is active and uses `ReferenceIndex` only for the
  fallback and for shadow comparison.

### 6.4 `ProtocolOracle`: asking the model whether a class is meant to be a protocol

A new checker agent, in `src/calu/checkers/protocol_oracle.py`, with shipped instructions
`defaults/checkers/system/protocol-oracle.md`. It runs on the reviewer's model
(`honesty.reviewer_model`) through the same bounded-run path as the other checkers.

**When it's asked.** Whenever `changes`, `impact` or `bindings` returns a pair in
`protocol_matches` that has no cached verdict. Pairs are batched (up to 8 per request) and
asked in the background; a batch in flight doesn't block a review, because a pending match
already makes its sites `covered`-pending, which Calu reviews like `reaches` (below).

**What it sees**, per pair, fetched with `unit` from the view:

- the protocol: name, doc comment, each required method's signature and doc comment;
- the class: name, bases, doc comment, and for each matched method its signature and doc
  comment (not the bodies);
- up to three places where the protocol is used as a parameter or field type, with the
  owner's signature and doc comment, so the model sees what role the protocol plays;
- up to three places where the class is constructed.

**What it answers**, as structured output:

```
verdict: "bound" | "unrelated" | "unsure"
reason:  one sentence, shown to people and stored
```

The question is about intent: *would the authors pass an instance of this class where this
protocol is asked for?* It is not "do the signatures fit" (Codalu already established
that) and not "is the implementation correct" (that's the obligation's conformance check).

**How verdicts are applied.**

| Verdict | Effect |
|---|---|
| `bound` | Added to `declared_bindings`. The obligations `C.m <= P.m` appear and go to the `ObligationLedger`. |
| `unrelated` | Added to `excluded_bindings` only once exclusions are switched on (see the asymmetry below). Until then the pair stays pending. |
| `unsure`, an error, a timeout | The pair stays pending. Pending never rules anything out. |

**The asymmetry.** A wrong `bound` costs one unnecessary conformance check. A wrong
`unrelated` turns sites into `ruled_out` and can hide a caller. So the two verdicts don't
get the same trust:

- `bound` is applied from the first day the oracle runs.
- `unrelated` is recorded and counted, and applied only when `honesty.codalu.exclusions` is
  on. That setting starts off and is switched on per project after shadow data shows no
  caller hidden by an exclusion. The sketch already has this switch ("off until oracle
  validated").
- Codalu's own backstop stays: a direct typed hand-over of a `C` as a `P` binds the pair
  whatever the cache says.
- You can see and overturn every verdict. From the first phase that has the oracle,
  `calu codalu verdicts` lists them with their reasons and sets or clears one; the editor's
  honesty view gets the same later. `# codalu: implements P` in the source overrides an
  `unrelated` permanently.

**Asking the coding agent instead (optional, off by default).** The session's main agent
wrote the code and often knows the intent better than a reviewer model reading two
docstrings. So `honesty.codalu.oracle_asks_agent` can route a pending pair to the agent as a
question in its next turn, with a small tool to answer `bound` or `unrelated` plus a reason.
The catch is that the agent is the party being checked: an agent that wants a caller left
alone could answer `unrelated`. So an agent's answer is treated like the agent's code, not
like a verdict. `bound` is applied (it only adds checks). `unrelated` from the agent is
recorded as a claim and goes to the reviewer model with the agent's reason attached; only
the reviewer's agreement makes it an exclusion. We build this after the plain oracle works,
if at all. The reviewer then reads the checked party's own reason, which is acceptable
under the aim stated in section 6.9 and is the reason the option stays off by default.

**Cache.** Table `protocol_verdicts` in Calu's database, keyed by project and
`(provider class id, protocol id)`, storing the verdict, the reason, the model, and the
content hashes of the class's and the protocol's defining files at the time. An entry is
valid while both hashes still match what the view reports for the pair; `changes` naming
either unit as changed, or a `protocol_unmatch` for the provider, invalidates it. Verdicts
are per project, shared by its checkouts and worktrees, and survive sessions. That's what
keeps the count at "19 for Calu" and not "19 per session".

**Pending matches during a review.** While a pair is pending, a `covered` site that depends
on it is not skipped and doesn't go to the sweep either: its owner is reviewed, like a
`reaches` site. Codalu has shown that the site can dispatch to the target, so there's
nothing for the sweep to dismiss, and a sweep that reads `d.draw()` on a `Drawable` would
be tempted to say "that's `Drawable.draw`, not `Circle.draw`". That would be an
`unrelated` verdict on two lines of context, without the gate exclusions have. This is
also how Calu treats every `covered` site before the oracle exists.

**Unmatches.** For a `protocol_unmatch(C, P)` whose pair was `bound` or pending, Calu
records one "to judge again" entry on the class `C` with the cause "no longer fits `P`",
and the review task for it gets the selectors of `C` (where it's constructed, passed,
stored) from `impact(..., selectors=true)`. For an `unrelated` pair the unmatch only
invalidates the cache entry.

### 6.5 Site triage: what happens to `unknown`

The measurement in section 2 says a third of the targets carry `unknown` owners, sometimes
hundreds. Two steps run in order, and neither may drop a site without a recorded reason.

```
  unknown sites of one target
        │
        ▼
  (a) drop what's decided anyway                     free
        │
        ▼
  (b) the sweep: ONE listing of all remaining        one model call per target,
      sites, grep-style, judged in one go            whatever the number of sites
        │   dismissed groups ──► recorded with the model's reason
        ▼   everything else
  owner goes to add_recheck
```

- **(a)** An owner with any `reaches` or `covered` site is reviewed anyway, so its
  `unknown` sites need no triage.
- **(b)** is the part that makes hundreds of sites affordable.
- **Annotations are trusted the way Codalu trusts them.** A `ruled_out` that rests on an
  unchecked annotation or a cast stays `ruled_out`; Codalu marks it with a claim, `lint`
  lists the claims, and the shadow log counts how many dismissals rest on one. Treating
  them all as `unknown` would push most typed code into the sweep.

If the type oracle of section 7 is built, it runs between (a) and (b).

**The sweep.** Think of what you do yourself after changing a method that's used in two
hundred places: you don't open two hundred files. You grep, skim the result, and most of it
falls away in groups: "these are all `dict.get`", "these are the socket's `connect`", "this
block is the one I have to look at". The context you need for that is a couple of lines per
hit and the name of the function the hit sits in. So that's what the model gets, all at
once:

```
Target: calu.db.connection.open_stored
  async def open_stored(url: str, role: str = "user") -> Db
  "Open the stored database with the login of `role`. ..."
Changed: now also runs pending migrations when role is "db-admin".

── cannot establish destination of <x>.connect ── 9 sites ─────────────────────────
src/calu/cli.py · _server_peer(path: Path) -> int | None
  [s1]  3581-    probe_socket = socket.socket(socket.AF_UNIX)
        3582:    probe_socket.connect(str(path))
        3583-    return peer_uid(probe_socket)
src/calu/ide/question_engine.py · open_session(options) -> Session
  [s2]   88-    client = ClaudeSDKClient(options)
         89:    await client.connect()
         90-    return Session(client)
...
── unresolved member on ? ── 3 sites ──────────────────────────────────────────────
...
```

How the listing is built:

- **Grouped** by Codalu's cause with the expression normalised (`<x>.connect`), then by
  file, then by owner. Each owner is named once with its signature line, so the model knows
  which unit a hit belongs to without opening the file.
- **Two lines either side** of each site, with the site's own line marked. Hits whose context windows overlap share one block.
- **Every site has an id** (`s1`, `s2`, ...). Ids are how the model refers to sites and how
  Calu maps the answer back.
- **The target's contract, before and now**, sits on top, with the checker's one-line
  statement of what changed in meaning. Without that the model can't tell which uses matter.

What the model answers, as structured output:

```
dismiss:  [ { sites: ["s1", "s4-s9"], reason: "socket and SDK client connect, not open_stored" }, ... ]
```

- **Whatever isn't dismissed is kept.** The model never has to list what it keeps, and a
  site it overlooks stays in review. An empty answer keeps everything. There's one
  request and no round for more context: a site the model can't decide from the listing
  is kept.
- **The only ground for a dismissal is identity**: the code at this site doesn't use the
  target. "It uses the target but this change doesn't affect it" is the reviewer's
  question about the owner, not the sweep's, and it would make a dismissal depend on the
  change. The header still shows what changed so the model knows which member or
  behaviour to look for.
- **A dismissal needs a reason**, stated once per group and recorded with every site in it.
- The sweep runs on the reviewer's model (`honesty.reviewer_model`), not the small judge
  model. It's one call that decides for many sites, so it should be the stronger model.

Size. Two hundred sites at five lines each is about a thousand lines, which fits one
request comfortably. If a listing passes 200,000 characters, it's split along its cause groups and then along directories into several
requests that each see the full target header. Sites are never dropped to make it fit. Only
past a hard bound of 5,000 sites for one target does Calu stop: it records the target as
"users not established" and the affected files go to the next whole review, which is what
the fallback does today when a search returns too many hits. That record is an open state
that blocks certifying a commit, like a mark, so inflating the site count buys nothing.

Keeping it honest:

- **Cache, in memory only.** Dismissals are remembered for one pair of judged and present
  view, so a batch that runs again after a dropped result doesn't ask twice. Nothing is
  stored across views: a dismissal can rest on context outside the site's file, which no
  key of ours would capture.
- **Audit in shadow mode.** Every dismissed owner is compared with what the word search
  found, and a small sample of sites that both the sweep and the search's judge dismissed
  goes to the reviewer model with the whole file. The second part matters because errors
  the two judges share are invisible to the comparison.
- **No dismissal by position.** The model must dismiss by what the code at the site is, as
  its reason shows. The instructions say so, and a reason that only says "unlikely" or
  "too many" doesn't count: Calu keeps those sites.

Two follow-ups this opens:

- The same listing is a better judge for the **fallback's word-search hits** than ten
  sites per request. Once the sweep has shadow numbers, `MatchJudge` can be replaced by it
  there too.
- **`construction through value`** is the largest cause on Calu (2,699 sites, from
  `cls(...)` and factories). Most of those sites are the same few generic construction
  helpers hit by every constructor, which a sweep dismisses or keeps in one group. It still
  wants a fix in Codalu, since the type of the class value is often known.

  Measured on 2026-12-18 for one constructor whose signature accepts any call
  (`LoginRefused.__init__`, 664 such sites): the sites are calls through any value that
  could hold a class, not only `cls(...)`. 8 of the 664 are `cls(...)`.

  | The called value | Sites |
  |---|---|
  | An attribute of `self` (`self._run(...)`, `self._emit(...)`) | 273 |
  | A local name, a closure's name or a module-level name | 187 |
  | A parameter annotated with a type alias or `Any` (`Runner`, `EventSink`; `Any` 39) | 119 |
  | A parameter annotated `Callable[...]` directly | 66 |
  | A parameter without an annotation | 16 |
  | An attribute of another object | 3 |

  Many of these values are declared `Callable[[...], R]`, directly or through an alias.
  A class is itself a callable that returns its instance, so such a value can hold class
  `C` only if an instance of `C` is an `R`. Codalu's annotation resolver dropped the
  arguments of `Callable` (`resolve/types.rs`, `annotation`), so `R` was gone when
  `impact` decided.

  A first, narrow fix is built (2026-12-18). The resolver keeps `R` on a Python library
  `Callable` when every arm of `R` is `None` or a built-in type (`str`, `bool`, `int`,
  the built-in containers). `impact` then answers `ruled_out` with the reason "callable
  returns None" for a call through such a value, if every class that would run the
  constructor is an ordinary class of the project: no base outside the project, no
  metaclass, no decorator (`callable_cannot_construct`). Everything else stays
  `unknown`: a return type that is a class, `object`, `Any`, an awaitable or a type
  variable, a `Callable` without arguments, and every class with a base Codalu hasn't
  read, since such a base could be a `str`.

  | Constructor on Calu's checkout | Such sites before | Ruled out now | Left `unknown` |
  |---|---|---|---|
  | `ClaudeEngine.__init__`, `DatabaseArcStore.__init__` | 287 (the count was taken before later commits added a few) | 63 | 227 |
  | `HonestyShared.__init__` | 239 | 58 | 181 |
  | `LoginRefused.__init__`, `DiffScreen.__init__`, `RpcError.__init__` (a base outside the project: `Exception`, Textual's `Screen`) | 664 | 0 | 669 |

  So the fix removes about a fifth of these sites for a class of the project alone, and
  none for a class with an outside base. The sweep reads the rest.

  Two wider rules followed the same day (`View::callable_cannot_construct`,
  `nominal_python_class`):

  | Arm of the declared return type `R` | A call through the value can construct class `C` |
  |---|---|
  | `None` or a built-in type | never |
  | a class whose ancestors are all known | only if the arm is `C` or an ancestor of `C` |
  | anything else (`Any`, `object`, a protocol, a type variable, an awaitable, `type[...]`, a class with an unknown base) | not known: the site stays `unknown` |

  - **A return type that is a class.** `annotation` keeps `R` when every arm is `None`,
    a built-in type or a class Codalu has read.
  - **`Exception` and its kin.** A class may inherit from Python's built-in exception
    classes and still have "all ancestors known": an exception is no `None`, no `str` and
    no instance of a project class. An exception class of a library (`psycopg`'s, `json`'s)
    stays unknown, as does every other outside base.

  `C` stands for every class whose construction runs the queried constructor, so a
  subclass that is also an `R` keeps the site `unknown`. The scenario
  `python/callable_return_class` has that case: `Both(Plain)` becomes
  `Both(Plain, Shape)`, and a value that returns a `Shape` is no longer ruled out for
  `Plain.__init__`.

  Measured on Calu's whole checkout (git's file list) with the program before and after
  the two rules:

  | Constructor | Sites through a value | Ruled out before | Ruled out now |
  |---|---|---|---|
  | `ClaudeEngine.__init__`, `DatabaseArcStore.__init__` | 366 | 66 | 66 |
  | `HonestyShared.__init__` | 344 | 72 | 96 |
  | `RpcError.__init__` (base `Exception`), both classes of that name | 870 | 0 | 166 |
  | `LoginRefused.__init__` (base `psycopg.OperationalError`), `DiffScreen.__init__` (Textual's `Screen`) | 870 | 0 | 0 |

  A class below `Exception` now loses the same fifth as an ordinary class. The return
  type that is a class adds little: few values on Calu are declared to return one. Four
  in five such sites are called through a value without a `Callable` declaration (an
  attribute of `self`, a local name, a parameter typed `Any`), and no rule on
  `Callable` reaches them. The sweep reads those.

  **Three wrong answers of these rules, found by a review the same day, and what the
  rule refuses since.** Each was reproduced with the program: a site answered `ruled_out`
  although the call could construct the class.

  | Case | Why the rule was wrong | Since the fix |
  |---|---|---|
  | `class Made: def __new__(cls) -> Shape` | Calling `Made` returns what `__new__` returns, so `Made` fits a value declared to return a `Shape`. | A class with a `__new__` of its own, defined or assigned in its body, is not "created the plain way": never ruled out. |
  | `Base` defined in both branches of an `if`, once below `Shape`; `class Chosen(Base)` | Codalu took the first definition for the base. | A class whose name has a second definition has no known ancestors: never ruled out, as a class or as an arm of `R`. |
  | `from errors import *`, where `errors` has a class `TimeoutError` of its own; `class RetryTimeout(TimeoutError)` | Codalu does not resolve a Python wildcard import. The base kept its bare name and was taken for Python's own exception. The same import can hide a subclass: `class Both(TimeoutError, Shape)` runs `AppError.__init__` and is a `Shape`. | With a wildcard import in any Python file of the project, this rule rules nothing out. |

  The scenario `python/callable_return_unsure_class` has the three cases. Its two states
  differ in one import line of one file, and the answers for a class of another file
  change with it.

  The third refusal is wide, and it costs Calu's own checkout the whole rule at present:
  two fixture files below `lib/codalu/test-scenarios` have a wildcard import, and a
  session's view holds every file of the checkout. Measured again after the fix, the
  three constructors of the table above have 0 sites ruled out by a `Callable`'s return
  type (876, 350 and 366 sites through a value). A project without a wildcard import
  keeps the numbers of the table. The narrower condition would need Codalu to resolve a
  wildcard import of a module it has read; then the base has its real name and the
  refusal can go. That is not built. Until then these sites go to the sweep, which costs
  lines in one model request and no correctness.

  A condition between the two was considered and not built, because it rests on
  reasoning about what Codalu does not model. A wildcard import changes only the names
  of its own file. So it can mislead this rule in two ways: a class defined in that file
  has uncertain bases, and a `Callable` annotation written in that file may name
  something else. A file that re-exports with `from .x import *` and defines no class,
  the usual `__init__.py`, would then not switch the rule off. Whoever builds it has to
  check, with scenarios, what Codalu resolves through such a re-export when two wildcard
  imports of one file export the same name.

### 6.6 `ObligationLedger`: judging `impl <= declaration` once

A `covered` site may be skipped only while its obligation holds a passing verdict. Calu has
no such notion yet; the closest thing is the honesty checker's protocol-mismatch warning.

- **Store.** Table `obligations` in the database: `(implementation unit, declaration unit)`,
  the `check` kind Codalu reported (`conformance`, `compatibility`, `potential`), the
  verdict (`conforms`, `violates`, `open`, or none), and the content hashes of both units'
  own texts at the verdict.
- **When one is judged.** When it appears in `changes`, when either endpoint's contract
  changes, and when a `covered` site relies on one that has no valid verdict.
- **Who judges.** A new task kind in the per-unit reviewer (`UnitTask` with both contracts
  and the implementation's own text): *does the implementation keep what the declaration
  promises?* Three answers, as in Codalu's spec. `violates` leaves a mark on the unit whose
  edit broke the agreement; Codalu's `conflict_unit(changes, obligation)` names it when
  that's unambiguous, otherwise the mark goes on the implementation. `open` means the
  declaration doesn't speak to the changed behaviour, so Calu asks `impact` again with
  `selectors: true` and reviews the units that chose this implementation.
- **No verdict, no discharge.** A missing, stale or `unsure` verdict means the owners of
  the `covered` sites that lean on it are reviewed, like `reaches`. They never go to the
  sweep (section 6.4 says why).
- **Undocumented declarations.** Codalu returns selectors automatically when the
  declaration has no documentation at all, because a bare signature promises nothing.
- **Conventions.** For `__eq__`, `__hash__` and friends Codalu emits a convention
  obligation and no sites. Calu doesn't store those; the honesty checker already judges
  surprising special methods on the unit itself.

This is the largest new piece of review behaviour. In principle it's where cost drops the
most, since a base-class method with a hundred callers costs one check. On Calu's own code
we don't have the number to back that: the sample had 26 `covered` sites against 682
`reaches`. So the ledger and the oracle are built after `enforce`, when the shadow log
shows how many reviewed owners were `covered` on a real project.

### 6.7 What the reviewer gets from Codalu

This section isn't part of the core and comes after `enforce` (phase 6). Outlines are the
exception: they're phase 3. The first row of the table below is built since 2026-12-18
(`calu.codalu.lookups.uses`, `codalu_link._uses`, `calu.checkers.unit_check.UnitUses`), in
every mode but `off`: the task of a judged unit ends with the contracts of what it calls.
A definition in a file the request shows in full is only named, long contracts are cut,
and the expressions Codalu didn't resolve are named so the reviewer knows what the list
leaves out. The read tools of the last paragraph aren't built.

Per-unit review exists so the checker doesn't read whole files. Three things it asks for
today by reading and grepping come straight from the view:

| Reviewer need | Source |
|---|---|
| The contracts of what a unit calls | `callees(view, unit)`: signature and doc comment of each resolved definition. Calu puts them in the task text up front. |
| A unit's own contract and text | `unit(view, id)` plus the own text from the outline. |
| A file's outline | `outline(view, path)`. |

They also become read tools of the checkers (`contract_of`, `callees_of`, `callers_of`,
`outline`) in `src/calu/checkers/tools.py`, logged like the existing ones. `callers_of`
returns Codalu's sites with their answers, so the model sees `unknown` as unknown. Once
these feed the honesty graph too, `calu.callees` goes.

### 6.8 Modes and settings

> **Shadow mode is gone** (2026-12-22, requirement 125, D359). `enforce` is the default, the
> module `calu.codalu.shadow`, `calu codalu shadow` and the table `codalu_shadow` are removed
> (migration 0017). The text about shadow mode below, in section 8 and in the build notes says
> how the two were compared until then.

One setting decides how much Codalu is trusted.

| `honesty.codalu.mode` | Outlines | Users of a changed unit |
|---|---|---|
| `off` | none: files are judged whole | search + judge |
| `outline` (added 2026-12-18) | Codalu | search + judge; Codalu isn't asked |
| `enforce` (the default since 2026-12-22) | Codalu | Codalu, with the fallback on failures and for files without facts |

`off` is also what a session gets when the binary is missing or the handshake fails. There
are two settings, `honesty.codalu.mode` and `honesty.codalu.binary`. The sweep's sizes and
the request timeout are constants until a project needs another value.
`honesty.codalu.exclusions` arrives with the protocol oracle.

In shadow mode Codalu touches nothing in the enforcing path. In particular it isn't put
into `CombinedIndex`'s `fast` slot, where it could dismiss a hit of the enforcing search.
`codalu_link._shadow` asks Codalu after the unchanged search and judge have answered, and
a row that can't be stored is logged and doesn't count against the session's store.

**Shadow log.** One row per changed unit in the table `codalu_shadow`
(`calu.codalu.shadow.ShadowRow`): the unit, the units each side would send to review,
Codalu's answer counts and `unknown` causes, coverage gaps, pending matches and both
latencies. The two sides are compared unit by unit, because a unit is what gets judged
again:

| In the row | Meaning |
|---|---|
| `search_only`, "ruled out" | The search found the unit, and Codalu saw a site there and decided it uses something else. |
| `search_only`, "defines the name" | The search hit the definition line of a unit with the changed unit's bare name. |
| `search_only`, "no site" | The search found the unit and Codalu has no site in it at all. These are looked at first. |
| `codalu_only` | Codalu would send the unit to review and the search didn't find it, such as a caller through an alias in another file. |
| `codalu_unknown_only` | Units Codalu would send to review on `unknown` sites alone: the sweep's work. |

**What a miss is.** A miss is a true user of the target that Codalu or the sweep dropped
without a gap, whatever the reviewer then said about its honesty. Counting only owners
the reviewer marked dishonest would prove little, because rechecked callers are rarely
dishonest and "no miss in 200" would hold even with a few percent of users dropped. So
every unit in `search_only` is looked at and explained: either the search's hit was no
real use, or it's a miss. `calu codalu shadow --explain` lists them.

**When to switch to `enforce`**, per project and language. These are what we look at, not
a fixed bar. `calu codalu shadow` prints them; whoever owns the project decides, and the
switch is one setting that can be turned back.

1. No miss in the shadow log, ideally over 200 or more changed contracts from live
   sessions, and no unexplained row.
2. Codalu's runtime trace check passes on the project's test suite where one exists.
3. The measured reviewer workload (owners judged per changed contract, model calls per
   batch) is lower than the search's. If it isn't, enforcing gains nothing.

### 6.9 `doctor`, packaging, security

- **Packaging.** The wheel ships a prebuilt `codalu` binary per platform (manylinux x86_64
  and aarch64 first) under `calu/_bin/`, the only place looked at besides the setting.
  `install.sh` and the dev container build it with the pinned toolchain
  (`rust-toolchain.toml`, 1.98.1) when no prebuilt binary fits. A development checkout
  points `honesty.codalu.binary` at `lib/codalu/target/release/codalu`. The build in
  `install.sh` comes first; the prebuilt wheels are needed once a project outside this
  repository enforces.
- **`calu doctor`** reports: binary found and where, schema match, a cold open of the
  directory with its time, file and unit counts, coverage gaps by cause, and which of the
  project's languages Codalu parses. Start-up warnings name a missing binary only when the
  mode needs it.
- **Security, and what we don't aim for.** The worker reads agent-written code, so it runs
  as the session's user, confined, without keys, and writes nothing. Calu passes it only
  checkout-relative paths and never follows a path from a reply outside the checkout.
  That part protects Calu and isn't negotiable. The answers are a different matter. We
  don't try to make honesty proof against a malicious agent. Static analysis can't be:
  reflection, or a function name put together from strings, defeats it. Such an agent
  would also have to hide its reasoning and its edits from the other checkers and from
  Claude's auto-mode classifier. The aim is that getting a change past review takes
  deliberate thought, and that a careless agent never does it by accident. So the agent's
  levers on Codalu's answers (inline `# codalu: implements` comments, annotations that
  claim more than is known, edits to ignore rules and exclusion settings, a misleading
  comment next to a call site) get one rule in the edit checker's instructions and counts
  in the shadow log, and no machinery of their own.

---

## 7. The pointwise type oracle

Codalu deliberately isn't a type checker. Where it can't establish the type of an
expression it says `unknown`, and on Calu that's about 1,170 sites in our sample for
untyped or partly typed receivers alone, plus an unknown share of the 2,191 "cannot
establish destination" sites. A real type checker knows many of these. DESIGN_FINAL.md
section 8 allows exactly one use of it: ask for the **type of an individual expression**,
on the same contents as the view, and feed the answer into Codalu's own rules like a
declared type. Never use the tool's `references` list, and never let the tool decide the
answer.

An earlier `probe_type` did this by copying the project and cold-starting basedpyright for
each expression; it was removed from Codalu for that reason. The design here uses one
long-lived server per checkout and language.

```
  unknown site                        TypeOracle (in Calu)                 Codalu
  ─────────────                       ────────────────────                 ──────
  path, content_hash,   ──────────►   1. server holds the file with
  receiver span                          the view's text for that path
                                      2. hover + typeDefinition at the
                                         receiver's last token
                                      3. map each named type to a      ──► unit(view, location)
                                         Codalu type id                ◄── id, or "not in view"
                                      4. hint = {path, content_hash,
                                         start, end, types | external}
                                                    │
                                                    ▼
                                      impact(..., type_hints=[...])    ──► re-classifies those
                                                                           sites by its own
                                                                           rules (DESIGN §4.2)
```

**The component.** `src/calu/codalu/type_oracle.py`. It uses the kept `LspClient` and the
slimmed `LspNavigator` with two requests: `hover` (already written on `feature/code-index`,
5 ms on Python) and `typeDefinition` (new, same shape as `definitions`). Server discovery,
confinement and the dead-server restart are the existing code.

**Same contents.** The server reads the disk; the view may be an overlay or lag a write.
So for each file the oracle touches it sends the view's text with `didOpen` (`hold`), asks
its questions, and releases the file. It asks only for sites whose `content_hash` equals
the hash of the text it holds. Other files of the project are whatever the server has read
from disk; if the present view differs from disk in any file (an overlay at the edit gate),
the oracle doesn't run for that batch.

**What counts as an answer.** The oracle is strict about what it turns into a hint:

| Server says | Hint |
|---|---|
| A class, or a union of classes, each of which `typeDefinition` locates in the checkout | The Codalu ids of those classes. |
| A class from a dependency | `external`, with its qualified name. Codalu treats it like any dependency type: it never rules out by itself. |
| `Any`, `Unknown`, a partially unknown type, a type variable without a bound, a hover with no type, an error, a timeout over 200 ms | No hint. The site stays `unknown`. |
| The server isn't ready (hasn't reported reading the project) | No hints at all in this batch. |

**What Codalu does with a hint.** It treats it as the declared type of that expression and
runs the member rules of DESIGN_FINAL.md section 4.2. So a hint can produce `reaches`,
`covered` with an obligation, or `ruled_out`, and each answer that rests on a hint carries
`claim: "type_tool"` with the hint's location, the way unchecked annotations are carried
today. A hint may confirm and never dismiss: a `ruled_out` that rests on a hint counts as
`unknown` and goes to the sweep (section 6.5). An annotation is code a reviewer has read;
a hint is the output of a second tool whose completeness we can't check, so it gets less
trust, and one rule is simpler than a switch for it. What the oracle buys is `reaches` and `covered` for sites
that would otherwise sit in the sweep, and a sweep listing where the hinted type can be
shown next to the site.

**What has to change in Codalu.** `impact` takes no types from outside today. It needs one
new optional parameter, `type_hints`, a list of `{path, content_hash, start, end, types}`;
a hint whose hash or span doesn't match a site in the view is rejected with an error, not
ignored. Codalu's TODO removed an earlier `Impact.type_hints`; this brings back the input
side only.

**Cost and order.** Sites are grouped by file so each file is held once. A batch is capped
at 400 sites and 5 s; what's over the cap stays `unknown` and goes on to the sweep.

**Why not ask the server what the call refers to?** It would be simpler, and it's what
Calu's removed stage did. But then the server's resolution, not Codalu's rules, decides the
answer, and we'd be back to trusting a tool whose completeness we can only guess from a
readiness heuristic. Asking for a type keeps one set of rules, and Codalu's `covered` and
obligation logic applies to hinted sites too.

**When we build it.** Last, and only on data. The sweep costs one model call per target
whatever the number of sites, so hints save a call only when they clear every `unknown`
site of a target. The firm share is the 588 "unresolved member on ?" sites, 9% of the
sample; the 581 "on <type>" sites already have a type. We look again after Codalu's fix
for `construction through value` (43% of `unknown`) and with the sweep's numbers. If
untyped receivers then still dominate the targets the sweep can't clear, the oracle is
worth it for Python; for TypeScript and Rust, where the code is typed, it may never be.
Until that decision the language-server client stays in the tree, tested but unused.
That's a cost: about 1,700 lines we'd delete if the answer turns out to be no.

**Which Python server.** basedpyright is in maintenance mode since November 2026, so measure
pyrefly and ty again before building this. Both answered `hover` and `definition` correctly
right after their start (2026-12-25, pyrefly 1.5.3, ty 1.5.0). The present client can't use
pyrefly for anything that rests on having read the whole project: asked at once, it gave 5 of
97 references, and it sends no message when it's done. The client's table therefore still
names basedpyright. The numbers are in `agent/records/notes/python-type-checker.md`.

---

## 8. Phases

Each phase ends with something measurable and leaves Calu working.

| Phase | Content | Done when |
|---|---|---|
| **0. Cleanup, part one** (done) | Delete `CbmIndex`. Move `OutlineUnit`. Mark D343's route superseded in the records. | Suite green. |
| **1. Service** (done, 2026-12-18) | `CodaluService`, `ViewLedger`, the shared file list, the two settings, `doctor`, handshake, failure and generation handling. The binary is named in the setting. Left for later phases: the judged-text function, which comes with its first user in phase 2, and the build of the binary by `install.sh`. | Unit tests with a scripted worker; a live test opens Calu's checkout; kill-the-worker tests show an incomplete answer, never an empty one. |
| **2. Shadow log** (built, 2026-12-18; no live rows yet) | Codalu's answer beside the unchanged search and judge in `_judge_dependents` (`codalu_link._shadow`); the table `codalu_shadow` (migration 0014); `calu codalu shadow`. The honesty graph takes its callers from Codalu. Starts as early as possible, because the 200 changed contracts are the longest wait in the plan. | Rows arrive from live sessions on Calu. That needs the owner's installation: this branch installed, `calu setup` for the migration, the binary built and named in `honesty.codalu.binary`, and `honesty.codalu.mode` set to `shadow`. |
| **3. Outlines** (done, 2026-12-18, except the graph) | Per-unit review takes outlines from a throwaway view of the two texts it read. The fallback's enclosing units come from Codalu. The honesty graph moves with phase 2, which builds the lookup of a unit's users it needs. | On Calu and on the VSCode extension, unit names and own texts equal the language server's outline for every file, or each difference is explained. Measured on Calu's 516 Python files against basedpyright: 514 equal. In the other two Codalu lists a property's setter as a unit of its own (`#2`) and the server leaves it in the class. Codalu took 0.7 s for all outlines, the server 9.2 s. No TypeScript server is installed here, so the extension's files were not compared; they were judged whole before. |
| **0b. Cleanup, part two** (done, 2026-12-18, after `install.sh --with-codalu`; the build notes say what stayed) | Delete `NavigatorIndex`, the reference requests, the warm-up, three settings. `CombinedIndex` shrinks to search plus judge. Until Calu ships the binary, an installation without it would lose its outlines with this cleanup and judge every changed file whole. So the language server stays as the outline source behind Codalu until then. | Suite green; `shadow` is the default where the binary is present. |
| **4. Sweep** (built, 2026-12-18: the sweep, logged in shadow mode and used in enforce mode, and Codalu's fix for a declared `Callable`, section 6.5) | First Codalu's fix for `construction through value`, the largest cause. Then the grep-style listing, its checker agent and instructions, logged in shadow mode. | `unknown` owners per target after the sweep, against the 11.7 mean before; one model call per target in the usual case; the audit's findings. |
| **5. Enforce** (built, 2026-12-18: the lookup for a changed contract, and `changes(judged, present)` for names that mean another unit) | The switch of section 6.8, per project. `covered` counts as `reaches`. | The three things section 6.8 looks at are in good shape, and the project's owner switches. |
| **6. Cheaper, on data** (no part built; the build notes have an offline sample of 2026-12-18 and what it says for each part) | Each only if the shadow log shows it pays: the protocol oracle and the obligation ledger (share of reviewed owners that were `covered` or pending); the reviewer's context and tools of section 6.7; the type oracle (section 7); prebuilt wheels once another project enforces. | Per item: the measured drop in owners judged or model calls per changed contract. |

Phases 2 and 3 are independent and can be built in parallel. Nothing in phase 6 is needed
for soundness, which is why it can wait for numbers.

---

## 9. What Codalu itself has to change

Kept short on purpose; each item is a small, separate change in `lib/codalu`.

Needed for the core:

1. Done: a protocol version number, reported by the binary, that changes with any change
   to requests, replies or their meaning (section 6.1). A test ties the request schema's
   hash to it.
2. Done: every coverage gap names the file it's about, or says that it names none
   (section 6.3).
3. Done: a scope listed file by file is looked up in time proportional to a path's depth.
   Before, a disk refresh of Calu's checkout with git's 2,373 files took 1.06 s; now 55 ms.
4. Done in a first, narrow form: a call through a value declared `Callable[..., R]` is
   ruled out as a construction when `R` is `None` or built-in types and the class is an
   ordinary class of the project (section 6.5 has the rule and the numbers).
5. A way to ask which files a view holds facts for. Section 6.3 needs the files of the
   shared list that Codalu didn't index, and today Calu can only ask file by file
   (`outline` answers "unknown file").

Needed only for phase 6:

6. `protocol_matches` entries carry the protocol's and the class's defining-file hashes, so
   the verdict cache needs no extra `unit` calls for its key.
7. For the type oracle: `impact` accepts `type_hints`; `unknown` sites carry the
   receiver's span separately from the whole expression's; and a lookup from a source
   location to a unit id, which `unit` doesn't offer today (it takes a target only).
8. DESIGN_FINAL.md section 7 says one worker per OS user; it should say one per checkout.
9. Cheaper loading of dependency declarations, so that `search_roots` can be passed
   (section 6.1 has the numbers).
10. Later, not needed for this plan: the persistent cache, and adapters for more languages.

---

## 10. Risks and decisions

**Risks**

- **The tail of `unknown`.** If the sweep doesn't bring the tail down, `enforce` costs more
  than the search. The workload comparison in section 6.8 exists so we find that out in shadow mode.
- **A wrong `unrelated`.** Mitigated by keeping exclusions off by default, by the direct
  hand-over backstop, and by showing verdicts to people. Not eliminated.
- **Two processes disagree about file contents.** The type oracle's server reads disk,
  Codalu reads views. The same-contents rule in section 7 is strict for that reason, and it
  will make the oracle skip batches during fast edit sequences.
- **Memory.** One worker per checkout at about 95 MB each for a project of Calu's size, and
  about 400 MB for a 1,500-file polyglot repository. A session with five worktrees of a
  large project needs a limit; the service should close the worker of a checkout that's
  been idle.
- **Soundness reviews of Codalu aren't closed.** Two earlier reviews
  (`agent/records/notes/codalu-neon-review.md` and its follow-ups) found heuristics used as
  proof for `ruled_out`. Codalu's TODO lists fixes; this plan trusts none of them without
  shadow data.

**Decided by the owner (2026-12-17)**

| Question | Decision |
|---|---|
| Where the model call for a protocol verdict is placed | Calu asks and hands verdicts to Codalu as bindings. Codalu stays without network and keys. |
| How far the cleanup goes | The word search and its judge stay as fallback and shadow baseline; the language-server reference stage goes. |
| Languages without a Codalu adapter | They get the fallback and whole-file judging until an adapter exists. `NavigatorIndex` isn't kept for them. |
| Workers | One per checkout or worktree. |
| Seeing and overriding verdicts | A CLI list first, the editor's view later. Letting the coding agent answer is an option with the limits in section 6.4. |
| Evidence before `enforce` | No fixed number. Ideally 200 changed contracts and no miss; the project's owner decides. |
| Packaging | A prebuilt binary in the wheel, a build with the pinned toolchain as fallback. |
| Many `unknown` sites | One grep-style listing per target, judged in one model call (section 6.5). |
| Pace | Everything here is reversible in git, so the build doesn't stop between phases for a verdict. Whoever builds judges when a phase is good enough and goes on. |

| Threat model | Honesty isn't meant to be proof against a malicious agent (section 6.9). It has to make getting past review take deliberate thought. |

---

## Appendix: review round 1 (2026-12-17)

Four reviewers read the concept for soundness, security, simplicity and implementability.
Each finding was weighed against what it costs in speed, complexity and work. The body
above already has the accepted ones; this is the record of what was decided.

**Accepted**

| Finding | Change |
|---|---|
| The sweep could dismiss `covered` sites that Codalu proved can dispatch to the target | An undischarged `covered` site is reviewed like `reaches` and never enters the sweep (6.4, 6.6). |
| The judged view could advance past a change whose batch never applied | A file enters the judged view only after a batch covering it was applied (6.2). |
| "A gap in an unrelated file" has no sound meaning | Per-file rule: word search on the files without facts (6.3). Removes `_is_blocking_gap`. |
| A miss defined by the honesty verdict proves little | A miss is a dropped true user; every confirmed-then-dropped row is explained (6.8). |
| A stored sweep verdict rests on context its key doesn't capture | The cache is in memory for one view pair; no table (6.5). |
| The sweep judged two questions at once | Dismissal on identity only (6.5). |
| Codalu's scope came from its own heuristics | One file list shared with the word search (6.1). Removes `discover_excludes`. |
| The settled text isn't always kept; `judging = "edits"` never settles | The judged-text function, throwaway views for outlines, no `changes` under "edits" (6.2). |
| Shadow mode put Codalu into the enforcing path | Codalu runs beside the unchanged search and judge (6.8). |
| Kill-to-cancel breaks a shared worker | Discard the reply; a generation number; own failures only (6.1). |
| `schema` isn't a JSON-RPC method and covers requests only | One-shot `codalu schema` plus a protocol version (6.1, 9). |
| Two users of `NavigatorIndex` were missing from the cleanup | The honesty graph and the fallback's enclosing units move to Codalu (4.3). |
| Four modes, ten settings | Three modes, two settings (6.8). |
| The oracle, the obligation ledger, reviewer tools, the type oracle and wheels were built before data | They move behind `enforce`; shadow logging and the sweep move forward (8). |
| The sweep's `look` round, hint-based exclusions, the binary search order | Removed. |

**Noted, not taken**

| Finding | Why not |
|---|---|
| Delete the language-server client now, with the type oracle | The owner asked for the type oracle in the design. The cost of keeping the client is stated in section 7, and it goes if the data says no. |
| Use the sweep as the one judge for the fallback from the start | Shadow mode needs an unchanged baseline to compare against. It's the planned follow-up once the sweep has numbers. |
| Apply a sweep dismissal only when the owner's file equals its trusted baseline | Guards against a planted comment next to a call site. Outside the threat model, and a false comment is itself judged by the honesty review of that edit. |
| Count every `ruled_out` that rests on an annotation or cast as `unknown` | Would push most typed code into the sweep. The shadow log counts claim-based dismissals instead. |
| Refuse a binary the agent's user can write | Outside the threat model. |
| Remove the option that lets the coding agent answer a protocol question | The owner raised it; it stays optional, off, and unbuilt for now. |
| A parse gap made on purpose, a site count inflated past 5,000 | Covered without new parts: files without facts get the word search, and "users not established" blocks certification. |
| An idle limit for workers; overlay views at the edit gate | Not needed until a session with many worktrees, or the gate, shows otherwise. |

---

## Appendix: build notes

Where the build departed from the concept. The body above already says what is built; this
is the record of why. These are the builder's decisions, not the owner's, and all of them
can be turned back in git.

**Phase 1 (2026-12-18)**

| Concept | Built | Why |
|---|---|---|
| The handshake compares the hash of `codalu schema` and a protocol version | The protocol version alone; a test in `lib/codalu` pins the schema's hash to it | The version is defined to change with every request change. A second check of the same thing in Calu would be a constant to keep in step by hand, and one more start of the program. |
| `analysis` is what the word search reads; `judgement` is that minus the honesty exclusions | `analysis` is every listed file; `judgement` is what the word search reads | The word search already leaves the excluded files out, so the concept's two rows named the same set. Reading the excluded files costs little and lets imports resolve through generated code. |
| `source_roots` and `test_roots` from the project layout (`src/`, `pyproject.toml`, ...) | `source_roots` from the files alone: the first directory above a file without `__init__.py`. No `test_roots` | It's Python's own rule, needs no list of layouts, and Codalu uses the test flag for nothing Calu reads. Without any root, 21 of 21 callers of a sampled function came back `unknown`. |
| `search_roots` is the virtual environment's `site-packages` | Not passed | It made the open of Calu's checkout take 32 s and each refresh 1.4 s, with 274 gaps for dependencies of dependencies. |
| The ledger keeps a judged view, advances it file by file, and has one "applied" flag per file | The judged view is derived for each batch from the honesty state's texts; the order "apply the batch, then settle" is the session's | A second copy of "what was judged" would have to be kept in step with the honesty state, also across a worker restart. Deriving it leaves one owner of that fact. The rule has to be kept where files settle, which phase 5 builds. |
| A JSON-RPC error counts like a crash | It raises `CodaluRefused` and leaves the worker running; only a request without a reply counts as a failure | "Unknown file" is Codalu's normal answer for a language without an adapter. Restarting the worker for it would throw every session's views away. |
| A cancelled caller stops waiting for any request | Only for queries; `open`, `view` and `release` are waited for | A view made by an abandoned request would stay in the worker with nobody holding its id. |

**Phases 2 and 3 (2026-12-18)**

| Concept | Built | Why |
|---|---|---|
| The shadow row compares both referrer sets as `(path, line)` | It compares the units each side would send to review; places aren't stored | A unit is what gets judged again. Lines differ for harmless reasons: the search reports the line of a name, Codalu the line an expression starts on, and the search also reports import lines that Calu drops later. |
| Differences split into "Codalu ruled out", "Codalu omitted", "sweep dismissed", "Codalu only" | "ruled out", "no site", "defines the name", and "Codalu only". No sweep column yet | "defines the name" takes the search's hits on the definition lines of same-named units out of the rows to look at; on a method named `save` they were most of the noise. The sweep comes with phase 4. |
| The row has what the reviewer then decided about each owner | Not recorded | It needs a join from the review's verdicts back to the row that caused the recheck, which nothing keeps yet. The units to explain are listed without it. |
| Every changed unit gets a row | A change of a file's top level gets none | The search looks such a change up through import statements it parses itself, not through the index, so there is no like-for-like answer to compare. |
| Shadow mode asks `changes(judged, present)` and `impact` over both views | It asks `impact` on the present view only | The search sees the present state only, so that is the comparable question. The judged view and `changes` come with phase 5 and get their own check there. |
| The sketch's `compare_indexes` and `CodaluIndex` are reused | Both are deleted, with `tools/benchmark_calu.py`, which measured Codalu as the `fast` stage of `CombinedIndex` | The sketch put Codalu where it could dismiss a hit of the enforcing search. `calu.codalu.lookups` and `calu.codalu.shadow` replace it. |
| Outlines: one throwaway view with both texts | Two derived views per checkout and review: one with the text each file was read at, one with each file's earlier text | A view holds one text per path, so the two texts of a file need two views. All files of a review share them, which costs two rebuilds per review and not two per file. |
| Phase 0b follows phase 3 | It waits for the binary to ship | See the phase table. |

**Phase 4 (2026-12-18)**

| Concept | Built | Why |
|---|---|---|
| Codalu's fix for `construction through value` comes first | The sweep came first. The fix followed: first for a return type of `None` or built-in types, then for a return type that is a class and for classes below `Exception` (section 6.5) | The fix lowers the number of sites a sweep reads for a constructor, by about a fifth where it applies. The sweep is what the switch to `enforce` needs, and it reads the sites that are left. |
| The listing is grouped by cause with the expression normalised (`<x>.connect`) | Grouped by Codalu's cause as it is, then by file, then by unit | Codalu's cause already names the receiver's type where it knows one. The expression is on the site's own line. |
| A listing over 200,000 characters is split along cause groups, then directories | It is cut at a boundary between two files of one cause, in the order cause, file | The order puts a cause's files of one directory next to each other, so the cuts fall where the concept wants them without a second rule. |
| Past 5,000 sites the target is recorded as "users not established" and its files go to a whole review | The model isn't asked and every site stays | Keeping every unit is sound and needs no new state. It costs more review; a project that meets the bound can ask for the other behaviour. |
| A reason that only says "unlikely" doesn't count | Only a missing reason is checked by the program | Calu can't judge a sentence. The instructions forbid such a dismissal, and shadow mode lists every unit the sweep took out for a person to check. |
| Dismissals are cached for one pair of judged and present view | No cache | In shadow mode each changed unit is asked once. The cache belongs to phase 5, where a batch can run twice. |
| A sample of sites that both the sweep and the search's judge dismissed goes to the reviewer with the whole file | Not built | It needs the judge's dismissals per place, which the search doesn't return. Every unit the search kept and the sweep took out is listed (`dismissed by the sweep`). |
| The sweep runs for every changed unit in shadow mode | Only with `honesty.dependents_judge` on | That setting is how a person allows model calls for this lookup. No new setting was needed. |
| The model is shown the view's text | It is shown lines read from disk, and only if a second refresh of the view gives the same view | Codalu's replies carry no text. The same view after the read means no file changed in between. |

The sweep was run twice with a real model on 2026-12-18 (Claude Haiku, the shipped
instructions):

| Run | Undecided sites | Dismissed | Kept | Time |
|---|---|---|---|---|
| The scenario `provable_and_not` (`tests/unit/test_codalu_sweep_live.py`) | 4 | 2: `numpy.save(...)` and the `save` of an image made by `Image.new(...)` | 2: both calls on a value without a type | 5 s |
| `FakeRunner.stop` on Calu's own checkout (2,373 files listed) | 45 in 26 units, a listing of 14,494 characters, one request | 39: receivers that are Textual events and timers, an `argparse.Namespace`, a `range`, and an attribute `stop` that the lines assign an `anyio.Event` | 6, among them `await runner.stop()` in `lifecycle.start`, the real caller | 13 s |

For `FakeRunner.stop` the units to judge again went from 38 to 18. Three of the 39
dismissals were checked against the code by hand and are right. The word search finds 368
units for the same method without its judge. Two runs don't prove the instructions. They
show that the listing is enough for a small model to decide by identity, and that it keeps
what it can't see.

A review then found two things the first version got wrong or left open, and both are
fixed:

- **A method the language calls by convention.** Codalu reports no site for `len(x)` or
  `a == b`. For `__len__` and `__eq__` its reply has an obligation of the kind
  "convention" and nothing else, which enforce mode took for "no users". Now such a unit
  isn't decided by Codalu (`codalu_link._by_convention`): the search looks for the
  places of its class, as it always did. `__init__`, `__call__`, `__enter__` and
  `__exit__` have sites and stay with Codalu.
- **A declared type is not the object's class.** `handler.emit(record)` with
  `handler: logging.Handler` runs `Audit.emit` when `Audit` inherits from
  `logging.Handler`. The first instructions let a model dismiss a call on "a type of the
  standard library". Haiku kept the place in three runs all the same, so this was a risk
  in the wording, not a failure seen. The head of a request now names the unit's class
  and every class it inherits from (`lookups.lineage`, from Codalu's `unit` and `types`),
  and the instructions say that a declared type rules the unit out only if it is none of
  them. With the new text Haiku keeps the place and still dismisses 40 of the 45 places
  of `FakeRunner.stop` (scenario `declared_base_type`, second live test).

Two places on one line now have an id each: a site carries its column.

**Phase 5 (2026-12-18)**

Enforce mode has two parts. `codalu_link._enforced` answers for a changed contract:
`_judge_dependents` asks it first for every changed function, method or class, and searches
as before when it returns nothing. `codalu_link._rebound` answers for a name that means
another unit although no contract changed; the review asks it before a file settles
(the second diagram). Since 2026-12-22 it is called `_name_changes` and also finds the units
that only moved (`agent/records/notes/unit-graph-design.md`, section 2).

```
  a contract change Calu holds (from the gate, the edit checker or the review)
        │
        ▼
  impact(present view, the unit)  ──►  no answer, a failure, out of time,
        │                              or a gap that names no file
        │                                    │
        ▼                                    ▼
  the sweep, if model calls are allowed      the search with its judge, as with "off"
        │
        ▼
  units of the sites that stay  +  the word search's hits in the files a gap names
        │
        ▼
  add_recheck
```

```
  a review is about to settle files (`review_runs._follow_names`, per-unit review only)
        │
        ▼
  judged view  = present with each reviewed file at its settled text (a new file absent)
  read view    = present with each reviewed file as the review read it
        │
        ▼
  changes(judged, read)  ──►  names whose destination differs: (old unit, new unit)
        │
        ▼
  for the old and for the new unit: the places that count as a use, in both views
        │
        ├── counts in one view only, in a file the review did not read  ──►  add_recheck
        └── counts in both or in neither                                ──►  nothing
        
  a failure of Codalu  ──►  the reviewed files do not settle; the next review asks again
```

| Concept (section 6.3) | Built | Why |
|---|---|---|
| Steps 1 to 3: `changes(judged, present)` adds the changed units and the changed bindings to the targets | Only the changed bindings are taken from it. A changed contract reaches `_judge_dependents` as before, from the gate, the edit checker and the review's own question | The review already asks which contracts changed in meaning, per unit. Taking the same units from `changes` too would ask twice. |
| A changed binding always counts: every user of its destinations is judged again | Only the places whose answer differs between the two views | A re-export in a package's `__init__` would otherwise send every user of two functions to review. A place that reaches the same unit in both views means what it meant. On the scenario `rebound_names` this finds the two functions that run other code and leaves the two that don't. |
| The judged view has every file at its settled content, from a judged-text function of the honesty state | It has the files of the review at the earlier text the review plan already carries (`ReviewFile.earlier`) | These are the files this review is about to settle, which is the batch the rule "a file settles only after its batch was applied" is about. A file that differs from its settled content and isn't in this review is in a later one. |
| With `honesty.judging = "edits"` nothing settles and `changes` isn't used | The same: `_follow_names` runs with the per-unit review only | As the concept says. |
| A place in a changed file is compared like any other | It is left out | Its lines moved, so the two views can't be matched by position. The per-unit review follows the units of a changed file that use what its changed lines bind (`UnitLedger.to_follow`). |
| Step 5: `impact(old=judged, view=present)` in one request | Two requests per unit, one per view | The answers of the two views are compared, so they are needed apart. |
| Step 6: the word search reads every file Codalu has no facts for | It reads the files a coverage gap names | A file in a language without an adapter produces no gap. The search Calu runs today reads only files of the changed unit's own language (`SearchIndex.same_language`), so such a file was never searched for a Python unit. Reading them would add coverage; it wouldn't restore any. Item 5 of section 9 (which files a view has facts for) isn't needed for this. |
| A hit of that word search goes through triage | Every hit counts | The files a gap names are few. Codalu itself reports a place "by the text alone" in a file that doesn't parse, so both usually name the same file. |
| Before a result is applied, `present()` is called again and the batch runs again after a write | Not built | The search it replaces has no such check. The agent whose edit is being judged waits for the result; another agent's write gets its own lookup. |
| A unit is named as Calu's parser names it | It is named as Codalu names it, with `#2` for a second definition of a name | The outlines of the per-unit review come from Codalu in this mode and use the same names, so the setter of a property is judged again as the unit it is. The search names getter and setter alike, and the review then judges the getter only. |
| Each dismissed site is recorded with the model's reason | One log line per changed unit: how many sites the sweep dismissed, and the three most frequent reasons | Enforce mode writes no shadow row. The session's log is what a person reads after the fact. |
| The time limit ends the lookup | It ends the wait, except for a request that opens or refreshes a view, which is waited for | See the note on cancelled callers under phase 1. A worker that hangs costs at most its request time once, and the ledger gives up after two. |

**Shipping the program, and phase 0b (2026-12-18)**

`install.sh` builds Codalu and copies it into Calu's package (`calu/_bin/codalu`), and
`calu upgrade` builds it again. On that day it did so only with `--with-codalu` and with
the `cargo` on the path; the table below has what it does now. With that in place the
second cleanup was done. After it a session finds the code that uses a changed unit in one
of two ways, and gets its outlines from one place:

```
  honesty.codalu.mode     outlines of a file            users of a changed unit
  ─────────────────────   ───────────────────────────   ──────────────────────────────
  off, or no program      none: the file is one unit    word search, then the judge
  outline (the default)   Codalu                        word search, then the judge
  shadow                  Codalu                        word search, then the judge;
                                                        Codalu beside it, for the record
  enforce                 Codalu                        Codalu and the sweep; the search
                                                        where Codalu does not decide
```

| Concept (sections 4 and 6.9) | Built | Why |
|---|---|---|
| `install.sh` builds Codalu whenever no prebuilt program fits | Since 2026-12-18 it builds Codalu in every installation, a root installation included, unless it is run with `--without-codalu`. A build that fails is a warning (an error with `--with-codalu`). It gets the compiler itself, in the version `rust-toolchain.toml` pins: a user's rustup adds that version beside its toolchains, a `cargo` of that version is used, and otherwise, and always as root, the script installs a rustup of its own (pinned, SHA-256 checked) and the compiler into a directory of Calu's own, which it removes after the build. Before that day it built only with `--with-codalu` and installed no compiler | The owner's answer to Q29: the script installs the pinned compiler and builds from the given repository and ref, also for root; it may use an existing Rust toolchain and never replaces one. `calu container join` passes `--without-codalu` and copies the host's program, so nothing is built in a container. |
| `shadow` is the default where the binary is present | `outline` is the default everywhere since 2026-12-18 (before that: `shadow`). A session that finds no program says so in one warning when it starts and behaves as with `off` | A default that depends on a file would be a setting nobody can read off the configuration. The warning tells an installation without the program what it loses and how to end the warning. `shadow` costs a second lookup and a model call per changed unit that change no result, and the owner wants it for testing only. `outline` keeps what a session does by default and stores nothing. |
| `_follow_command_changes` goes (section 4.1) | It stays | It serves `honesty.judging = "edits"`, where `changes` isn't used (section 6.2). Without it a contract that a shell command changed would get no users in that setting. It goes when `changes` serves that setting too. |
| `CodeNavigator` loses three methods | The interface is gone, with `navigator.py`. `Position` moved into `lsp.py` | `NavigatorIndex` was its only user. |
| A slimmed `LspNavigator` (start, readiness, `hold`, `hover`, `definitions`) | It keeps start, readiness, `definitions`, `changed`, `close` and `retire`. `hold` and `hover` aren't built | They belong to the type oracle (section 7), which isn't built. |
| `calu doctor` and the start-up warnings report language servers as the type oracle's optional helpers | Neither reports language servers | Nothing uses one. A finding "no server for Python" would send people to install a program Calu doesn't start. |
| `honesty.language_servers` and `honesty.unconfined_project_servers` name and permit the type oracle's server | Both are still accepted and read by nothing; their descriptions say so | As the concept says, they wait for the type oracle. |
| The edit checker's rule on breaking a language server also covers the Codalu binary, its settings and inline `# codalu: implements` comments | The rule is unchanged | It is a checker instruction, which changes only with evaluation runs. The program lies in Calu's package, the settings in the database, and a declared binding makes a place `covered`, which counts as a use. So none of the three hides a caller today. |
| The per-unit review's tests take their outlines from a language server's stand-in | They take them from a stand-in for `codalu_link._outlines` that parses Python itself (`tests/unit/helpers.PythonOutline`), and from the real program in two more runs | So the review's tests also run where Codalu isn't built. |

What an installation loses without the program is what section 4.4 accepts for languages
without an adapter, and it now holds for every language: files are judged whole, and every
hit of the word search goes to the judge.

The whole installer was run for real with the option, twice, as root in a fresh
`ubuntu:24.04` container that had `curl`, `git`, a C toolchain and rustup's `cargo`, from
a clone of the branch (`--source file:///src --ref feature/codalu-integration`):

| What | Result |
|---|---|
| The installer | status 0; rustup fetched the pinned toolchain 1.98.1 during the build |
| The record `calu-install-source` | `source=`, `ref=` and `codalu=1` |
| `_bin/codalu protocol-version` | 1 |
| `calu doctor` on a project of one Python file | "ok codalu: … read 1 of 1 file(s) … It reads Python" |
| Size of the program | 77.7 MB in the first run, because the release profile keeps line tables; the installer now builds with `--config profile.release.strip=true`, and the second run gave 11.6 MB |

`calu upgrade` with the option was not run for real; its test runs the installer with a
made-up `cargo`.

**Containers.** The concept has the dev container build Codalu with the pinned toolchain.
A container usually has no Rust compiler, and the pinned one is a download of several
hundred megabytes per image. Built instead: `calu container join` copies the host's
program into the container and keeps it only if it works there
(`containers.codalu_steps`), and `calu upgrade` does the same for the containers it
upgrades.

```
  host's calu has _bin/codalu?
     no  ──►  note: the container gets none
     yes ──►  3b  docker cp  host program ──► <root's installation>/codalu.new
              3c  as root in the container: into calu's package as _bin/codalu, mode 755
                    codalu protocol-version  ==  the version calu speaks ?
                       yes ──► kept
                       no, or it does not start ──► removed; the join goes on
```

The copy is checked by running it, so a container with an older C library than the
host's, or another processor, ends without a program and its sessions say so.

Run for real on 2026-12-18 with the built program, against two throwaway containers that
held a made-up installation of Calu (a script in the place of its Python):

| Container | C library | Steps 3b and 3c |
|---|---|---|
| `ubuntu:24.04` | glibc 2.39 | the program is in the package, owned by root, mode 755, and answers with protocol version 1 |
| `debian:12-slim` | glibc 2.36 | the same |
| `debian:12-slim`, asked for protocol version 99 | | step 3c exits with 1 and the program of the run before is removed |

A whole `calu container join` with these steps was not run, and no container with
another C library than glibc (Alpine) was tried.

**The runtime trace check, and a rule it led to (2026-12-18)**

Section 6.8 names Codalu's runtime trace check as one of the things to look at before a
project enforces. `tools/check_trace.py` runs Calu's tests under a profiler and asks, for
every call that really happened, what Codalu says about that caller and line. Run with
the program of this date, after the rules for a declared `Callable`:

| Run | Tests | Observed calls | `reaches` | `unknown` | `covered` | by convention | ruled out though it happened | no site at that line |
|---|---|---|---|---|---|---|---|---|
| `--expanded` (21 leaf suites) | 267 | 963 to 257 targets | 921 | 13 | 4 | 25 | 0 | 0 |
| `--core` (the session, the gate and their kin, all of `src/calu` indexed) | 387 | 3,502 to 1,217 targets | 2,505 | 556 | 39 | 30 | 0 | 372 |

No call that happened was ruled out. The tool only counts the 372 calls without a site,
so each was looked at by its source line:

| Kind | Calls | Why Codalu has no site there |
|---|---|---|
| A call of a method decorated with `@_locked` (`calu.honesty`): it runs the decorator's inner function `held` | 214 | The line names the decorated method. For the decorator and its inner function, Codalu's site is the decoration, and the unit judged again is the decorated method, as section 6.3 has it. |
| A call through a value: `await sink(event)`, `await func(*args)`, `self._nested()` | 153 | The line names a parameter or an attribute, not the function. By the honesty rules the user is the code that passes the function, and Codalu has a site there. |
| A module's `__getattr__`, run by `from calu.checkers import ...` | 4 | The language calls it. In enforce mode the search answers for such a unit (`_by_convention`). |
| A direct call inside a `lambda` in a class body (`Field(default_factory=lambda: changeset_limits())`) | 1 | Codalu has the site, on that line, as a use by the module with the class as the definition it stands on. The profiler names the class as the caller, so the tool didn't match the two. |

The calls were sorted by one test: whether the calling line holds the called function's
name. Apart from the decorated methods it does in three: twice as the attribute
`self._nested`, which stores the method `nested`, and once in the lambda of the last row.
So none of the 372 is a direct call that Codalu failed to read.

Looking at the class-body case showed a difference to the search that no site explains.
A name bound at the top level of a file or in a class body carries a use one step:

```python
TOTAL = default_limit()          # Codalu: a site, owned by the top level

def budget():
    return TOTAL                 # no site: `budget` doesn't name `default_limit`
```

The word search has judged `budget` again in this case since before Codalu
(`calu.dependents`, for the files Calu parses), and the same for a class attribute and
the methods that read it. Enforce mode did not. Calu now adds these units to Codalu's
answer with the search's own code (`codalu_link._with_carried`,
`calu.dependents.users_of_bound_names`). An added site follows the site it comes from: it
has that site's answer, the sweep isn't asked about it, and it goes when the sweep
dismisses its source. The scenario `class_body_use` has both forms, and the test checks
that enforce mode and the search name the same units.

**A review of the last commits, and what it changed (2026-12-18)**

A reviewer agent read the commits from the installer option to the bound-name rule,
read-only, and was asked for one thing: a unit that uses a changed unit and is not
judged again although it was before, or should be. It reported seven findings. All seven
were checked and fixed; none is left open.

| # | Finding | Fix |
|---|---|---|
| 1 to 3 | Three wrong `ruled_out` answers of the rule on a declared `Callable`: a class with `__new__`, a base defined in both branches of an `if`, a base bound by a wildcard import. | Codalu, section 6.5 above. |
| 4 | A unit of a file Calu does not parse, named by a checker without a line: Calu takes the first line that holds the name for the definition, and the search leaves that line out. If the line is a call above the definition, the caller was lost. A language server used to put it back. | `find_dependents` counts the guessed line as a place. If it is the definition, the rule for the unit's own line drops it. Scenario `dependents/use_above_definition`. |
| 5 | `_rebound` left out every place in a file of the review, because its lines moved. A file that is in the review for another edit can hold an unchanged unit that uses the rebound name. | In a file of the review, every unit that now uses the unit the name means is judged again. Scenario `codalu/rebound_in_review`. |
| 6 | `_rebound` took an answer with a coverage gap for complete. | The files a gap names are searched by word for the name, as `_enforced` does (`_searched`, shared by both); a gap that names no file makes the search read every file. Same scenario: a user behind a wildcard import. |
| 7 | A unit Calu's own parser names has no number, so `Box.size` stood for the getter alone, and a setter that reads a carried name was not judged. | The cause is general and older than Codalu's use: the same held for every unit the word search finds, in shadow mode too. A name without a number now stands for every definition of it when a file's review is planned (`calu.unit_texts.variants`), and a unit to judge again is done when all of them were judged honest. |

Nothing was found in the removal of the language-server stage beyond finding 4, in the
fallback to whole files, or in the container steps.

**The sweep against calls that really happened (2026-12-18)**

The runtime trace gives the sweep a ground truth. In the core run, 556 observed calls
stand at places Codalu answers `unknown`, for 95 units, and each of them is at an
undecided place. If the sweep dismisses such a place, it hides a caller that a test
has run. All 95 units went to the sweep with Claude Haiku, the model the owner allowed
for testing, with the contract of each unit as "before" and one made-up sentence added
as "now".

| Run | Undecided places | Dismissed | Places with an observed call | Of these dismissed |
|---|---|---|---|---|
| The instructions as they were | 3,086 | 1,432 | 556 | 108, for 5 units |
| With a verdict per group | 3,086 | 1,362 | 556 | 0 |

In 107 of the 108 the model's own reason said that the place stays: "the call goes to
the unit; nothing here dismissed", "this is not dismissed", "this entry is withdrawn".
It had listed a group and then taken it back in the reason. The answer had no place for
that, and Calu took every listed group for a dismissal. 104 of them were calls of
`Session.start` in tests. One of the 108 was a wrong dismissal in earnest:
`await self.after_response(...)` in `calu.acp.peer`, a slot that held
`Bridge.after_response` when the tests ran. The instructions say to keep a value that
comes from elsewhere.

The answer got a field for it. Each group has a `verdict`, and only "uses something
else" dismisses; a group with "may use the unit" is kept
(`calu.codalu.sweep.Dismissal`, one paragraph in `site-sweep.md`). This changes checker
instructions, on behaviour seen with a real model, with a scripted test for a group that
is taken back.

What the second row does and does not show: it is one run with one small model on one
project. It shows that the form of the answer was the cause of the 107. It does not
show that the one wrong dismissal cannot happen again; a model can still err, and a
place it dismisses wrongly is a caller that is not judged. The two rows were taken with
scratch scripts. `scripts/manual/sweep_against_trace.py` does the same in one run, for
any model: the trace's observed calls at `unknown` sites (`tools/check_trace.py` has
the parts), then `Sweep.triage` per unit and the comparison of dismissed places with
observed ones. `docs/TESTING.md` says when to run it.

**Is enforce mode faster? Measured on Calu's own code (2026-12-18)**

The plan's promise is that honesty enforcement gets faster. Until this measurement
nothing in these notes showed it: the timings above are of single requests to Codalu.
This one is of the whole lookup a session makes after a contract changed
(`_judge_dependents`): the time the agent waits, the model requests, and the units
recorded to judge again, each of which costs a reviewer task afterwards.

How: a clone of the checkout, 40 functions and methods of `src/calu` drawn at random
with a fixed seed, each with one made-up sentence added to its contract. Each was
looked up twice by a session, with `honesty.codalu.mode` "off" (word search, then the
judge model) and "enforce" (Codalu, then the sweep's model), `honesty.dependents_judge`
on, Claude Haiku for both models. One run per row.

| Run | Mode | Wait, total | Median per unit | Model requests | Input tokens | Units to judge again |
|---|---|---|---|---|---|---|
| 1 | off | 352 s | 3.1 s | 330 | 2.67 M | 336 |
| 1 | enforce | 266 s | 1.65 s | 29 | 2.08 M | 452 |
| 2 | off | 346 s | 3.0 s | 327 | 2.64 M | 413 |
| 2 | enforce, with the language rule below | 201 s | 1.64 s | 15 | 0.12 M | 238 |

Run 1 showed that enforce mode waited less and asked the model far less often, and
that it recorded **more** units than the search. Looking at five of the units with the
largest difference gave the cause: places in other languages. Codalu matches members
by name in every language it reads. `items.is_empty()` in a Rust file was an `unknown`
site of the Python method `PerCall.is_empty`, and `host.sessions` in the TypeScript
extension one of `StoreAdmin.sessions`. The word search reads only the files of the
unit's own language (`SearchIndex.same_language`, the owner's rule of 2026-11-27,
taken because 40 % of the search's hits on Calu were the same word in the extensions).
Enforce mode did not follow that rule, so those places went to the sweep, which
dismissed most and kept some.

The rule now holds in enforce mode too, with one difference that Codalu makes possible:

| A place Codalu answers `unknown` | Counted |
|---|---|
| in code of the unit's own language, or in a file that is no code (a configuration file) | yes |
| in code of another language, where Codalu models a binding for this unit (a Rust item exported to Python with PyO3, used from Python) | yes |
| in code of another language, without such a binding | no |

Codalu says which is which per site, with two flags that change no answer: `foreign`
and `bound` (`View::foreign_site`, `Language::same_runtime`). Calu leaves out the
undecided sites that are foreign and not bound (`codalu_link._within_language`). The
scenarios `codalu/same_word_other_language` and Codalu's `cross-language/foreign_sites`
have all three rows of the table.

Run 2 is with that rule. Against the search in the same run, enforce mode waited 42 %
less in total, made 15 model requests where the search made 327, used a twentieth of
the input tokens, and recorded 238 units where the search recorded 413. The first
lookup of a session includes Codalu's first read of the checkout (4.8 s here), and it
is in the totals.

What the table does not show:

- It is one run per row with one small model. The search's own result moved from 336
  to 413 units between the two runs, mostly through one unit (`SessionLink.stop`: 82,
  then 166), so differences of that size between two rows are noise.
- It measures the lookup, not the reviews that follow it. Fewer units to judge mean
  fewer reviewer tasks, but no reviewer was run.
- The units recorded by the two modes are not the same units. Whether enforce mode
  leaves out one that matters is what the trace measurements above are for.
- On Calu's checkout every enforce lookup also searches 511 files by word: Codalu
  reports 1,853 coverage gaps there, nearly all "duplicate definition" in the before
  and after copies of the scenario folders, and each gap names its file. That time is
  in the totals. No setting leaves a folder out of the honesty checks, so a project
  with such fixtures cannot avoid it today.

The measurement was made with a scratch script. `scripts/manual/compare_lookup_modes.py`
does the same for any model and any source folder.

**The whole review, end to end (2026-12-18): the lookup is a tenth of it**

The table above is of the lookup alone. A whole honesty review after a contract change
is more: the changed unit is judged, the review asks whether its contract changed, the
lookup finds the users, and each user is judged. This was measured as a person's save
in a session on a clone of Calu, with a scripted Claude and Claude Haiku as reviewer,
judge and sweep. Each run saves a changed doc comment for the same 8 functions and
waits after each until the review has nothing left to judge
(`tests/unit/test_codalu_review_live.py`, run with `CALU_MEASURE_REVIEW=1`).

| `honesty.codalu.mode` | Runs | Time for the 8 changes | Units to judge again | Reviewer requests | Judge requests | Sweep requests |
|---|---|---|---|---|---|---|
| off (no Codalu: files are judged whole) | 2 | 290 s, 316 s | 65, 81 | 51, 65 | 58, 58 | 0 |
| shadow (the default) | 3 | 360 s, 427 s, 319 s | 60, 63, 60 | 102, 101, 101 | 57, 57, 57 | 4 each, for the record |
| enforce | 4 | 298 s, 294 s, 283 s, 375 s | 59, 58, 58, 58 | 99, 98, 94, 93 | 0 | 4 each |

What it shows:

- **Enforce mode asks no judge.** 57 requests with 0.40 M input tokens per run fall away,
  and 4 sweep requests with 0.03 M take their place. That is certain and the same in
  every run.
- **The review of the users is most of the work, and its size is about the same.** Per
  change the lookup takes a few seconds of about 37. The modes that judge unit by unit
  send some 100 reviewer requests either way. So the 40 % that the lookup saves is a
  tenth or less of the whole.
- **In time, enforce mode is not shown to be faster end to end.** Its four runs took 283
  to 375 s and shadow's three took 319 to 427 s. The means are 312 s and 369 s, and the
  ranges overlap: in the last run enforce was the slower one. The reviewer's answers
  take most of the time and their speed varies from run to run by more than the lookup
  saves.
- **Against a session without Codalu, enforce mode is no faster either** (290 and 316 s).
  Without outlines a changed file is one reviewer request; with them each unit is one,
  about twice as many. Most of their input is the batch's shared text, which the
  provider reads from its cache (3.9 M of 4.4 M input tokens in one enforce run), so
  the cost is less than twice. What the unit-by-unit review buys is not speed: a mark
  names a unit, and a unit that did not change is not judged with its file.
- **The default, shadow, was the slowest of the three** in two runs of three. It pays for
  the search's judge and for the unit-by-unit review, and for a sweep whose result it
  only records.
- **Enforce mode's answers repeat.** The units to judge again per change were the same
  in all four runs but for one change. The search and its judge moved: for one change 3
  units in one run and 15 in the next, for another 14 and 35.

So the plan's promise holds for the lookup and for the model calls, and it does not show
in the time of a whole review. To make the review itself faster, fewer units would have
to be judged again or the reviewer's requests would have to take less time. Phase 6
aims at the first; the offline sample below bounds what it could spare at about one
unit in twenty.

**The same time, split in two.** The reviewer's requests are the same work in shadow and
in enforce mode, and their speed is the provider's. So the test now reports each time
in two parts: the time during which a reviewer request was running, and everything else.
The second part is what a mode can change: the lookup with its judge or sweep, Codalu's
requests, an appeal after a mark, and Calu's own bookkeeping. One run, the same 8
changes:

| Mode | Total | A reviewer request was running | Everything else |
|---|---|---|---|
| shadow | 319 s | 166 s | 153 s |
| enforce | 303 s | 182 s | 121 s |

In the part a mode can change, enforce mode needed 32 s less, a fifth. The reviewer part
went the other way by 16 s, which is the noise that hid the difference in the totals
above. This is one run; a second one could not be made, see below.

**Where "everything else" went, and one thing taken out of it.** A timeline of single
reviews in enforce mode showed that about 8 s of a 27 s review were neither a model
request nor a request to Codalu:

| Function | Per call | Calls per changed contract |
|---|---|---|
| `ViewLedger.present` (the first one of a session also opens the checkout) | 0.45 s | 5 or 6 |
| of which `codalu_link._scope`, the listing of the checkout's 2,507 files | 0.36 s | |
| `HonestyState.unreviewed` | 0.55 s | 6 or 7 |

A profile of the listing put four fifths of it in one function, `HonestyState.key`,
which names a file and did it with `Path.relative_to` for each file. It now names a file
below the workspace by text and falls back to the path arithmetic for every other
path; a test compares the two for ten kinds of path, and for a path outside the
workspace and one through a linked directory.

| | Before | After |
|---|---|---|
| `codalu_link._scope` on Calu's checkout | 364 ms | 153 ms |
| `ViewLedger.present` in a review | 0.45 s | 0.24 s |
| `HonestyState.unreviewed` in a review | 0.55 s | 0.34 s |

That is about 2.5 s per changed contract, in every mode, and the word search's file
listing gets the same gain.

`HonestyState.unreviewed` had a second cost. It opened every listed file at every call
to see whether the file is text, and read each file's status three times. It now
remembers the answer under the rule by which it already remembers a file's hash: the
same size, change times and inode, and a last change that is `SETTLE_NS` old
(`HonestyState._no_text`). The status it has just read goes to the hash lookup. A call
on Calu's checkout went from about 330 ms to 190 ms outside a review, which is about
another second per changed contract. A test counts the files opened and follows a file
of the same size from text to bytes that are no text and back.

The effect of the two changes on a whole review was not measured with a model: the run
for it did not finish. The next section measures it without one.

**A whole review without a model: Calu's own time, before and after**

The same measurement runs without a model
(`tests/unit/test_codalu_review_overhead.py`, with `CALU_MEASURE_OVERHEAD=1`). A
scripted reviewer finds every unit honest at once and says that the contract of each
changed unit changed. Neither the judge nor the sweep is asked, so every place the
lookup could not decide counts. What is left of the time is what Calu and Codalu do
themselves, and that repeats: two runs of the same code gave the same seconds.

The table has the time for 8 changed contracts, each followed until nothing was left to
judge, on a clone of Calu at commit `c95988ee`. "Before" is the code of commit
`bcf509e5`, before the two changes above; "after" is the code with them.

| Mode | Units to judge again | Before | After | Saved per changed contract |
|---|---|---|---|---|
| shadow | 259 | 88 s, 88 s | 58 s, 58 s | 3.8 s |
| enforce | 165 | 82 s, 82 s | 50 s, 50 s | 4.0 s |

With this instrument a third change was made and measured. The loop of `unreviewed`
over the listed files, and the one in `codalu_link._scope`, built a `Path` object or
three for each file. They now join the paths as text. A call of `unreviewed` went from
190 ms to 94 ms, the scope listing from 153 ms to 113 ms.

| Mode | Before all three | After all three | Saved per changed contract |
|---|---|---|---|
| shadow | 88 s | 51 s | 4.6 s |
| enforce | 82 s | 43 s | 4.9 s |

So a whole review is almost 5 s shorter per changed contract in every mode, whatever
the provider's speed. The live reviews above took 35 to 47 s per changed contract.
Calu's own time is now about half of what it was.

A fourth change is for enforce mode alone. The timelines of the same review in both
modes showed that enforce mode's own work took about a second longer per changed
contract than shadow's. The second was the question about names that mean another unit
(`codalu_link._rebound`), asked once per review round, 0.35 to 0.45 s each. The second
round of a review judges the users, whose files have the text of their settled
content. The two views that question compares then hold the same texts, so it has no
answer but "none". `_rebound` now skips a checkout whose files in the review all have
their settled text. For the 8 changed contracts enforce mode went from 43 s to 39 s;
shadow stays at 51 s.

| Mode | At the start | Now |
|---|---|---|
| shadow | 88 s | 51 s |
| enforce | 82 s | 39 s |

This run says nothing about the modes against each other for a person. Without a judge,
"shadow" judges every unit the word search finds, 259 here against 60 with a judge,
and the time of the judge's requests is not in it.

**With a real Claude Code (2026-12-18)**

Six scenarios were run in the test desktop with a real Claude Code, every model on Claude
Haiku (`agent/ui-test/scenarios/07-codalu.md`; results in section AS of
`agent/records/notes/test-plan.md`). None failed. What they add to the scripted tests:

- **Enforce mode, end to end.** A changed doc comment of `save` gave "1 unit(s) to judge
  again (from codalu)". The test run was denied, the review marked the caller `export`
  ("Writes no other file", and `save` now writes a second one), Claude corrected the two
  doc comments, and the session ended clean. The lookups after the review also came from
  Codalu, which only a review planned from Codalu's outlines makes.
- **Shadow mode's first live rows.** Five rows; search and Codalu named the same unit for
  `save`. The medians were 733 ms for the search and 9.3 ms for Codalu, on a project of
  five files.
- **The fallbacks.** Without the program the session said so at its start and judged
  files whole, and a Go file was judged in both cases; no step waited longer than 4.2 s.

One defect of the search showed in the rows and is fixed: a unit that the review names
has no line, and the search then counted the unit's own definition as a use
(`find_dependents` looks the line up now). Two of the scenarios did not test what they
were written for; the test plan says which, and the scenario file is corrected.

A second run took the corrected scenario and one for the sweep:

- **A review that takes its units from Codalu.** A change made by a shell command left
  the file unreviewed; a `codalu serve` process ran during the review, and the mark was on
  the unit `add`.
- **The sweep in a session.** On the project `provable_and_not`, with four places Codalu
  cannot decide, the session logged "2 unit(s) to judge again (from codalu; the sweep
  dismissed 2 of 4 undecided place(s): 1 x 'The object is created with Image.new, a PIL
  image, which is not a Store.', 1 x 'numpy.save is a module function of numpy, not the
  Store.save method.')". Those are the two places a reader can decide, and the two on a
  value without a type were kept.

**Phase 6: what the numbers say so far (2026-12-18)**

Phase 6 builds a part only if it pays. The shadow log of live sessions is the measure
the plan names, and no live row exists yet. What can be measured without it is an upper
bound for each part: `impact` for 300 random functions and methods of `src/calu`, on the
whole checkout as a session sees it (git's file list, 4,368 functions and methods in
`src/calu`), with the program of this date.

| | |
|---|---|
| Targets with no owner that is only `unknown` | 198 of 300 |
| Owners to review per target (`reaches` or `covered`) | 4.5 mean, 2 median |
| Owners that are only `unknown`, per target | 21.7 mean, 0 median, 514 worst |
| Sites: `reaches` / `covered` / `ruled_out` / `unknown` | 1,849 / 84 / 7,429 / 11,111 |
| One `impact` request | 222 ms median, 1.3 s worst |

| Cause of `unknown` | Sites |
|---|---|
| `cannot establish destination of <expr>` | 4,156 |
| `construction through value` | 2,900 |
| `unresolved member on ?` (the receiver has no type) | 1,786 |
| `unresolved member on <type>` | 1,778 |
| `cooperative super` | 271 |

| Part of phase 6 | What it acts on | Measured | So |
|---|---|---|---|
| Protocol oracle and obligation ledger (6.4, 6.6) | Owners that are in review only because a declaration covers them | 63 of 1,335 owners to review; 84 of the 300 targets have a pending protocol match | Not built. It could spare one owner in twenty at most. |
| Type oracle (section 7) | `unknown` places whose receiver has no type | 1,786 of 11,111 `unknown` sites | Not built. The sweep reads all `unknown` places of a unit in one model call, and in the live run it dismissed 39 of 45. The oracle would bring a language server per checkout back, which phase 0b removed. It pays only if live sweeps turn out too long or dismiss too little. |
| The reviewer's context and tools (6.7) | The tokens a review task spends on reading files | Not measured: it needs review tasks of live sessions | Not built. |
| Prebuilt wheels (6.9) | Installations without `cargo` | No project besides this repository enforces | Not built, and no longer needed for that case: `install.sh` gets the compiler itself and builds, and a container gets the host's program. A wheel would still save the minutes of the build. |

These numbers are from random functions, not from the contracts sessions changed, and a
changed contract is more often a widely used function. So they bound what a part could
spare and don't replace the shadow log.

---

## Appendix: how the numbers were taken

- Machine: the development host of this fork; Codalu built with `cargo build --locked
  --release` on Rust 1.98.1.
- Open, query and view timings: `python/codalu.py`'s `Worker` against the repository root
  with `analysis=["src","tests"]`, `source_roots=["src"]`,
  `exclude=["src/calu/web/static"]`.
- The 300-target sample: every function and method in `outline` of the tracked `.py` files
  under `src/calu` (4,378), 300 drawn with `random.seed(7)`, one `impact` call each with
  `judgement=["src"]`. "Owners only unknown" counts owners with an `unknown` site and no
  `reaches` or `covered` site for that target.
- Protocol matches and obligations: `bindings(view)` on `analysis=["src"]`.
- Language-server baseline: branch `feature/code-index`, its design note section 13.
