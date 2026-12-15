# codalu v2

Design for Calu's code honesty queries · 2026-12-15

## 1. Decision

Build a small, incremental index that answers **which previous honesty judgements
can this change invalidate, and why?** Calu supplies the versions under review.
codalu finds the relevant code and declarations. Calu judges meaning, remembers
the results and decides when a checkout is clean.

The first deliverable is a Python query running in tracking mode, measured on
real edits. It must find an unchanged caller, explain a skipped caller, and say
when the search could not be completed. The next language is TypeScript.

Use the simplest rule that preserves the review work. When a precise answer
would require another type checker, keep the candidates and measure their cost.
Add precision where it saves significant work. A missed caller takes priority
over speed, and speed over the convenience of a single implementation for every
language.

### Authority and scope

This document specifies the design to implement. The owner's requirements keep
their numbers in [DESIGN.md §2](DESIGN.md#2-requirements-stated-by-the-owner).
[NOTES.md](NOTES.md) records how they were decided. The rules and staging below
are design decisions derived from those requirements and the two reviews. They
do not record new owner decisions. R38 supersedes R5. R4 still governs claims
that execution is impossible.

| Owner decisions | Where this design implements them |
|---|---|
| One level of usage search, broad candidates, reasoned exclusions, Calu judges meaning (R1–R10, R25–R26, R41) | §§2–5 |
| Declarations, hierarchy, protocols, imports, configuration, incremental updates (R11–R17) | §§4–7 |
| Mandatory contracts and special methods (R31, R35–R36, R38, R44) | §3 |
| Languages, native tools, macros, documents (R18–R19, R29–R30, R32) | §§4, 7–8 |
| Lint and optional fixes (R20–R21, R27, R33–R34) | §8 |
| Dependency idioms, scanning, traces and persistence (R39–R40, R43) | §7 |
| Quality, records, clean-room design, Calu integration, targets and technology (R22–R24, R37, R42, R45) | §§6, 9–10 |

The product boundary is the [code honesty explainer](../../CODE_HONESTY_EXPLAINER.md).
A unit is a function, method, class or the top-level code of a module. Its
contract is what a reader may rely on from its name, signature and documentation.
Decorators, bases and declarations used through an interface can change that
meaning. A site is a place that uses or selects code. A binding is a requirement
for an implementation to satisfy a particular declaration or convention.

## 2. What a query returns

There are three separate questions. Can this site use the target? What work
follows? Did we search the intended scope? Keeping them separate is what makes
the override rule and the broad search compatible.

### 2.1 Evidence at a site

| Answer | Meaning under the stated assumptions |
|---|---|
| `reaches` | There is a supported way for the site to use the target, even in a function nobody calls. |
| `ruled_out` | A specific rule excludes the target for every alternative. |
| `unknown` | The evidence does not settle the relationship. Keep the candidate. |

Each answer identifies its site, kind, owning unit or configuration location,
target, reason and supporting declarations. A reason for exclusion must be
checkable, such as a different immutable import binding. A receiver declared
as a base class is **never by itself evidence that an override cannot run**.

### 2.2 Work for Calu

| Action | What Calu receives and does |
|---|---|
| `review` | A unit or configuration entry and the uses that may have changed its meaning. Judge it once with all relevant changes. |
| `resolve` | An uncertain relationship and the missing evidence. Determine relevance or conservatively review the owner. |
| `conform` | An implementation, a required declaration or convention, and the evidence that binds them. Check the obligation or reuse a valid judgement. |
| `compare` | Old and new declarations behind an unchanged use. Decide if the effective promise changed. |

A site can contribute several actions. A hundred sites can cite one
`conform` action. A site with no work must have an exclusion reason, a reference
to the obligation covering it, or an explicit scope rule. Calu keeps the
obligation pending until it has a verdict. A failure is a finding at the
implementation. A missing verdict cannot discharge a review.

### 2.3 Coverage of the query

Every reply identifies the checkout, input versions, scope, adapter versions,
assumptions, known limits and any gaps. A gap names the affected file, region
or relationship, its cause and what a broader review would need to cover.
An empty set of sites with gaps is an incomplete answer. If the worker fails
to reply, the client produces that same outcome for the whole request.

An `unknown` site is work at a known location. A gap means there may be work
we could not enumerate. Calu can retry or review a wider scope. In tracking
mode it displays unresolved work without blocking. At an enforced boundary
it must settle in-scope gaps or leave the review pending under its normal
decision policy. codalu never returns a verdict that a checkout is clean.

## 3. Dispatch, obligations and the choice of behaviour

### 3.1 A concrete example

Suppose `Circle.draw` changes. Its class derives from `Shape`. A project also
uses some circles as `Drawable`. The following are independent results.

| Site or relationship | Result |
|---|---|
| `c.draw()` with `c: Circle`, or a subclass inheriting the method | Review the caller. |
| `s.draw()` with `s: Shape` | Dispatch can reach the override. Check `Circle.draw` against `Shape.draw` once. Ordinary callers relying only on that promise need no individual review. |
| `d.draw()` with `d: Drawable` | Use the corresponding obligation where a binding is established. Retain unresolved providers as described below. |
| `x.draw()` with `x: Any` | Resolve the site. |
| `q.draw()` with a known unrelated implementation and no possible shared dispatch | Rule out, explaining the lookup. |
| `RoundButton.draw` overrides `Circle.draw` | Check the override against the new promise. A call to the changed method via `super()` also counts as a use. |
| A branch first checks `isinstance(s, Circle)` | Keep a concrete use in the branch. The code can rely on a stronger promise than `Shape.draw` makes. |

If `Shape.draw` itself changes, review its callers and recheck its implementations.
If those users' own promises stay the same, propagation stops. Calu initiates
each further step only after judging a change of meaning (R41).

### 3.2 Establishing bindings

1. **Inheritance.** For each required member, bind the implementation selected
   for the concrete class to the declarations it must satisfy. Keep the class
   context, including when it inherits the implementation from another base.
   With multiple inheritance, consider the lookup order for each applicable
   concrete class. Keep uncertain cooperative `super()` calls as candidates.
2. **Use as a protocol.** Record where a value crosses into a declared role
   through an argument, assignment, field, return or supported container.
   Bind the implementations the value can supply to the required members.
   The presence of a method named `close` alone creates no obligation.
3. **Convention.** Report the language convention for the special methods in
   §4. Calu enforces it on the implementation.

The obligation includes all applicable promises. If a `BasePool` value is handed
over as a `Closeable` that promises idempotence, check possible `SubPool.close`
overrides against that promise too. The current body of `BasePool.close` might
happen to be idempotent while its documentation promises less. Do not infer
transitivity from a previous pass on that body.

Keep the places that establish a binding as witnesses. Remove the obligation
when its last witness goes away, unless inheritance or convention still
requires it. A new witness can require a check on an unchanged implementation.
An external obligation cannot be fixed by editing project documentation to
excuse incompatible behaviour.

**Unknown providers cost work.** For `dispatch(x: Any)` passing `x` to
`finish(p: Closeable)`, retain a possible hand-over under `Closeable.close`.
When `Pool.close` changes, return the hand-over and relevant use for resolution
even if neither mentions `Pool`. A structural member-name match narrows the
search only where the member sets are known. Incomplete shapes remain possible.
When the adapter cannot enumerate providers, retain the affected role's uses
or report a gap. A lint warning alone cannot settle it.

### 3.3 Who selected the implementation?

```python
def report(rows: list[str]) -> list[str]:
    """Return the rows sorted by length."""
    return my_sort(rows, ByLength())
```

Suppose `my_sort` takes a `Callable` and invokes it. If `ByLength.__call__`
starts writing a file, `my_sort` can still honestly say it uses the supplied
comparator. Reviewing only the dispatcher will never reach `report` under R41.
The choice of `ByLength` is itself an immediate use of its behaviour.

For a callback, strategy, command or other role whose promise leaves the
changed behaviour to the implementation, review the places choosing it.
Include direct function references, concrete values passed or returned,
registrations, configuration targets and conversions to a wider type.
Follow simple aliases. Where the hand-over cannot be located precisely, retain
constructions and references of the concrete provider as candidates. Include
subclasses that inherit the implementation.

codalu supplies these candidates together with the binding, grouped by
implementation and role. Calu decides once for the change whether the role's
promise covers the changed behaviour. If it does, ordinary uses through that
role are covered by conformance. Otherwise Calu considers the selectors. If
there is no identifiable selector or usable declaration, retain unresolved
uses as well. A bare signature can impose a calling convention while saying
nothing about effects. No semantic classifier belongs in an adapter.

## 4. Candidate generation and cheap resolution

The broad layer owns discovery. It takes the union of both versions' spellings,
local aliases, import and re-export names, syntactic forms and relationships
below. Index identifiers and words independently enough to search current text
when parsing fails. The fast layer explains exclusions. An optional type tool
can refine an existing candidate. Its list of references never defines the
search universe.

| Source | Required behaviour |
|---|---|
| Names and imports | Resolve lexical scope, qualified names, renames and re-exports. Follow direct assignments such as `publish = save`. A parameter or mutable alias can carry the target. Keep unresolved rebinding, cycles and wildcard exports visible. |
| Functions and classes | Cover direct calls, references, decorators, factories and construction through a class value. Include inherited and generated construction. In Python distinguish `__new__`, `__init__` and instance `__call__`. A promised class factory constrains its implementations. Ordinary subclass construction alone does not promise the base constructor's signature. |
| Members | Record calls, bound references, reads, writes and deletes. Give getters and setters distinct identities. Distinguish static, class and instance dispatch. Keep the overload group and body together. Exclude by arity only when possible counts are disjoint, accounting for defaults, variadics and spreads. |
| Implicit calls | Index calls of values, context management including async forms, attribute hooks, awaiting and construction by syntax. A query for `__call__` must find `f(x)` without that spelling. |
| Conventional operations | Equality, hashing, ordering, representations, truth, length, copying, destruction, indexing, iteration, membership and arithmetic use Calu's convention checks (R44). Do not enumerate every implicit use. Preserve explicit named references. |
| Execution at definition time | Assign defaults, decorators, class bodies and module initializers to the unit that executes them. Also return the affected declaration when its promise may change. A module-level effect makes relevant imports uses of the module. Mere type mentions and import plumbing serve resolution without forcing a body review. |
| Text and configuration | Recognize qualified names, entry points, literal lookups, patch targets and format-specific keys. A Hydra `_target_` returns file, key path, target and sibling arguments. Flag unresolved interpolation. Keep short names in lookup or registry positions as candidates. Exclude ordinary prose, comments and documentation. |
| Dynamic forms | Flag computed lookups and calls through their results. Unconstrained computed identifiers, generated members and arbitrary runtime rebinding are stated limits. Keep recognizable uncertain sites. Macro text hits go to Calu when expansion is unavailable. |

### Local type rules

Start with declared parameters, fields and returns, `self`, `cls`, constructors,
simple assignments including `self.field = parameter`, direct chains and common
container elements. Preserve concrete evidence through a wider annotation.
Combine possible assignments conservatively. Keep an unresolved alternative
when an input is unknown. Handle obvious guards or keep the possibly narrower
use. An unfamiliar decorator can replace the function, so its result may be
unknown even when the original signature is clear.

For a union, a possible hit survives. Exclusion requires every branch to
exclude. Null, `None` and `undefined` cannot dispatch a project method.
Thus `Square | None` can exclude `Circle.draw` if `Square` can. A missing
member on an extensible base is different. Check possible subclasses,
structural providers and dynamic lookup before excluding. A type variable's
bound alone cannot discard a more specific use.

Trust declared contracts within R33's honesty assumption. Record casts,
annotations fed by an unknown value and other unchecked boundaries as evidence
for Calu. An unreviewed claim cannot be the sole reason to drop work. Revisit
the claim when its recorded origin changes, including a configuration target.
Treat `Any`, opaque aliases and unresolved dependency results as unknown.
The design assumes honest reviewed declarations and the configured checkout
and environment. It makes no claim of completeness for arbitrary runtime code.

## 5. Reviewing a change

### 5.1 Inputs and lifetime

Calu supplies a checkout, scope, a previous view and the proposed or current
view. A view is an immutable set of paths, content identities and resolution
inputs. A disk refresh creates a view. An overlay replaces, adds or deletes
files in a view without writing them. This supports pre-edit questions and
review of a group of changes together.

The previous view is the one **against which the affected users were last
judged**. If A changes to B and then C while B is pending, review A against C.
Group targets by their previous view when they differ. Calu retains or can
resupply the necessary contents across worker restarts. If the old view is
unavailable, review a broader affected scope and report what was lost.
An absent old view never means that the old code had no users.

### 5.2 One batch

1. Refresh once. Freeze the two views and identify changed, added, removed and
   relocated definitions, including changes to signatures, documentation,
   decorators, bases and execution at module load. Return the corresponding
   contract parts to Calu. A body edit still needs local honesty review.
2. Check for **changed relationships**, even if no target's own text changed.
   Invalidate affected importers and re-exporters, subclasses, role hand-overs
   and users of changed declarations. Compare old and new resolutions. Return
   changed endpoints to Calu for `compare`, and new or changed obligations for
   `conform`. Retain uncertain matches as removals and additions.
3. Calu identifies contracts whose meaning changed, including effective
   contracts behind aliases and inherited members. For those targets, query
   both views. Union the candidates before excluding anything. A current
   exclusion cannot erase an old use. Map old sites to surviving owners,
   reporting uncertain mappings. Removed owners need no current body review.
4. Group the work by current owner and obligation. Keep every reason and
   source span. Calu resolves relevance, checks conformance and reviews the
   affected owners. It repeats the search only for newly changed promises.
   Deduplicate the same work for the same inputs, including mutually recursive
   calls. An unfinished cycle stays pending.
5. Before accepting a result, Calu checks that the reviewed inputs still
   match. Discard superseded results and repeat affected work. A proposed
   edit's results apply only if the actual contents match.

For example, a facade switches `from .local import save` to
`from .remote import save`. Neither implementation changed. Step 2 finds
that the same import in `backup` now denotes a different declaration. If Calu
finds a changed promise, step 3 returns the unchanged `backup`. The same
procedure covers changing a base class, changing a parameter to a protocol,
or merging a branch into a checkout with different callers.

Start with coarse invalidation. Walk reverse imports to a fixed point and
reconsider affected classes and hand-overs. If a configuration change or
unresolved import can affect everything, reconsider the checkout. Repeat
resolution locally before sending work to a model. There is no persistent
whole-program graph of inferred types or judgements.

## 6. Index and process

### Facts and lookup

Keep project facts in memory. An adapter produces immutable facts per file.
Store source spans, definitions, scopes, imports, type expressions, assignments,
member uses, call forms, value transfers and indexed words. Keep source content
available by digest for extracting evidence. Drop parser trees after extraction.
Share syntax facts by content, language, parser version and mode. Resolve paths,
module names, environments and scope separately per checkout.

Maintain small reverse indexes from words and forms to files, names to
definitions, modules to importers and base names to possible subclasses.
For structural hand-overs, index required member names to possible role
declarations and the parameters, fields and returns that use them. Follow
references to those destinations to find value transfers. Thus a query for
`Pool.close` can find `finish(p)` without either name in the call. Anonymous
structural types get a declaration identity at their source span.

Keep these links syntactic where possible. Resolve the ambiguous ones once
per batch. For relationships the index cannot narrow, scan the batch's
relevant transfer facts once. A fallback that exceeds its budget returns
partial evidence and a gap. Measure this path separately for TypeScript.
Optimize a demonstrated bottleneck before adding another maintained index.

### Freshness and failure

Calu supplies the scope for hidden, ignored, excluded and generated paths.
Distinguish files used to resolve names from files subject to judgement.
All project searches stay inside one checkout. Before a batch, reconcile the
file list including additions and deletions. Use identity, size and change and
modification times as hints. Hash changed, explicitly touched and ambiguous
files, including files near the previous scan. Retry reads that change while
being captured. Notifications can reduce cost, but never establish freshness.

For enforcement, validate the view against Calu's authoritative content
manifest or reconcile by content when freshness is uncertain. Include scope,
resolver configuration and relevant dependency identities. If a consistent
view cannot be established, report a gap. This checks the state at review
acceptance. Coordinating further writes and execution belongs to Calu.

A broken file gets a current text search and uncertain candidates. Retain
last-good facts only as labelled hints. Invalidate exclusions in other files
that relied on lost definitions or exports. A text search alone cannot recover
an alias or an implicit invocation. Record residual gaps even with zero hits.

### Process and protocol

Use a separate Rust process under the session user, reusable across that
user's sessions with distinct checkout handles. Calu owns process limits,
restarts, persistence and review policy. The worker reads inputs and writes no
project or cache files. The Rust workspace, binary and tracer use MIT as
decided in R45. Exclude Affero licences. Keep parser APIs behind adapters.
Use the pinned Ruff parser for Python, oxc for TypeScript and JavaScript and
a position-preserving YAML parser. Ship the binary separately from the thin
Python client.

Use versioned JSON-RPC over standard input and output, one message per line.
Generate the message schema from Rust types. Negotiate capabilities at startup.

| Request | Result |
|---|---|
| `open`, `refresh`, `overlay`, `release` | Manage checkout and immutable view handles, including supplied old contents. |
| `outline`, `contract`, `types`, `imports` | Units, declaration parts, hierarchy, possible structural matches, aliases and exports. |
| `changes` | Changed units, resolution differences and binding changes between views (§5, steps 1–2). |
| `impact` | One level for a batch of changed targets, with site evidence, actions and coverage (§5, steps 3–4). |
| `callees` | Uses within a unit and the declarations visible there, with ambiguity preserved. Reuse the same resolver for local honesty review. |
| `bindings` | Obligations of a unit or established by a file, including witnesses and unresolved providers. |
| `lint`, `stats` | Diagnostics, reasons, counts and timings. |

A location includes a checkout-relative path, content digest and half-open
UTF-8 byte range in the decoded source. A unit identity within a view includes
its lexical path, kind and declaration discriminator. Preserve separate
overloads and accessors. Cross-view matching is explicit. Every response
that carries evidence names its view. Lost handles, cancellation, timeouts,
unsupported capabilities and truncated output never become successful empty
answers.

## 7. Dependencies

**Decision on P2.** Read the declarations needed for inheritance and typed
hand-overs on demand, including member signatures, documentation, aliases,
bases and relevant parameter types. Use source or stubs from the selected
environment. Start with explicit search roots and known idioms. Defer broad
package scans and general inference of dependency return types. Do not start
an interpreter or run project build steps to discover declarations.

A dependency type name alone excludes nothing. A dependency declaration that
requires a member can establish an obligation. Its presence alone does not
prove the dependency calls that member. A parameter typed as `object`, a
generic or an uninformative union may leave behaviour open. A dependency can
also return a project value originally passed to it.

### Initial coverage

Use a small table of explicit relations such as `Module.__call__` invoking
`forward` on its receiver, `Thread.start` invoking `run`, and `closing`
invoking `close` on an argument. Each rule names a resolved symbol, receiver
or argument position, applicable versions and possible member. Return the
project call as a site. Include inherited implementations and the selector
where a concrete class is known.

For other calls, keep plausible project values crossing the boundary as
hand-over candidates when their role does not settle the question. Group by
dependency declaration, argument position and member, preserving the actual
sites. If the applicable boundary cannot be enumerated, report the limit.
The initial implementation must identify its partial R39 coverage. The absence
of a table entry cannot exclude a call.

### Later coverage required by R39, R40 and R43

* **Scan.** Persist direct attribute-name sets per package. Combine them in
  the selected environment at query time. Measure the number of remaining
  hand-overs for common names against the simpler fallback. A negative scan
  can justify an exclusion only within a fully covered, literal-name path.
  Native callbacks, dynamic lookups and unresolved forwarding defeat that
  assumption. Always consult positive idiom and trace evidence.
* **Trace.** Collect positive observations during permitted tests. Keep the
  observed call, project location, implementation and any reliable receiver
  or argument mapping. Deferred callbacks, native calls and RPC may have no
  attributable registration site. Retain partial observations as such. A
  missing trace rules out nothing. No query requires executing the project.
* **Persist.** Calu writes recomputable scan data keyed by artifact content,
  scan format and extractor version. Resolve installed variants, stubs and
  transitive dependencies per environment. Keep shipped rules, observations
  and model judgements distinct. Observations remain project-scoped unless
  independently validated. Never generalize one negative judgement across
  arbitrary arguments, versions or projects.

## 8. Type tools, lint and language order

The first Python path works without a language server. After measuring it,
try an optional pointwise type query for groups of unresolved expressions.
Batch by view and tool. Use a tool only when it can see the same contents
and environment, including overlays. Apply the ordinary exclusion rules to
its evidence. Stale, missing, conflicting or ambiguous answers leave the site
unresolved. Measure startup, memory and waiting time as well as saved reviews.
Select a threshold from that comparison. The tool is optional in every mode.

The linter reuses these diagnostics. Require declared function inputs and
outputs where the language policy calls for them. Suggest a tighter type for
an unknown receiver when its member name occurs in the project. Point to the
cause, including dependency results, dynamic lookups and unchecked claims.
Use existing checker diagnostics where they suffice. Preserve the distinction
between required declarations and optional suggestions.

Later, offer reviewed fixes from static inference or sampled types. Validate
proposals against an overlay. Explain unchecked inputs, untested alternatives
and changes to runtime behaviour. A sample cannot establish the full type of
a value. Never apply fixes automatically.

Build Python first. Exercise one TypeScript structural callback in the early
corpus, then implement TypeScript using the same evidence and work model.
Prefer a pointwise tool for contextual types, generics and mapped types.
Evaluate native tools for Rust and then Kotlin before writing more inference.
Keep broad candidates for unresolved macro and generated-code cases. Tools
that require running project code must respect Calu's execution policy.

## 9. Acceptance criteria

### Correctness

Maintain small projects with two or more versions and expected **review
work**. Each case specifies required owners, declarations, obligations,
permitted exclusions and expected gaps. Run the same queries after a cold
build, incremental updates, overlays and worker restart. Compare the answers
apart from ordering and ephemeral IDs.

| Change or condition | Required observation |
|---|---|
| The explainer's `upload_key` changes, `sync` does not | Review `sync`. Stop there if its promise survives. Include an uncalled user too. |
| An override conforms, then violates the base promise | One obligation covers ordinary base callers. The violation is a finding at the override. Neither dispatch is ruled out. |
| An open comparator gains a side effect | Find `report` even when `my_sort` retains its promise. |
| A subclass inherits a protocol obligation through a hand-over | Check that subclass against the protocol. Removing one of two witnesses leaves the obligation in force. |
| An `Any` value crosses a protocol boundary | Return unresolved work even without a concrete class name at the hand-over. |
| A union contains null, a guard narrows a base, or a dependency lacks a declared member | Exclude only the impossible alternatives. Retain possible concrete dispatch. |
| A re-export, base, parameter type or environment changes | Detect the changed resolution or binding in unchanged files. |
| A getter changes, a default gains an effect, or a Hydra target changes | Select the read, the executing module or the configuration entry as applicable. |
| A half-written file introduces the only use, or a worker dies | No complete empty answer. Previous facts cannot justify an exclusion. |
| A → B → C outruns review, a branch merges, or two worktrees share identical files | Compare against the last judged inputs for the receiving checkout. Reject stale results. |

For supported cases require zero unexplained misses, zero false exclusions and
zero false clean outcomes in the Calu integration tests. A gap on a case that
requires successful resolution is a failed test too. Add a case for every
defect. Exercise unreadable files, repeated edits with preserved size and
timestamps, cycles, cancellation and parser failures.

Use independent runtime observations on real projects to look for missing
edges. Compare before importing observations from that run. Every observed
in-scope call must be accounted for, including calls covered by conformance.
An observation contradicting `ruled_out` fails the test. Traces supplement
the hand-written cases because they cannot test unexecuted paths.

### Performance

Retain R42's targets. The smaller project is about 500 Python files and
250,000 lines. The larger has 10,000 files and 3 million lines.

| Operation | Smaller | Larger |
|---|---:|---:|
| Build from scratch | < 1 s | < 10 s |
| Update one changed file | < 10 ms | < 10 ms |
| Discover changes before a batch | < 10 ms | < 100 ms |
| One typical target, tens of hits | < 20 ms | < 50 ms |
| One common name, thousands of hits | < 0.5 s | < 2 s |
| Memory | < 100 MB | < 1 GB |

The target for a cold dependency scan is under 30 seconds for approximately
9,700 Python files in 1.1 GB, with reuse for unchanged packages. On a
well-annotated project the target is fewer than 10% of text hits left
`unknown`. Count unique text locations per target before filtering, report
exclusions by reason, and show the ratio for actual candidate sites as well.
Report implicit forms, selectors, hand-overs and gaps separately so a low
percentage cannot conceal expensive work or missing coverage.

Report cold and warm timings, median and 95th percentile, peak memory,
machine and corpus. Separate discovery, extraction, resolution, validation,
transport, optional tool and model costs. Also measure end-to-end batches
including one large merge and repeated changes to common names. Record the
distinct owners reviewed, obligations reused, model requests, tokens and
elapsed time per changed contract. Compare against the same broad search
without fast exclusions. Investigate every lost expected review.

## 10. Delivery order

| Stage | Deliverable and decision |
|---|---|
| 0. Establish the baseline | Label representative real changes and the cases in §9. Prototype syntax, scope, imports and simple types on the same targets. Measure what each step removes and what it misses before extending inference. |
| 1. Python in tracking mode | Deliver one working path from two views to Calu's review work. Include obligations, open dispatch, conservative hand-overs, configuration, diagnostics and failure handling. Exercise a TypeScript structural example against the shared result format. |
| 2. Validate the fast path | Compare with broad review. Try a pointwise oracle on the remaining costly causes. Keep it where the total cost improves without losing required work. Establish the supported coverage for enforcement. |
| 3. TypeScript | Add the second adapter and measure structural hand-overs, contextual callbacks, accessors and incomplete edits. Apply the same acceptance criteria independently. |
| 4. Extend measured coverage | Implement and evaluate the persisted package scan, positive tracing, full protocol queries and optional lint fixes. Use observed costs and missing cases to order them. Evaluate Rust and Kotlin in that order. |

Enable enforcement for a supported scope only after Calu can account for
every expected review in that scope, recover from interrupted work and
demonstrate useful savings in tracking mode. Publish the measured results and
remaining limits. Keep the broad fallback for cases in which precision costs
more than reviewing the candidates. Deferred requirements remain visible
until implemented or explicitly changed by the owner.
