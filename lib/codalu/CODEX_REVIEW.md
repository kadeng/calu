# Does Calu need codalu?

Independent design review, 2026-12-15

I reviewed [DESIGN.md](DESIGN.md) against [NOTES.md](NOTES.md), using the
[README](../../README.md) and [code honesty explainer](../../CODE_HONESTY_EXPLAINER.md)
as the product context. This is a review of the proposal only. The examples below
are test cases I would add. I have not evaluated the implementation.

**Build the index. Revise the decision rules before using it for enforcement.**
Calu needs a cheap way to find the *unchanged* code whose previous honesty
judgement no longer holds. A checkout-local index of declarations, imports,
possible uses and their reasons is a good fit. One level per query, with Calu
judging meaning and deciding whether to continue, is the right division of work.
I would keep the Rust process and parser choices. The measurements in §5.7 give
enough reason to proceed to an experiment with real queries.

The biggest risk is a convincing empty answer. A missed use can leave a caller
looking verified indefinitely. An extra candidate costs a judgement. The design
spends considerable effort on the second cost, yet its tests cannot reliably
detect the first. I would settle the following three issues before fixing the
protocol or optimizing the index.

## 1. Make every skipped review accountable

### A call can run and still need no review

R4, D1 and T16 say that a ruled-out call cannot invoke the target. R38, D9 and
D39 deliberately rule out calls that invoke it every day.

```python
def paint(x: Shape) -> None:
    x.draw()

paint(Circle())
```

If the trace records `Circle.draw`, T16 fails even when the override is perfectly
honest. The owner's decision in [notes part 6](NOTES.md#2026-12-15-part-6-the-conformance-rule-is-agreed)
is valuable. Checking an override once can save reviewing hundreds of callers.
It **transfers work** to a conformance check. D1 currently tells the consumer to
do nothing.

Keep separate answers for possible execution and the work Calu must do. For
example, for a change to `Circle.draw` the following outcomes should be distinct.

| Evidence | Work for Calu |
|---|---|
| The receiver sees `Circle.draw` directly | Review the enclosing unit |
| The receiver sees `Shape.draw` and dispatch can select `Circle.draw` | Check or reuse the obligation that this implementation conforms to this declaration |
| The receiver can only select an unrelated implementation | Skip, with the reason |
| The receiver or the applicable contract is unresolved | Retain the candidate or report the unresolved obligation |

Many sites can cite the same obligation. Calu can settle it once for the relevant
versions of the implementation and declaration. A failed obligation is a finding
at the implementation as R38 requires. A missing declaration, an unreadable stub
or a binding Calu has yet to judge cannot count as success. codalu supplies
evidence and Calu owns the verdict and its lifetime (R7).

### The missing middle case is a protocol with no known provider

```python
class Closeable(Protocol):
    def close(self) -> None: ...

def finish(x: Closeable) -> None:
    x.close()

def dispatch(x: Any) -> None:
    finish(x)
```

Suppose `x` can be a project `Pool` with no declared base. Change the contract of
`Pool.close`. D9 drops `finish`, D36 creates no binding, and D34 has no dependency
to inspect. The linter may warn at `dispatch`, which has no `close` token. There
is no required honesty task anywhere for this relationship. This contradicts the
owner's expectation that `Any` makes the analysis slower (R25). All annotations
in this example are truthful.

Keep an unresolved hand-over indexed by the receiving protocol and member. When a
matching method changes, return the hand-over and the use it may affect for
judgement. A conservative fallback can retain the protocol sites when the
provider cannot be bounded. Do not impose `Closeable` on every class with a
`close` method (R36). Test the same pattern through a collection, a generic and
a TypeScript structural assignment. D9's definition of `holds` as a type and its
subclasses misses structural inhabitants. D11 can generate candidates by member
name, but postponing *all* structural matching leaves a hole here.

Also decide what conformance means when the protocol supplies only a signature.
That signature says nothing about the effects of closing. A checker needs a
declared or agreed conventional promise, or it must report that it cannot settle
the question. Otherwise a very weak interface can justify skipping exactly the
caller whose documentation promises more. Apply the same rule to opaque
dependency types in D10 and P2.

### The type written on the parameter can be the wrong contract at the call

```python
def preview(x: Shape) -> None:
    """Show a preview without sending anything to the printer."""
    if isinstance(x, Circle):
        x.draw()
```

Suppose `Shape.draw` allows a choice of output device. `Circle.draw` used to
promise a local preview and now also prints. Both implementations conform to
`Shape.draw`. The promise made by `preview` now needs review.
D18 says narrowing would only rule out more sites. Here it **adds** a site under
D9. Even a straight assignment of a concrete value to a wider variable deserves
this test. D18's own `Shape` example still gives the pre-R38 answer.

Keep cheap evidence of a more specific type at the use. If the adapter sees a
relevant guard but cannot model it, retain the site. An upper bound on possible
runtime classes and the contract visible to an author answer different questions.
Full control-flow inference can wait.

## 2. Compare the relationships that justified the last review

D12 searches two spellings. D23–D26 and T7–T8 describe an index of the current
checkout. Neither specifies how to recover a relationship that disappeared, or
how to notice one that changed with no edit to either endpoint.

* **A re-export changes.** A facade changes from `from .local import save` to
  `from .remote import save`. The two functions were already present and honest.
  An unchanged `backup()` imports `save` from the facade and promises local storage.
  Neither function changed its contract. Which query reaches `backup`? Judging
  the import in the facade can pass without changing its module docstring.
* **A base changes.** `class Report(LocalWriter)` becomes
  `class Report(RemoteWriter)`. `r.write()` with `r: Report` changes meaning.
  There is no changed `Report.write` definition, and the call might be in a file
  that never names `Report`, for example after `r = make_report()`.
* **A binding changes elsewhere.** Change the parameter type of `finish` from
  `Any` to `Closeable`. An unchanged `finish(pool)` now establishes an obligation
  for an unchanged `Pool.close`. Asking which bindings the *edited file* establishes
  (D37) can miss it. In reverse, removing one of two hand-overs must leave the
  other in force.

Treat a changed resolution as a reason to **ask Calu** whether the effective
contract changed. This preserves R41. It does not require codalu to compare
meaning or to traverse the entire call chain. Compare the relevant old and new
uses, inherited members and binding witnesses. Supply the old and new declaration
to the reviewer, including additions, removals and uncertain matches. Start with
coarse invalidation of affected importers and subtypes if necessary.

The old side must be the state **against which the users were last judged**.
Consider A → B → C while review of B is still pending. Comparing B with C can
miss a change from A that survived untouched in C. A process restart, a merge
into a different worktree and a review finishing after another edit all need
defined answers. Calu should identify the comparison inputs and reject obsolete
results. codalu should support immutable snapshots or reconstruction from supplied
contents. If the old view is unavailable, explicitly widen the review.

This matters for the explainer's cross-session reuse too. Identical bytes of
`backup` can see different contracts in two checkouts. Share the syntax facts.
Reuse a judgement only with its relevant assumptions checked in the receiving
checkout. The same applies when a dependency declaration changes in place.

## 3. Report missing coverage even when there are zero sites

D1's `unknown` requires a site. An unreadable file has no extracted sites. A
failed process (T2) cannot enumerate them either. Suppose the latest TypeScript
edit adds the only use of a target and leaves a parenthesis open. The last good
tree (§5.7) contains no such use. A fresh query and an empty list of known sites
are entirely compatible with incomplete analysis.

Give every response a checkout and snapshot identity, the scope examined and
coverage gaps with affected paths or regions and reasons. Return current text
hits from an independent fallback where possible. Mark stale facts as hints
only. A broken import can also invalidate exclusions in *other* files. If the
worker dies, the client must report an incomplete query. Calu can retry, widen
to file review, or leave the work pending under the selected honesty mode.
Tracking mode should expose the gap without blocking.

Two implementation proposals weaken that contract.

* T8's size and mtime comparison misses equal-size replacements with preserved
  timestamps. A walk can also mix revisions. Define what is verified at review
  acceptance, how concurrent changes invalidate a result, and when to reconcile
  by content. Measure that cost against R42. D26's absolute freshness claim
  exceeds the proposed mechanism.
* T6's `.gitignore` policy can differ from Calu's configured scope for ignored,
  hidden, generated and excluded files. Pass the scope explicitly. A file
  excluded from judgement may still resolve an import. T7 can share facts by
  content only within a compatible parser mode. Resolve relative imports,
  module identity, search paths and configuration in the checkout. Two identical
  files named `a/api.py` and `b/api.py` can import different `.local` modules.

## Where the candidate search needs sharper boundaries

These are ordinary programs I would use to test the rules before adding more
inference. Some need an explicit limit and a fallback. They do not all need a
precise resolver.

| Case | What can go wrong | Minimum useful behaviour |
|---|---|---|
| `publish = save` at module scope, then `publish(data)` inside `backup` | D5 resolves a different local name. D8 reviews the reference holder. The caller making the promise can be missed even if the assignment is honest. | Follow simple value aliases as well as import aliases. For a callback passed through a parameter, report the escape and distinguish unresolved forwarding from a proven different target. |
| A Python `@property` getter changes, used as `total = order.total` | D9 is written for calls. The read executes code. A setter with the same qualified name is a different target. | Give accessors distinct identities and record read, write and delete forms. Test TypeScript accessors too. |
| `class Circle(Shape)` adds a required constructor argument | D7 includes constructors. Applying D35 mechanically to every `__init__` would flag normal subclasses, while `cls()` through `type[Shape]` can really break. | Specify when construction is promised by a base or factory. Distinguish direct construction, inherited construction and calls through class values. Confirm this interpretation of R38 with the owner. |
| A TypeScript call spreads `...args` or omits an optional parameter | D14's argument count can exclude a valid call. Several overload declarations can describe one body. | Exclude only with disjoint possible arities. Preserve the overload group and implementation relationship. |
| An entry in a Hydra file constructs a class whose constructor changed | D16 returns a name and keys. D1 asks to judge an enclosing unit, but a YAML node has none under §1. | Return a file and key path, the construction target and an explicit review action. Leave unresolved interpolation or composition visible. |

Define which unit owns each use, too. In Python, a top-level
`def report(dst=choose_destination()): ...` calls `choose_destination` when the
module defines `report`. If that choice now creates a directory, reviewing only
the function body misses a new import-time effect. The module and the function's
default argument can both need review. D21's decorators have a similar split.
Test the unit IDs returned for these cases, including the module's top-level
code, which the explainer explicitly includes.

D4 and D32 also deserve a narrower claim. A correct annotation on a value from
configuration can become false when **only the configuration changes**. R33's
check at the time of writing cannot catch that later event. Record the origin
of unchecked assumptions and surface it with exclusions. A sampled runtime type
is useful for suggesting a fix. It cannot establish an upper bound. A suggested
`assert isinstance` is a behaviour change, can be disabled, and D18 currently
ignores its narrowing effect. Keep such fixes optional and measure how many
reviews they actually save.

## Dependencies and tracing

**My answer to P2 is to start with items 1–3, with two qualifications.** Read
enough of each applicable declaration to supply D37's signature, documentation
and provenance, including inherited declarations. Following a parameter through
a type alias or a bounded type variable may be necessary just to discover the
protocol. Mark absent or ambiguous evidence explicitly. Defer general return
type inference until measured. Separately, treat the package name scan as
candidate generation with stated coverage limits.

D34's claim that the name must appear in dependency code is stronger than its
own exceptions. A handwritten or traced positive must be consulted even on a
negative scan. There is a simpler problem with the filter too. If
`ChildPool` inherits `Pool.close`, an argument of type `ChildPool` cannot hold a
plain `Pool`, yet it can run the target. Test whether a possible receiver
selects the implementation, including inherited methods. Reconcile D34 step 3
with D38 on this point.

A dependency may accept `object`, a generic, or a union without specifying the
relevant behaviour. D38's fallback for an *untyped* parameter should cover these
too. Conversely, membership of `close` in a protocol establishes an obligation.
It does not establish that a particular function invokes it (D34 step 4).
For `finish(primary, backup, mode)`, the answer may depend on the argument
position and mode. Cache a conservative *may call* relation per receiver or
argument. A model's negative judgement on one example must not silently become
a universal exclusion across projects.

Keep shipped rules, observations and judgements distinguishable even in one
table. D41/T9's package name and version do not identify the installed files,
selected stubs, transitive dependencies or scan rules. Persist direct scan facts
by artifact content and extractor version. Resolve transitive membership in the
active environment. Test two environments with the same top-level package and
different dependencies. Include the standard library in the plan, since the
design's main example is `contextlib`.

Tracing is worthwhile as positive evidence and as a test instrument. D40's
external-caller event misses a project function calling another project method
via `getattr(obj, name)()`. The nearest project frame when a deferred callback
runs may be the event loop driver, far from registration. Keep the observed
edge and its provenance when attribution is uncertain. Do not promote it to a
general dependency rule without evidence of the receiver or argument mapping.
Treat near-total coverage across native calls and RPC (R40) as a hypothesis.
In enforce mode the first review may have to finish before tests can run at all.

## What I would build and measure next

1. **Write the expected review work first.** Extend T16's corpus to pairs of
   checkout states with expected caller reviews, conformance checks, unresolved
   relationships and justified skips. Include the explainer's unchanged
   `sync`, a conforming override, a failing one, an unused function, the cases
   above and an A → B → C edit sequence. Run each through a cold build and an
   incremental update. Require agreement, including after restart and with two
   worktrees. A correct list of spelling matches alone should fail these tests.
2. **Build one Python path end to end.** Include imports and re-exports, direct
   and inherited calls, one structural protocol, unknowns and a dependency
   hand-over. Exercise a small TypeScript structural example before freezing
   shared types. Batch changed targets against one snapshot. A walk before each
   individual query at T8's 100 ms budget would spend 10 seconds on discovery
   alone for 100 targets. Measure reverse lookups for D37 as well as forward
   calls. D23's three tables give no obvious cheap route from a changed method
   to every hand-over under a different name.
3. **Test recall independently of the index.** For every observed in-scope
   dispatch, check for a candidate, a valid covering obligation, or an explicit
   gap. Count missing sites separately from wrong exclusions. Compare against
   the trace *before* importing any facts from that run. Keep hand-written
   expectations for unexecuted code, which R4 includes. For the supported
   corpus I would require zero unexplained misses and zero false clean results.
4. **Measure the cost Calu pays.** Keep R42's budgets and report cold and warm
   latency, peak memory, and the distribution of distinct units, obligations,
   model requests and input tokens per changed contract. Separate common names,
   form-only calls such as `__call__`, and dependency fan-out. At 5% unknown,
   4,000 hits still leave 200 sites. A use absent from the index contributes
   nothing to that percentage. Compare with the broad search on the same changes
   and inspect every review removed from the expected set.

I would run this first in tracking mode. If it finds the same required work
with materially fewer model judgements, expand the adapters, idiom table,
tracing and linter fixes in order of measured benefit. If binding discovery
costs more than it saves, retain broader candidates in the expensive cases.
The success criterion is that Calu can explain why a previously reviewed caller
is still entitled to that judgement after the change.
