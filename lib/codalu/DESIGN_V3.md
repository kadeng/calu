# codalu: design, version 3

Status: reconciled design of 2026-12-15, written by Claude. It is a proposal until the
owner confirms the points of section 13. Nothing beyond the parser check is implemented.

codalu answers one question for calu's code honesty feature: after a change, which honesty
judgements of code that did not change no longer hold, and why? codalu finds the places and
the declarations. calu judges meaning, remembers the verdicts and decides whether a
checkout is clean.

This document is the design to implement. It rests on four others.

| Document | Role |
|---|---|
| `DESIGN.md` section 2 | The owner's requirements R1 to R45. They hold unchanged. This document records no new decision of the owner |
| `DESIGN.md` section 5.7 | The measurements of the two parsers |
| `DESIGN_REVIEW.md`, `CODEX_REVIEW.md` | Two independent reviews of the first design |
| `NEON_DESIGN_V2.md`, `CODEX_DESIGN_V2.md` | The two second designs that the reviewers wrote after reading each other |

Like the first design, this one does not refer to calu's present implementation (R24).

## 1. Goals, in this order

1. **No review is skipped without a reason that can be checked.** A missed caller stays
   verified for good. A candidate too many costs one judgement.
2. **Performance.** The targets of R42 hold.
3. **Simplicity.** codalu has few mechanisms. A mechanism is added when a measurement shows
   what it saves. Where a precise answer would need a second type checker, codalu keeps the
   candidate and counts it.

## 2. How this design relates to the two second designs

The overall approach follows `CODEX_DESIGN_V2.md`. The rules, tables and names follow
`NEON_DESIGN_V2.md` where they are more exact. Section 14 lists what was left out of both.

| Topic | Taken from | Reason |
|---|---|---|
| Three separate questions: can the site use the target, what work follows, was everything searched | Codex | It makes the conformance rule (R38) and a complete search compatible |
| One answer per site with four values | Neon | One field is simpler to consume than evidence and actions on two axes |
| calu decides whether a role's promise covers a behaviour; no classifier in codalu | Codex | It keeps meaning with calu (R7) |
| Views of old and new contents, the old one being the last judged state | Codex | A current-only index cannot find a relationship that disappeared |
| The table for receivers, the order for unions, the list of local type sources | Neon | They can be implemented and tested as written |
| The Python path works without a language server; a type tool is optional and comes after a measurement | Codex | A language server in the main path costs start time, memory and a second source of truth |
| The owner's requirements for the linter, the package scan and tracing stay and are staged | Codex | They are decisions of the owner. Neon's design makes them depend on later evidence and asks the owner to confirm that |
| No new index for hand-overs until a measurement asks for it | Codex | Simplicity |
| The request list and the reply shape with gaps | Neon | Concrete |

## 3. What a query returns

### 3.1 Four answers for a site

A site is a place that may use the target. The target is the unit whose contract changed,
for example `Circle.draw`.

| Answer | Meaning | Work for calu |
|---|---|---|
| `reaches` | The site uses the target, and the target is the declaration that the author of the site read | Judge the owning unit again |
| `covered` | The call can run the target, but the site sees another declaration, for example `Shape.draw` | None at the site. The obligation "`Circle.draw` conforms to `Shape.draw`" has to hold (3.2) |
| `unknown` | codalu cannot decide | A model reads the site |
| `ruled_out` | The site cannot run the target. The reason names the rule and can be checked | None |

The first design had three answers and gave `ruled_out` to a call through `Shape`. That
call does run `Circle.draw`. `covered` says so. A test follows from it: a call that is
observed at run time never has the answer `ruled_out`.

Every site names its kind, its location, its owner and its reason. The owner is the unit
that runs the site. A default value, a decorator expression and a class body run when the
module is loaded, so the module's top-level unit owns them, and the reply also names the
definition they belong to. A site in a configuration file has no unit. Its owner is the
file and the key path.

### 3.2 Obligations

An obligation says that an implementation has to conform to a declaration: `Circle.draw`
to `Shape.draw`. It carries both units, how it arose (5.3), its witnesses, and whether the
declaration has any documentation. Many sites cite one obligation, and calu judges it once
per pair of contents. calu gives one of three verdicts.

| Verdict | Consequence |
|---|---|
| conforms | The `covered` sites need no review |
| violates | A finding at the implementation (R38). For a declaration of a dependency or of the language, only a change of the code settles it (R35) |
| open | The declaration leaves the changed behaviour to the implementation, as `Callable` or a method `Task.run` documented as "run this task" does. The places that chose the implementation are reviewed (5.4) |

A missing verdict discharges nothing. calu keeps the obligation pending.

### 3.3 Coverage

Every reply names the view it was computed for (section 4) and lists gaps. A gap says that
codalu could not examine something it normally examines: a file that does not parse, a
declaration it could not find, a search that exceeded its budget. A gap names the paths or
the relationship and the cause. An empty list of sites together with a gap is an incomplete
answer. If the process does not reply, the client reports one gap for the whole request.

A limit of the current stage is not a gap. Limits are listed in section 11 and reported by
the `stats` request.

## 4. Views and the steps of one batch

A view is an immutable set of paths with their contents, plus the settings that resolution
needs. A refresh of the checkout makes a view. A view with replaced, added or removed files
makes another one without a write to disk, which serves a question before an edit. Views
share the facts of the files they have in common.

calu supplies two views. The new one is the state under review. The old one is the state
**against which the affected code was last judged**. If a file went from A to B to C while
the review of B was pending, the old view has A. calu knows what it judged and supplies the
old contents of the changed files. Without an old view codalu cannot find uses that
depended on what was there before, and calu reviews a wider scope.

One batch has four steps.

1. **`changes(old, new)`.** codalu compares the facts of the files that differ. It returns
   the units that were added, removed or changed, with the parts of their contracts in both
   views: signature, documentation, decorators, base classes, and the code that runs at
   module load.
2. The same reply lists **changed bindings**. A binding changed if a name in an edited file
   now leads to another definition, although no definition changed. There are three kinds.
   - A re-export: `from .local import save` became `from .remote import save`.
   - A base class: `class Report(LocalWriter)` became `class Report(RemoteWriter)`, so
     `Report.write` is another method now.
   - A declared type of a parameter, field or return that is a protocol or interface now or
     was one before. Hand-overs at unchanged call sites then create or end obligations.
   Each changed binding comes with the old and the new declaration.
3. calu decides which contracts changed in meaning (R41), including the contract behind a
   changed binding.
4. **`impact(old, new, targets)`.** For those targets codalu returns sites, obligations and
   gaps. It searches the new text for the old and the new names. A renamed method still has
   callers under its old name. It also returns the obligations that have to be judged again:
   those where the target is the implementation, and those where the target is the
   declaration, which are its overrides and the implementations handed over as it.

One batch covers one level (R41). calu asks again only for units whose own contract changed
in meaning. Before calu accepts a result it checks that the view is still the current one.

## 5. The rules

### 5.1 Names

A call of a function, a construction and a reference are decided by the name alone.

| The name at the site | Answer |
|---|---|
| leads to the target, through scopes, imports, renames, re-exports, or an alias that is assigned once at module or class level (`publish = save`) | `reaches` |
| leads to another definition: a local name, another import | `ruled_out` |
| has two possible bindings, comes through a wildcard import that cannot be listed, or is rebound at run time | `unknown` |

The search uses every name under which a file can see the target, in both views.

| Kind of site | When it is a site |
|---|---|
| call, construct, reference, decorate | Always. A reference is `callback = save` or an argument `key=by_length`: the unit that picks the function is reviewed, and codalu does not follow the value |
| import | Only when the target is the top-level unit of the imported module. An import of a function or a class is a binding, and its uses are the sites |
| annotation that names a class | Not a site |

### 5.2 Receivers

The site is `e.m`, a call, a read, a write or a delete. The target is `C.m`. `T` is the
declared type of `e` (5.7). Each language adapter supplies three relations.

- `runs(K, m)` is the definition that member `m` selects on class `K`, by the lookup order
  of the language. A catch-all hook such as `__getattr__` or an index signature is no
  definition of `m`; a class with such a hook is called dynamic.
- `holds(T)` is the set of classes a value declared as `T` can be: `T` and its subclasses
  in the project. For a protocol or interface it is the classes that inherit from it and
  the classes that are handed over as it (5.3).
- `lacks(K, m)` is true if no value declared as `K` can run any `m`. `K` is the null type
  or a primitive, or `K` is final without `m`, or all members of `K` are known, no class
  in `holds(K)` defines `m`, and none is dynamic.

For one member `K` of the declared type:

| Condition | Answer |
|---|---|
| `K` is `Any`, missing, not resolved, or a dependency type whose declaration codalu could not read | `unknown` |
| `runs(K, m)` is `C.m` | `reaches` |
| `runs(K, m)` is another definition `D.m`, and no class in `holds(K)` runs `C.m` | `ruled_out` |
| `runs(K, m)` is another definition `D.m`, and a class in `holds(K)` runs `C.m` | `covered` by "`C.m` conforms to `D.m`" |
| `K` has no `m`, and a class in `holds(K)` runs `C.m` | `reaches`: no declaration stands between the site and the target |
| `K` has no `m`, and `lacks(K, m)` | `ruled_out` |
| `K` has no `m` otherwise: `K` is dynamic, or not all of its members are known | `unknown` |

A union takes the strongest answer of its members in the order `reaches`, `unknown`,
`covered`, `ruled_out`, and keeps the obligations of all members. A type variable takes
the answer of its bound and is `unknown` without one.

Three additions complete the table.

- **Evidence of the concrete class.** If the answer is `covered` and the owning unit shows
  that the receiver is a `C`, the answer is `reaches`. The evidence is a construction
  assigned to the name (`x: Shape = Circle()`), a check such as `isinstance(x, Circle)` or
  `instanceof`, a class pattern, or a cast. The author then relies on what `Circle.draw`
  promises. A check that codalu cannot read gives `unknown`.
- **Protocols.** `holds` of a protocol is known only as far as the hand-overs are. If a
  value of unknown type is handed over as the protocol and `C` has the protocol's member
  names, the answer is `unknown` and not `ruled_out`.
- **`super()`.** `super().m()` in a method of `A` reaches the next definition in the
  lookup order of `A`. If a project class inherits from `A` and from another class that
  defines `m`, the answer for that other definition is `unknown`.

For the target `Circle.draw`:

| Declared type of the receiver | Answer |
|---|---|
| `Circle`, or a subclass that inherits `draw` | `reaches` |
| `Shape` | `covered` by "`Circle.draw` conforms to `Shape.draw`" |
| `Shape`, inside `if isinstance(x, Circle)` | `reaches` |
| `Drawable`, and a `Circle` is handed over as `Drawable` somewhere | `covered` by "`Circle.draw` conforms to `Drawable.draw`" |
| `Square \| None`, where no class inherits from both `Square` and `Circle` | `ruled_out` |
| A dependency class `Base` that does not declare `export`, for the target `MyModel.export` with `class MyModel(Base)` | `reaches` |
| A dependency type that codalu could not read | `unknown`, with a gap |
| `Any` | `unknown` |

### 5.3 How obligations arise

| How | When | Witness |
|---|---|---|
| Inheritance | A class runs `I.m` for member `m`, and a class later in its lookup order declares `m` as `D.m`. `D` can be a class of the project, of a dependency (R35) or a protocol named as a base. A class `X(Circle, Other)` binds `Circle.draw` to `Other.draw` | The class definition |
| Hand-over (R36) | A value with the declared type `T` goes where a protocol or interface `P` is declared: an argument, an assignment, a field, a return value, an element of a standard container. For each member `m` of `P`, the methods `runs(K, m)` of `T` **and of every subclass of `T`** are bound to `P.m` | The place of the hand-over |
| Convention (R31, R44) | `m` is a special method whose contract the language defines | The adapter's table |

- A subclass is bound to the protocol itself, not only to the method it overrides. The
  documentation of `BasePool.close` can promise less than `Closeable.close` requires, so
  conformance to the base method proves nothing about the protocol.
- A class that only has the member names of a protocol is not bound (R36).
- An obligation by hand-over lasts while a witness exists. `changes` reports the
  obligations that appear and disappear between two views.
- A value of unknown type that is handed over as `P` is recorded as an unresolved hand-over
  under `P`. It makes sites `unknown` as 5.2 says, so `Any` costs work and hides nothing
  (R25).
- Constructors are not bound by inheritance: a subclass may take other arguments than its
  base. A call of a class value, `cls(...)` or `factory()` with `factory: type[Shape]`,
  gives `reaches` for the constructor of `Shape` and `unknown` for the constructors of its
  subclasses.

### 5.4 The places that chose an implementation

```python
def report(rows: list[str]) -> list[str]:
    """Return the rows sorted by length."""
    return my_sort(rows, ByLength())
```

`my_sort` takes a `Callable` and calls it. If `ByLength.__call__` starts to write a file,
`my_sort` is still honest: it calls what it was given. The call in `my_sort` is `covered`
by "`ByLength.__call__` conforms to `Callable`", and `Callable` promises nothing about
effects. `report` chose `ByLength`, and its documentation is the one that became wrong.

A selector is a place where a value that is known to be a `C` is handed to code that sees
a wider type. For an obligation of `C.m`, codalu returns the selectors as sites with the
answer `reaches` and the kind `select`:

- the hand-overs that are the witnesses of the obligation,
- the units that construct a `C`, or a subclass that inherits `m`,
- the units that pass, return or store a name declared as `C`.

codalu returns them in two cases: calu asks for them after it judged the obligation
`open`, and without being asked when the declaration has no documentation at all. A
declaration without documentation promises nothing that could cover a behaviour. Whether a
documented promise covers a behaviour is a question of meaning, and calu answers it.

### 5.5 Uses without the name

- **Special methods where the class decides** (R44): `__call__`, `__enter__` and
  `__exit__` with their async forms, attribute hooks, `__await__`, constructors. The
  adapter has a table from each to the forms that invoke it. The search matches the form,
  and 5.2 decides by the type of the operand. For `__call__` the form is a call whose
  callee is a value.
- **Special methods under a convention** (R44): equality, hashing, ordering, text forms,
  truth, length, copying, destruction, item access, iteration, `in`, arithmetic. codalu
  reports the obligation by convention and no sites.
- **Accessors.** A getter, a setter and a deleter are three targets. A read of `order.total`
  is a site of the getter, an assignment a site of the setter.
- **Overloads.** The overload signatures and the body form one group. A call is ruled out
  by its argument count only if no count it can have fits any signature. A call with
  `*args`, `**kwargs` or a spread is never ruled out this way.

### 5.6 Text and configuration

| Text | Answer |
|---|---|
| The full qualified name of a project unit in a string literal or a configuration file: `shapes.Circle.draw`, `shapes.cli:main`, a target of `mock.patch` | `reaches` |
| A short name in a position that looks a name up: `getattr(x, "draw")`, a value of a registry key in a configuration format the adapter knows | `unknown` |
| A word in prose, a comment, documentation or any other string | Not a site (R32) |

The adapter for Hydra and OmegaConf returns for a `_target_` the file, the key path, the
unit, the sibling keys as argument names, and interpolations it could not resolve.

### 5.7 Where declared types come from

codalu computes an upper bound and does not follow control flow (R10). A local name has
the union of the types of all its assignments. An assignment of unknown type adds
`unknown` to the union. The first version for Python reads these sources.

1. Annotations of parameters, returns, variables and fields.
2. `self`, `cls`.
3. `self.attr = value` in the methods of a class, as the union over the class.
4. A construction, and a copy of another name.
5. The declared return type of a function or method of the project, also along a chain
   such as `self.scene.active().draw()`, the type of a property, and the result of `await`.
6. `with f() as x`, `except E as e`, a loop or a subscript over a standard container, and
   the unpacking of a declared tuple.

- **Decorators.** A call of a decorated function keeps the declared return type only if
  the decorator is in the adapter's table of decorators that keep the signature, its own
  declaration shows that it returns what it was given, or the project's settings list it.
  Otherwise the result is `unknown`.
- **Claims.** An annotation or a cast on a value of unknown type is a claim (R33). codalu
  uses it and marks every answer that rests on it with the location of the claim. calu
  judges a claim when it is written and decides what an unjudged claim is worth.
- **Not in the first version:** type arguments of the project's own generic classes, the
  types of callback parameters that come from the context, and the computed types of
  TypeScript. They give `unknown`. Section 9 says what may settle them later.

## 6. Dependencies

A dependency is code that the project uses and does not contain. Three rules hold from the
first version.

- **A dependency type alone rules out nothing.** codalu reads the declaration of a
  dependency type when the project inherits from it, declares a receiver with it or hands
  a value over as it. It reads the member names, the base classes, the signatures and the
  documentation. For a dependency function that receives a value of a project type it
  reads the parameter types, to find protocols. It reads source and stub files below the
  search roots that calu passes. It starts no interpreter and no build. A declaration that
  cannot be found gives `unknown` and a gap.
- **A table of idioms** (R39) names functions of dependencies that call a member on their
  receiver or on an argument: `Module.__call__` calls `forward`, `Thread.start` calls
  `run`, `closing` calls `close` on its argument. An entry names the function, the
  position, the member and the versions it holds for. The project's settings can add
  entries. A project call of such a function is a site, decided by 5.2 on the receiver or
  the argument: `model(x)` with `model: Model` gives `reaches` for `Model.forward`.
- **A missing entry rules out nothing.** It is a limit (section 11).

The package scan, the traces and the persistent store (R39, R40, R43) come in stage 4. The
reviews found three defects in the first design of the scan, and the later design has to
avoid them.

- A name set that includes the packages a package depends on contains every everyday name.
  It cannot narrow anything. The scan keeps the names that each package uses itself, and
  the one exclusion it supports is global: no installed package uses the name at all.
- A table entry or a trace that shows a call always wins over a scan that found nothing.
- Stored scan data is keyed by the content of the package's files and the version of the
  scanner, not by name and version. Observations from traces stay with the project that
  made them. A model's "does not call" for one call site is never a rule for other
  arguments, versions or projects.

A trace only adds, as the first design said. It also has limits that the first design did
not name: a callback that an event loop starts has no project frame above it, and a call
across processes is not connected.

## 7. The index

**Facts per file.** An adapter turns one file into immutable facts: definitions with their
spans and contract parts, scopes, imports and aliases, assignments, type expressions, the
sites with a short form of their receiver and arguments, and the words of the file for the
text search. The key is the content hash, the language, the parser mode and the version of
the extractor. Two views, and two worktrees, share the facts of a file with the same key.
codalu keeps neither syntax trees nor source text.

**Tables per view.** Word to files, qualified name to definition, type to direct subtypes,
module to importers, member name to the types that declare it. A view differs from another
by the facts of the changed files, so the tables of two views share their structure.

**Everything else is computed per batch** and remembered for the batch: where an import
leads, `runs` and `holds`, the types of receivers, the witnesses of hand-overs. A hand-over
is found from the member name: the protocols that declare it, the parameters, fields and
returns declared with them, and the calls of those functions. No table is kept for this
until a measurement shows the need. A search that exceeds its budget returns what it has
and a gap.

**Scope.** calu passes the scope: the files codalu may read to resolve names, and the
files that are subject to judgement. A file that is excluded from judgement can still
resolve an import. codalu does not derive the scope from `.gitignore`. A search never
leaves the checkout.

**Freshness.** codalu refreshes once per batch, not once per target. It lists the files in
scope and compares size, modification time, change time and inode with the last view. It
hashes every file that differs and every file that was modified within two seconds of the
last scan, because a rewrite of equal size in the same clock tick shows no difference.
calu can ask for a comparison of all contents, for example before it accepts a commit in
the mode `enforce`. A view is identified by a hash over its paths, content hashes and
settings.

**A file that does not parse.** codalu searches its current text for the words of the
query and returns the hits as `unknown` sites owned by the file, with a gap. Names that
other files resolve through this file become `unknown`. The facts of the last content that
parsed serve as an outline for a person and justify no answer. The first design kept them
for TypeScript, which would have hidden a use that the broken edit added.

## 8. Process and protocol

The decisions of R45 hold: Rust, a process of its own, a parser in Rust per language
(Ruff's parser, oxc, a YAML parser that keeps positions), the MIT licence. The process runs
as the user of the session and serves that user's checkouts. It writes no file; what has
to be stored, calu stores. The protocol is JSON-RPC 2.0 with one message per line, and the
message types in Rust generate its schema.

| Request | Result |
|---|---|
| `open`, `view`, `release` | A checkout with its scope and search roots. A view from the disk or from another view with replaced contents |
| `changes(old, new)` | Changed units with their contract parts, changed bindings, obligations that appeared or disappeared |
| `impact(old, new, targets)` | Sites, obligations and gaps for one level; selectors on request |
| `unit`, `outline`, `types` | The contract parts and the location of a unit; the units of a file; the types and their hierarchy |
| `bindings` | The obligations of a unit, or those a file establishes |
| `callees` | The definitions that the sites inside a unit lead to, with their contract parts (section 13, point 4) |
| `lint`, `stats` | Diagnostics; counts by answer and by cause, timings, the limits in force |

A location is a path relative to the checkout, the content hash and a byte range. The
identity of a unit in a view is its path, its qualified name, its kind and a discriminator
for overloads and accessors. A renamed unit appears as one removed and one added unit. A
lost view, a timeout and a cancelled request are errors and never an empty result.

## 9. Type tool, linter, languages

- **Type tool.** The Python path of stage 1 works without one. After the measurement of
  stage 2, a tool with full type inference may be asked for the type of single expressions
  at `unknown` sites. Its answer goes through the rules of section 5 like any declared
  type. It is used only if it reads the same contents as the view, and a missing or late
  answer leaves the site `unknown`. A tool's list of references is never used.
- **Linter** (R20, R21, R27, R34). The linter reports what the `unknown` answers already
  say: a missing declaration at its origin, where the member name is the name of a project
  unit. It reports claims (5.7) and values from dynamic lookups. Its required rules are
  annotations on the inputs and outputs of functions; existing checkers cover these where
  a project already runs one. Fixes are offered after stage 2, checked against a view with
  the fix applied, and never applied by codalu.
- **Languages** (R18, R30). Python first, then TypeScript. One TypeScript case with a
  structural interface is in the test cases from stage 1, so that the shared reply format
  is tried on a second language early. Rust and then Kotlin are evaluated on native tools
  before any inference is written for them.

## 10. Tests and measures

- **Cases of two or more versions.** Each case is a small project in an old and a new
  state with the expected work: the units to review, the obligations, the allowed
  `ruled_out` answers and the gaps. The same case runs after a build from nothing, after an
  incremental update, through a view with replaced contents and after a restart, and the
  four replies are equal. Every defect found later becomes a case.

  | Case | Expected |
  |---|---|
  | The explainer's `upload_key` changes and `sync` does not | `sync` is reviewed, also in a function nobody calls |
  | An override conforms, then violates its base | One obligation covers the callers through the base; the violation is a finding at the override; no such call is `ruled_out` |
  | A comparator object gains an effect | `report` is found although `my_sort` stays honest |
  | A subclass of a class that is handed over as a protocol overrides the member | The subclass is bound to the protocol; with one of two witnesses removed the obligation stays |
  | A value of type `Any` is handed over as a protocol | `unknown` work, although no class is named at the hand-over |
  | A union with `None`; a check for the concrete class; a dependency type without the member | Only the impossible members are ruled out; the checked branch is `reaches` |
  | A re-export, a base class or a parameter type changes | The changed binding is reported and reaches code in unchanged files |
  | A getter changes; a default value gains an effect; a Hydra target's constructor changes | The read, the module's top-level unit, the configuration entry |
  | A half-written file adds the only use; the process dies | A gap, and no empty answer |
  | A file goes from A to B to C while a review is pending | The comparison is A against C |

- **Traces.** A tracer records the calls between units while the tests of a real project
  run. For each recorded call codalu has to give `reaches`, `covered` with its obligation,
  `unknown` or a gap. A `ruled_out` or a missing site fails. The comparison runs before any
  fact from that trace enters codalu. Traces say nothing about code that did not run, so
  the cases above stay.
- **Robustness.** No input makes an adapter crash or hang; a panic in one file marks that
  file as unparsed.
- **Performance.** The targets are those of R42. A run reports the time for the refresh,
  the extraction, the resolution and the transport, and the peak memory.
- **The cost for calu.** Per changed contract: the units to review, the obligations, the
  `unknown` sites by cause, and the gaps. The share of `unknown` among text hits (R42) is
  one of these numbers and does not stand alone, because a use that the index misses does
  not appear in it.

## 11. Limits

These are known and are reported by `stats`. None of them is a gap.

- Names that are computed at run time, generated members, and code run by `eval` (R26).
- Code inside macros where no expansion is available (R29).
- Callers outside the checkout.
- Until stage 4: a dependency function that calls a member on a value it was given and is
  neither in the table of idioms nor declares a protocol for that parameter.
- A wrong claim that calu accepted (R33).

## 12. Stages

| Stage | Content | Decision it prepares |
|---|---|---|
| 0. Measure first | A set of real changes from calu's history with the expected reviews, and the cases of section 10. A prototype of the facts, of 5.1 and of the first sources of 5.7 on the same changes. It reports what each rule settles and what it misses | Which sources of 5.7 are worth their code |
| 1. Python, tracking | One path from two views to calu's work: `changes`, `impact`, the four answers, obligations, selectors, text and Hydra, declarations of dependencies, the table of idioms, gaps. calu runs it in the mode `track` next to its broad search | Whether codalu finds the same work with fewer judgements |
| 2. Validate | The comparison with the broad search on real sessions. The type tool on the causes of `unknown` that cost most. The linter's diagnostics | Whether the type tool pays; the scope that enforcement may rely on |
| 3. TypeScript | The second adapter, measured on structural hand-overs, callbacks, accessors and half-written files | Whether hand-overs need a table of their own |
| 4. Dependencies and fixes | The package scan, traces as a source of facts, the persistent store, the linter's fixes, in the order that the measured misses give | |
| 5. Rust, then Kotlin | Native tools behind an adapter | |

calu switches a mode of enforcement to codalu for a scope only after the cases and the
trace comparison show no unexplained miss in that scope.

## 13. For the owner to confirm

1. **Selectors (5.4).** R38 as agreed does not find `report` in the example. This design
   adds the verdict `open` and the review of the places that chose the implementation.
2. **The order of work (section 12).** The linter's fixes, the package scan, the traces and
   the store are requirements (R21, R39, R40, R43). They are staged after the Python path
   and are not dropped.
3. **The type tool (section 9).** It stays optional and comes after a measurement. One
   review wanted it as a fixed second layer in place of the linter.
4. **`callees` (section 8).** Both reviews ask for the definitions that a unit uses, with
   their contracts, because the honesty check of an edited unit needs them and the index
   has them. R1 names only the search for users. This widens the scope.
5. **Constructors (5.3).** A subclass's constructor is not bound to the constructor of its
   base.
6. **Views (section 4).** calu has to supply the contents that the affected code was last
   judged against, and it has to pass the scope and the search roots.

## 14. What this design leaves out

| Left out | From | Why |
|---|---|---|
| A language server as a fixed second layer, with a threshold of sites that triggers it | Neon | Start time, memory and a second view of the contents. The stated share of sites that the first layer settles is not measured |
| Building the linter, the scan and the traces only if later evidence asks for them | Neon | They are the owner's requirements. This design gives each a stage |
| A table from protocols to hand-overs, a cap on fan-out, a fingerprint of a unit's assumptions, a request for unchecked claims | Neon | No measurement asks for them yet. Claims are part of `lint` |
| Two axes of evidence and four kinds of action for each site | Codex | One answer with four values and a list of obligations say the same |
| A manifest of contents that calu validates against | Codex | The hash that identifies a view serves the same check |
| Ruling out a receiver by a dependency type that was not read; `ruled_out` for a call through a base class; short names in any string as `unknown` sites; the facts of the last content that parsed; a name scan that includes the packages a package depends on; bindings that pass to subclasses through the base method | The first design | The reviews showed each to be wrong |

## 15. Review verdict

*Written by Codex (OpenAI), 2026-12-15*

**I recommend approving V3 and starting Stage 0.** The four site answers simplify
the design while preserving the distinction between impossible dispatch and a call
covered by an obligation. I agree with all six proposals in §13.

I recommend three corrections before finalizing the specification.

- **§4.** Search both views and combine their candidates. Searching only the new
  text for both names can miss a relationship that disappeared.
- **§3.2.** An `open` verdict still requires conformance. Check the promises the
  declaration makes, then review selectors for behaviour it leaves open.
- **§11.** Report applicable limits in each query reply so Calu can assess the
  coverage of that result without consulting `stats` separately.

No further architectural redesign is needed. Let the Stage 0 measurements guide
the next refinements.
