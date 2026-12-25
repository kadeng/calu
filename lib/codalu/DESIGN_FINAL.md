# codalu — Final Design Spec

> Requirement numbers (`R*`) match [REQUIREMENTS.md](REQUIREMENTS.md).
> See [README.md](README.md) for what's built and runnable today, and
> [NOTES.md](NOTES.md) for the historical design discussions behind these choices.
> Codalu is designed independently of Calu's existing reference search (`R24`).

---

## 1. What we're building and why

In `calu`'s code honesty model, once a commit is trusted we only want to re-review code
whose honesty might have broken. When an edit changes a function's contract (its name,
signature, docstring, decorators, or base classes), unchanged callers elsewhere in the repo
can silently become dishonest.

`codalu` answers one concrete question for `calu`:

> **Between the last state we judged and the current checkout, which unchanged pieces of
> code might no longer be honest — and why?**

The division of labor is strict:

- **`codalu`** handles syntax, names, imports, types, inheritance, and candidate sites. It
  never judges prose or semantics (`R7`).
- **`calu`** decides whether a contract changed in meaning (`R41`), judges whether an
  implementation conforms to a contract, stores verdicts, and decides whether the checkout
  is clean.

### Priorities (in order)

1. **Accountability over silence.** A missed caller can stay falsely "verified" forever; an
   extra candidate just costs one LLM check. `codalu` never drops a candidate without a
   checkable reason, and never returns a clean-looking empty result when something failed.
2. **Speed and memory.** Hit the `R42` budgets (sub-second cold index and <100 MB on a
   250k-LOC repo like `calu`; <10 ms incremental updates).
3. **Keep it simple until data says otherwise.** Don't build a second full type checker or
   extra indexes on speculation. If resolving a weird case requires heavy inference, keep
   the candidate as `unknown`, count how often that cause actually happens, and optimize
   only what hurts.

---

## 2. The mental model (with a concrete example)

Suppose we have:

```python
class Shape:
    def draw(self) -> None: ...      # "Draw the shape on the canvas."

class Drawable(Protocol):
    def draw(self) -> None: ...

class Circle(Shape):
    def draw(self) -> None: ...      # <-- contract changes here

class Square(Shape):
    def draw(self) -> None: ...
```

When `Circle.draw` changes, four very different kinds of call sites can exist in the repo:

```
  site in project                     what can happen at runtime        answer
  ──────────────────────────────────  ────────────────────────────────  ─────────────────────
  c: Circle;       c.draw()           calls Circle.draw directly   ──►  reaches   (review caller)
  s: Shape;        s.draw()           can call Circle.draw via     ──►  covered   (check obligation:
                                      Shape.draw                                   Circle.draw <= Shape.draw)
  sq: Square|None; sq.draw()          cannot call Circle.draw      ──►  ruled_out (skip, with proof)
  x: Any;          x.draw()           might call anything          ──►  unknown   (send to LLM)
```

Why keep **`covered`** separate from **`ruled_out`**? Because `s.draw()` really
*can* call `Circle.draw` at runtime — marking it `ruled_out` would break our
runtime trace checks and hide the fact that skipping those callers is only valid
while `calu` holds a passing conformance verdict for `Circle.draw <= Shape.draw`
(`R38`). Whether one caller or a hundred callers rely on `Shape.draw`, checking
the override once settles all of them.

```
                      ┌─────────────────────────────────────────┐
                      │         Obligation: C.m <= D.m          │
                      │   (judged once by calu per version pair)│
                      └────────────────────┬────────────────────┘
                                           │
              ┌────────────────────────────┼────────────────────────────┐
              ▼                            ▼                            ▼
         [ conforms ]                 [ violates ]                   [ open ]
              │                            │                            │
   covered sites need no        one finding on the edit       D.m leaves this behavior open
   review                       that broke the agreement      (e.g. Callable, Task.run).
                                (see R35 and R36)             Check what D.m promises
                                                              and review selectors
                                                              (places that chose/passed C).
```

### Site fields, owners, and coverage

Every site in a reply includes:

- **Answer:** `reaches`, `covered`, `unknown`, or `ruled_out` (exact definitions below).
- **Kind:** e.g. `call`, `construct`, `reference`, `decorate`, `select`, `import`, `name_in_text`,
  `hand_over`.
- **Review:** `review` tells Calu whether to inspect the owner for this target. Separate
  checks on obligations and coverage gaps still apply. `review_owners` counts distinct
  owners with at least one such site across the batch.
- **Location:** checkout-relative path, file content hash, and byte range.
- **Owner:** the unit that actually executes the site.
  - Normal statements inside a function/method belong to that function/method.
  - Default argument expressions (`def f(x=make_default()):`), decorator expressions
    (`@retry(get_policy())`), and class body statements run at module import time, so they
    are owned by the **module top-level unit** (and the reply also names the definition
    they sit on).
  - Config file entries (like Hydra YAML) have no code unit; their owner is `(file, key_path)`.
- **Reason:** which rule produced the answer (so a human or test can audit every exclusion).

| Answer | Meaning | What `calu` does |
|---|---|---|
| `reaches` | Site uses the target, and the target is the declaration the author saw. | Re-judge the owning unit. |
| `covered` | Site can dispatch to the target, but sees another declaration `D.m` (e.g. `Shape.draw`). | Skip the site **only if** the obligation `C.m <= D.m` (or its pending structural match) is resolved. |
| `unknown` | `codalu` can't prove either way. | Send to an LLM — either directly, or via a bulk prefilter that hands a small model many `unknown` sites with a few lines of context each to keep only plausible matches. |
| `ruled_out` | Proven impossible to run the target (or explicitly excluded by a cached `unrelated` protocol verdict). | Do nothing; keep the recorded reason. |

**Obligations & protocol matches:** Each unique `(impl_unit, decl_unit)` pair is emitted
once with how it arose (§4.3), its witness locations, and whether `decl_unit` has any
documentation. Many sites can reference the same obligation ID. A missing verdict never
discharges an obligation — it stays pending until `calu` judges it. The `check` field
distinguishes an explicit contract (`conformance`), a direct typed use (`compatibility`),
and an unjudged structural match (`potential`, surfaced in `protocol_matches` for a
single LLM oracle check).

`calu` marks an obligation `violates` when the implementation breaks a promise
(for a third-party or language contract, the implementation must change to
restore honesty). Otherwise it marks the obligation `conforms` when the
declaration's promise covers the change, or `open` when the implementation keeps
the promise but the change affects behavior the declaration leaves open — in
which case `calu` reviews the selectors (§4.4).

For example, if the project passes a `Shape` to `render(d: Drawable)` and
`Circle.draw` breaks a promise of `Drawable.draw`, the project has an honesty
problem even if both methods describe themselves accurately. Report the conflict
once on the edit that broke the agreement, citing a witness use, and resolve it
either by fixing the affected shapes or by stopping the project from using
incompatible shapes in that role (any independent promise still has to hold).

**Coverage gaps & limits:** Every query reply names the view(s) it ran on, the **active
limits** (§10) that apply to the result, and a **`coverage_gaps`** list for anything
`codalu` normally inspects but couldn't (parse errors, unreadable encodings, missing
dependency declarations, budget caps hit). An empty `sites` list alongside a gap is an
incomplete answer, not a clean bill of health. If the `codalu` process crashes or times out,
the client synthesizes a process-level gap so `calu` never treats a crash as "no callers".

**Every gap names its file, or says that it names none.** Each entry of `coverage_gaps`
has a `path` field, so a caller can run its own search on exactly the files `codalu` has
incomplete facts for, and fall back completely when a gap is about no file:

| `path` | The gap is about | Examples |
|---|---|---|
| A checkout-relative path with `/` separators | That one file or directory entry of the checkout | A parse error, invalid UTF-8, an unresolved re-export, a skipped symlink, a read error |
| A path that starts with `@deps/` | A dependency declaration outside the checkout, under the name `codalu` indexes it by | A dependency source that couldn't be read or parsed, the dependency budget |
| `null` | No single file | An ambiguous name in `declared_bindings` or `excluded_bindings`; the client's gap for a lost worker |

The reason is in `cause`, or in `io` for a read error. A file whose name isn't valid UTF-8
is named with the invalid bytes replaced, so that path can't be opened as written. A gap
without a `path` field is a defect.

---

## 3. Two-view batches (why a current-only index isn't enough)

A checkout isn't static while an agent is working. Two things go wrong if you only ever
query the current files on disk:

1. **Edits stack up (`A -> B -> C`).** If an agent edits a file from `A` to `B`, then to
   `C` before `B`'s review finishes, diffing `B` against `C` misses changes from `A` that
   are still sitting in `C`.
2. **Relationships can flip without touching either endpoint.**
   - `facade.py` changes `from .local import save` to `from .remote import save`. Neither
     `local.save` nor `remote.save` changed, yet `backup()` (importing `facade.save`) now
     runs completely different code.
   - `class Report(LocalWriter)` becomes `class Report(RemoteWriter)`. `Report` doesn't
     even define `write`, yet `r.write()` changed meaning.
   - `def finish(x: Any)` becomes `def finish(x: Closeable)`. Unchanged `finish(pool)`
     calls elsewhere now bind `Pool.close` to `Closeable.close`.

So `codalu` works on **immutable views**, and every batch compares two of them:

```
  old view (A: last state calu judged)          new view (C: current disk or overlay)
                 │                                               │
                 └──────────────────┬────────────────────────────┘
                                    ▼
  1. calu ──► changes(old, new) ──► codalu
              ◄── changed/added/removed units (old & new contracts)
                  + changed bindings (old & new declarations)
                  + appeared / disappeared obligations
                  + protocol_matches (new unjudged structural matches)
                  + protocol_unmatches (types that stopped matching a protocol)
                                    │
  2. calu judges which contracts and changed bindings changed in meaning (R41),
     asks its LLM oracle once for any new protocol_matches (caching bound vs. unrelated),
     and triggers a consistency review for any protocol_unmatch
                                    │
  3. calu ──► impact(old, new, targets) ──► codalu
              ◄── sites (searched across BOTH views for old & new spellings)
                  + obligations to re-judge + pending protocol_matches
                  + coverage_gaps + active limits
                                    │
  4. calu checks the view, bulk-prefilters or reviews unknown sites,
     and queues reviews / obligations (one hop only)
```

A few important mechanics here:

- A **view** is an immutable snapshot of `(paths, content hashes, scope/resolution settings)`.
  Refreshing the checkout mints a view; layering unsaved buffers (replaced/added/removed
  files) on top of an existing view mints another view without touching disk (for pre-edit
  gate checks). Views share per-file syntax facts for unchanged files.
- `calu` owns which state was last judged and supplies the old file contents (if `codalu`
  no longer holds that view in memory). If no old view is available, `calu` falls back to a
  wider review.
- `impact(old, new, targets)` searches **both** views and combines candidates, using both
  old and new spellings. Searching only the new text can miss relationships that vanished
  or renamed bindings.
- **Check obligations in both directions.** When an implementation changes, recheck it
  against every declaration it must satisfy. When a declaration changes, recheck its
  overrides and the implementations bound to it by hand-over, even in unchanged files.
  `changes` also reports new and removed obligations when a parameter, field or return
  type changes. A new obligation needs a verdict even if neither endpoint changed.
- `calu` tracks edit order so a conflict finding lands on the last edit that
  introduced it (the new use, the declaration, or the implementation) and isn't
  shifted by later unrelated edits. When two snapshots can't order multiple
  changes in one batch, keep the finding on the `(implementation, declaration)`
  pair until `calu` locates the edit — the Python client provides
  `conflict_unit(changes, obligation)` to pinpoint the single changed unit when
  unambiguous — and recheck after either side is repaired or the last witness is
  removed.
- One batch covers **one hop** (`R41`). If a caller's own contract later changes when the
  agent fixes it, the next batch picks up the next hop.
- Before accepting a result, `calu` checks again that the view is current. An edit can
  arrive while a review is running.

---

## 4. Resolution rules

### 4.1 Direct names (functions, classes, decorators, aliases)

Name resolution decides direct calls to free functions, class constructions, decorator
applications, and bare references when the name identifies a concrete definition.

| Resolved target of the name at the site | Answer |
|---|---|
| Resolves to target via scopes, imports, renames, re-exports, or a single top-level/class-level alias (`publish = save`) | `reaches` |
| Resolves unambiguously to a different concrete definition (e.g. another function) | `ruled_out` |
| Resolves to a parameter or local variable whose value could be the target | `unknown` unless we can resolve the value |
| Ambiguous (two possible bindings, unresolvable wildcard import, rebound at runtime) | `unknown` |

The base search looks up every spelling under which a file can see the target across both
views (original name, aliased imports, re-exports, module-qualified `mod.fn`, value aliases).

For example, in `def apply(f, x): return f(x)`, the parameter `f` shadows any
same-named function in outer scope, yet tells us nothing about which callable
the caller actually passes — so we can't mark `f(x)` as `ruled_out` on the
strength of that parameter binding alone; it stays `unknown`. (For callable
objects implementing `__call__`, see the Operation rules in §4.4 and §4.5.)

| Site kind | Included? |
|---|---|
| `call`, `construct`, `reference`, `decorate` | Always. For `reference` (`cb = save`, `key=by_length`), we review the unit that picks the function; we don't chase the callback value further. |
| `import` (plain) | Only when the target is the imported module's top-level unit (import-time code changed). |
| `import` (aliased, `from m import f as benign`) | Also included when `f`'s contract changes, since a newly misleading alias name violates `calu`'s honesty rules even before it's called. |
| Type annotation (`def f(c: Circle)`) | Not a site. |

### 4.2 Receiver-typed member access (`e.m`)

Applies to calls (`e.m()`), attribute reads (`e.m`), writes (`e.m = v`), and deletes
(`del e.m`) for target `C.m`, where `T` is the declared type of `e` (§4.7).

Each language adapter provides three primitives:

- **`runs(K, m)`** — the member definition selected when accessing `m` on class `K` using
  the language's lookup order (MRO in Python, prototype chain in TS). Catch-all hooks like
  `__getattr__` or TS index signatures (`[k: string]: any`) do **not** count as defining
  `m`; a class with one is marked **dynamic**.
- **`holds(T)`** — the set of project classes a value of type `T` can actually be at
  runtime: `T` plus its subclasses. For a named protocol/interface `P`, this includes
  classes inheriting from `P`, classes bound via `declared_bindings` or an inline binding
  comment, classes handed over directly as `P`, and classes that structurally match `P`
  and haven't been marked `unrelated` in `excluded_bindings` (plus their subclasses).
- **`lacks(K, m)`** — true iff no value declared as `K` can possibly run *any* `m`: `K` is
  null/primitive, `K` is final without `m`, or all members of `K` are known, no class in
  `holds(K)` defines `m`, and none of them is dynamic. A field called `m` could hold the
  target function, so it only counts as "no `m`" if every type recorded for it is a plain
  value: a built-in value or container, or an instance of a project class whose bases are
  all known. `place.line` with `line: int` is then `ruled_out` for `Row.line`. A field of
  type `Callable`, `Any`, a protocol, a type variable or a type we haven't read stays
  `unknown`, and so does one that is only ever set to `None`.

Decision table for each member `K` of a receiver's declared type:

```
  Is K Any, missing, unresolved, or an unread dependency type?
    ├── yes ──► unknown (+ gap if dependency couldn't be read)
    └── no
         │
         ├── runs(K, m) == C.m ─────────────────────────────► reaches
         │
         ├── runs(K, m) == D.m (another definition)
         │     ├── C is bound to K (or subclass of K) ──────► covered (obligation: C.m <= D.m)
         │     ├── K is a named protocol, (C, K) is an
         │     │   unjudged structural match ───────────────► covered (pending protocol_match (C, K))
         │     └── no class in holds(K) runs C.m   ─────────► ruled_out
         │
         └── K has no m
               ├── some class in holds(K) runs C.m ─────────► reaches (no contract in between)
               ├── lacks(K, m)                     ─────────► ruled_out
               └── otherwise (dynamic / incomplete) ────────► unknown
```

Exact rules for combining and refining this table:

- **Unions:** take the strongest answer across members in the order
  `reaches > unknown > covered > ruled_out`, and keep the obligations / pending
  `protocol_matches` from all `covered` members.
- **Type variables:** evaluate using the upper bound; no bound gives `unknown`.
- **Concrete-class narrowing (fixes a subtle `R38` trap):** Suppose `preview(x: Shape)`
  checks `if isinstance(x, Circle): x.draw()` and promises *"local preview only"*. Even if
  `Circle.draw` still conforms to `Shape.draw`, `preview` specifically relied on `Circle`!
  So if the table yields `covered`, but the owning unit narrows `e` to `C` (via
  `x: Shape = Circle()`, `isinstance(x, Circle)`, `instanceof`, a class pattern, or a cast),
  upgrade the answer to **`reaches`**. If there's a narrowing check `codalu` can't parse,
  return **`unknown`**.
- **Named protocols & oracle verdicts (`R36`):** Every `unknown` site goes to an LLM —
  there is no `unknown` with `review: false`. For a receiver typed as a named protocol `P`:
  - If `(C, P)` is **bound** (inheritance, inline comment, `declared_bindings`, or a direct
    typed hand-over), `d.m()` is `covered` by the obligation `C.m <= P.m`.
  - If `(C, P)` is an **unjudged structural match**, `d.m()` is `covered` and the reply
    includes `(C, P)` in `protocol_matches` so `calu` asks its LLM oracle once (*"Is `C` a
    `P`?"*) instead of reviewing every `d.m()` call site.
  - If `calu` already cached `(C, P)` as `unrelated` in `excluded_bindings` (and there is no
    explicit witness), or if `C` doesn't structurally match `P` (and isn't dynamic or
    explicitly bound), `d.m()` is `ruled_out` with that reason.
  - Direct calls on `Any` or untyped receivers still return `unknown` (`R25`).
- **`super().m()`:** Inside a method of `A`, `super().m()` reaches the next definition in
  `A`'s lookup order. If some multiple-inheritance subclass in the project puts another
  class defining `m` after `A` in its MRO, return **`unknown`** for that other definition.

Sanity-check table for target `Circle.draw`:

| Declared receiver type | Result |
|---|---|
| `Circle`, or a subclass inheriting `draw` | `reaches` |
| `Shape` | `covered` (`Circle.draw <= Shape.draw`) |
| `Shape` inside `if isinstance(x, Circle):` | `reaches` |
| `Drawable` (`Circle` bound by inheritance, comment, `declared_bindings`, or direct hand-over) | `covered` (`Circle.draw <= Drawable.draw`) |
| `Drawable` (`Circle` structurally matches `Drawable`, not yet judged by oracle) | `covered` + pending `protocol_match(Circle, Drawable)` |
| `Drawable` (`Deck` marked `unrelated` in `excluded_bindings`, no explicit witness) | `ruled_out` (`excluded protocol <P>`) |
| `Square \| None` (no class inherits both `Square` & `Circle`) | `ruled_out` |
| Dependency `Base` (read, has no `export`) for `MyModel(Base).export` | `reaches` |
| Dependency type whose declaration couldn't be read | `unknown` (+ gap) |
| `Any` | `unknown` |

### 4.3 How obligations arise & structural protocol matching

Rather than chasing every indirect dataflow path in a dynamic language (local aliases,
untyped wrappers, `yield`, container mutations, nested configs), `codalu` combines four
simple syntactic sources with `calu`'s LLM oracle:

| Source | Rule | Witness |
|---|---|---|
| **Inheritance** | Class `X` runs `I.m` and a class later in `X`'s MRO declares `D.m` (project class, dependency class per `R35`, or protocol listed as a base). Includes mixins: `X(Circle, Other)` binds `Circle.draw` to `Other.draw`. | The class definition |
| **Declared binding (`R36`)** | Caller passes `(T, P)` in `declared_bindings` (from `calu`'s cached LLM oracle verdicts), or code carries an inline binding comment (e.g. `# codalu: implements Drawable`). Binds `T` and all subclasses of `T` to every member of `P`. | `"declared"` or comment location |
| **Direct hand-over (`R36`)** | High-confidence direct typed use: a value of declared type `T` passed directly into a `P`-typed parameter, annotated assignment, field, return, or dataclass constructor. Binds `T` and its subclasses to `P` (acting as a direct backstop even if `(T, P)` was previously marked `unrelated`). | The hand-over site |
| **Structural match (`R36`)** | For any named protocol `P` with at least one method, class `C` is a `potential_match` if `C` (via its MRO) defines every required method of `P` with a relaxed-compatible call signature and `(C, P)` is neither already bound nor in `excluded_bindings`. | `"structural"` (pending oracle verdict) |
| **Convention (`R31`, `R44`)** | `m` is a language-convention special method (`__hash__`, `__eq__`, etc.). | Adapter's convention table |

**Relaxed structural signature matching:** `codalu` intentionally avoids full subtyping
(return-type covariance/narrowing, generic variance) to stay simple:

- Every required method name of `P` must exist on `C` (or its MRO).
- Return annotations are ignored (narrowing `list | tuple` to `list` is valid and shouldn't
  require a type checker).
- If either `P.m` or `C.m` has `*args` or `**kwargs`, treat the parameters as compatible.
- Otherwise, `C.m` matches if it can accept `P.m`'s positional argument count and required
  keyword parameter names (extra optional parameters with defaults on `C.m` are fine).
- **Exclusions from structural matching:**
  - **Anonymous `Callable[[...], ...]`:** Has no domain contract and matches hundreds of
    unrelated functions. Keep `Callable` handled by direct references (§4.1) and selectors
    (§4.4), not structural matching. (A *named* `Protocol` with `__call__`, like
    `class Formatter(Protocol): def __call__(...)`, *does* participate in structural matching.)
  - **Empty / marker protocols** (0 required methods) and **`__getattr__`-only dynamic
    classes** don't auto-match every class/protocol; they bind only via explicit
    inheritance, comments, `declared_bindings`, or direct hand-overs.

**Protocol unmatch (`R36`):** When `C` structurally matched `P` in `old` and stops
matching `P` in `new` (a required method was removed/renamed or its signature changed
incompatibly), `changes(old, new)` emits a `protocol_unmatch(C, P)` event. If `(C, P)` was
`bound` (or unjudged), `calu` triggers a focused consistency review (e.g., an agentic
search checking whether anything still relies on `C` as `P`). If `(C, P)` was already
cached as `unrelated` and had no explicit witness, `calu` can ignore the unmatch.

Key edge cases:

- **Why subclasses get bound directly to `P`, not just to `T`:** `BasePool.close` might
  happen to satisfy `Closeable.close` without restating every requirement in its own
  docstring. A subclass `SubPool.close` checked only against `BasePool.close` could then
  silently violate `Closeable.close`. Binding subclasses directly to `P` closes that gap.
- **Witness lifetime:** A bound obligation lasts as long as at least one explicit witness
  (inheritance, `declared_bindings`, inline comment, or direct hand-over) exists.
  `changes(old, new)` reports appeared/disappeared obligations alongside
  `protocol_matches` and `protocol_unmatches`. If a required method disappears on a bound
  class, emit both the `protocol_unmatch` and an obligation entry naming `unresolved_member`.
- **Constructors (`__init__`, `constructor`):** *Not* bound by inheritance — subclasses
  legitimately change constructor signatures. A polymorphic class-value call (`cls(...)` or
  `factory()` with `factory: type[Shape]`) yields `reaches` for `Shape`'s constructor and
  `unknown` for its subclasses' constructors.

### 4.4 Selectors (handling open/weak interfaces & functors)

Consider a comparator functor passed to a generic sort: it compares strings by
length, used to log only the lengths remotely, and now uploads the full strings
(with an updated docstring).

```python
def report(rows: list[str]) -> list[str]:
    """Sort rows by length. Send only their lengths to the remote log."""
    return my_sort(rows, RemoteLoggingComparator())  # takes Callable[[str, str], int]
```

`my_sort` is still honest because it only promises to call whatever comparator
it's given; the call is `covered` by `Callable`, which leaves logging `open`.
It's **`report`** that chose `RemoteLoggingComparator` and now breaks its own
promise about what gets logged.

The class name itself is part of the operation's contract: if the comparator
were named `ByLength`, uploading strings would surprise readers even with an
accurate docstring. `calu`'s honesty rules treat an operation's class name as
part of its name:

> When an object represents an operation, consider the object's class name part of the name
> of that operation. Judge whether its behaviour would surprise a reader who sees how the
> object is used.

So whenever `__call__` (or a task/thread's `run()`, or a context manager's
`__enter__`/`__exit__`) changes, `codalu` supplies the enclosing class
declaration alongside the selectors so `calu` can judge the class name even
when the class header itself wasn't edited. The same pattern applies to generic
command/strategy bases (`Task.run` documented as *"run this task"*) and
undocumented TypeScript interfaces (`{ draw(): void }`).

For any obligation on `C.m`, `codalu` can return **selectors** — sites with answer
`reaches` and kind `select`:

- the hand-over sites that witness the obligation,
- units that construct `C` (or a subclass inheriting `m`),
- units that pass, return, or store a value declared as `C`,
- units that reference the class object `C` itself (e.g. `register(NightlyTask)`,
  `HANDLERS = [RemoteLoggingComparator]`).

`codalu` returns selectors in three cases:
1. **Always for `__call__` (Operations):** A callable class represents an operation (just
   like a `Runnable`, `Thread`, or PyTorch `Module`). A function taking an anonymous
   callable already documents that it invokes whatever callable it was given; the unit
   that instantiates, passes, returns, or references `C` is responsible for honesty. So
   for `C.__call__`, `codalu` reports selectors (construction, typed passes/returns/stores,
   class references, callable decorators `@C`, metaclasses) plus calls on receivers typed
   as `C`, a subclass, or a bound named `Protocol` (including typed imported globals like
   `from app.ui import console; console("hi")`). It does **not** scan every anonymous
   untyped `f(...)` call across the repo.
2. **Automatically** when the declaration `D.m` has **no documentation at all** (a bare
   signature promises nothing about side effects).
3. **On request**, after `calu` judges a documented obligation as `open` (remembering that
   `open` still requires `C.m` to conform to whatever `D.m` *does* promise).

### 4.5 Implicit syntax, accessors, and overloads

- **Syntactic-form special methods (`R44`):** `__enter__`/`__exit__` (and async variants),
  attribute hooks (`__getattr__`, etc.), `__await__`, and constructors have no universal
  behavior contract; each adapter maps them to the syntax forms that trigger them, and
  §4.2 decides by the operand's type. `__call__` follows the Operation rule in §4.4
  (selectors + typed receivers, no repo-wide scan of untyped calls).
- **Convention special methods (`R44`):** equality, hashing, ordering, string conversion,
  truthiness, `len`, copying, destructors, indexing, iteration, `in`, arithmetic. `codalu`
  emits a convention obligation and no sites; `calu`'s honesty checkers catch weird behavior
  directly.
- **Accessors:** Getter, setter, and deleter (`@property`, `@x.setter`, TS `get`/`set`) are
  three distinct unit identities matched by read, write, and delete syntax.
- **Overloads:** All overload signatures plus the implementation body form one group. Only
  exclude a call by argument count if its possible arity range is strictly disjoint from
  every signature in the group. Calls with `*args`, `**kwargs`, or `...spread` are never
  excluded by arity.

### 4.6 Strings and config files (`R16`, `R32`)

| Text pattern | Answer |
|---|---|
| Full qualified name of a project unit in a string or config file (`shapes.Circle.draw`, `shapes.cli:main`, `mock.patch("...")`) | `reaches` (`name_in_text`) |
| Short name in a known dynamic-lookup slot (`getattr(x, "draw")`, registry keys in a supported config format) | `unknown` |
| Bare words in ordinary strings, prose, comments, or docstrings | Ignored (not a site) |

For Hydra/OmegaConf YAML, `_target_` returns the file, key path, target unit, sibling keys
as argument names, and any unresolved `${...}` interpolations.

### 4.7 Declared types (Python Stage 1)

`codalu` computes a control-flow-insensitive upper bound (`R10`): a local name's type is the
union of all assignments to it in its scope (any unknown assignment adds `unknown`).

Stage 1 Python reads these six sources:
1. Annotations on parameters, returns, variables, and class fields.
2. `self` and `cls`.
3. `self.attr = value` assignments across the methods of a class (unioned).
4. Constructor calls (`x = Circle()`) and local copies (`y = x`).
5. Declared return types of project functions/methods — including chains
   (`self.scene.active().draw()`), `@property` types, and `await` results.
6. `with f() as x`, `except E as e`, iteration/subscripting over standard containers
   (`list`, `dict`, `set`, `tuple`), and unpacking a declared tuple.

Additional rules:
- **Decorators:** Calling a decorated function keeps its declared return type only if the
  decorator is in the adapter's known-preserving table (e.g. `@staticmethod`, `@lru_cache`),
  its own signature shows it preserves the callable's type, or project config whitelists it.
  Otherwise the return type is `unknown`.
- **Unchecked claims (`R33`):** An annotation or cast on an `unknown` expression (like
  `resp: Response = requests.get(url)` or `s: Square = load_any()`) is trusted for fast
  resolution, **and** every answer relying on it carries the claim's location. `calu`
  reviews claims when written and decides how much to trust unjudged ones.
- **Not in Stage 1:** substituting type arguments on project-defined generic classes,
  contextual callback parameter types (`items.map(x => ...)`), and TypeScript mapped /
  conditional types. These stay `unknown` until measured (§8).

---

## 5. Dependencies

### Stage 1 (on-demand declarations + idiom table)

- **No opaque exclusions.** A dependency type alone never rules anything out. Whenever
  project code inherits from a dependency type, annotates a receiver with it, or passes a
  project value to a dependency function, `codalu` reads that specific declaration on demand
  (member names, bases, signatures, docs, parameter types) from source/stub files under the
  search roots `calu` passes — including Python stdlib/typeshed stubs when supplied (absent
  stdlib modules don't flood missing-dependency gaps). No interpreter or build tool is ever
  executed. If a third-party declaration can't be found, return `unknown` + a gap.
- **Idiom table (`R39`):** A small shipped (and project-extensible) table mapping well-known
  framework inversions to the members they call: e.g. `torch.nn.Module.__call__ -> forward`,
  `threading.Thread.start -> run`, `contextlib.closing -> close`, scoped by version and
  argument/receiver position. Calls matching an entry are evaluated via §4.2 (so `model(x)`
  on `model: Model` returns `reaches` for `Model.forward`).
- **Missing idioms** don't rule anything out; they're a documented limit (§10).

### Stage 4 (package scan, tracing, persistent store — `R39`, `R40`, `R43`)

Deferred until Python tracking is proven, with three design constraints:

1. **Global negative filter only:** Transitive attribute sets across installed packages
   contain every common verb (`close`, `get`, `run`, `load`) and can't narrow anything. The
   scan stores only each package's *own* attribute names, and only supports one exclusion:
   *no installed package in the active environment uses this name at all*.
2. **Positives always win:** An idiom entry or traced call overrides a negative scan.
3. **Strict cache keys & provenance:** Key persisted scan data by `(package file content
   hashes, scanner version)`, not just `(name, version)`. Keep trace observations scoped to
   the project that produced them, and never generalize a single-site LLM "does not call"
   judgement across arguments, versions, or projects. Note also that runtime tracing misses
   callbacks invoked from an event loop (no project frame on the stack) and cross-process
   RPC.

---

## 6. Index design & freshness

```
  [ Content-hashed per-file syntax facts ]   ◄── immutable; shared across views & worktrees
    key: (dialect, content_hash) in RAM  (+ extractor_ver once persisted)
    holds: defs/contracts, scopes, imports/aliases, assigns, type exprs, sites, tokens
    (no ASTs or source text kept in RAM)
                      │
                      ▼
  [ Per-view lightweight tables ]            ◄── structural sharing across views
    • word -> files          • type -> direct subtypes
    • qualname -> def        • module -> importers
    • member -> declaring types
                      │
                      ▼
  [ Per-batch memoized resolution ]          ◄── computed on demand, discarded after batch
    • import chains, runs(), holds(), receiver types, hand-over witnesses
```

- **Protocol & hand-over lookup:** Keep a lightweight per-view table of named protocols
  and their required method signatures, matched structurally against project classes on
  view build (fast: `O(classes × protocols)`). Direct hand-overs check only explicit typed
  call/assignment/return/dataclass sites — no sprawling indirect dataflow engine. If a
  search hits its budget cap, return partial results + a `coverage_gap`.
- **Scope:** `calu` explicitly passes both **analysis scope** (files readable to resolve
  imports/types) and **judgement scope** (files subject to honesty review). A file excluded
  from review can still resolve imports. `codalu` does not infer scope from `.gitignore`,
  and searches for project uses stay inside the checkout. Dependency declarations
  come from the separate search roots in §5.
- **Freshness.** Once per batch, stat files in scope and compare
  `(size, mtime, ctime, inode)` against the previous view. Re-hash any file that changed
  **plus** any file modified within two seconds of the **previous scan**, because an
  equal-size rewrite inside the filesystem's timestamp granularity can share that scan's
  mtime even if the next scan runs minutes later. `calu` can also request `full_hash: true`
  to re-hash every file's bytes (e.g. before accepting a commit in `enforce` mode). View ID
  is the hash of `(paths, content hashes, settings, gaps)`.
- **Broken / unparseable files:** Never use stale facts from an earlier parse to exclude
  sites (in TypeScript, `oxc` often returns no AST on a half-written edit, so stale facts
  would hide a newly added call). Instead, run a raw token search over the current text,
  emit hits as `unknown` owned by the file, mark names resolved *through* that file as
  `unknown`, and attach a `coverage_gap`. (If an editor wants a fallback outline while the
  user is typing, keep stale facts strictly as UI outline hints, never as exclusion input.)

---

## 7. Process & JSON-RPC protocol

Architecture choices (`R45`): **Rust**, **MIT license**, **separate worker
process** (`codalu serve`), and **native Rust parsers** per language (`ruff_python_parser`,
`oxc_parser`/`oxc_semantic`/`oxc_resolver`, `syn` for Rust, `saphyr-parser` for YAML/JSON,
and `roxmltree` for XML).

- One `codalu serve` process per session OS user (never running as root on agent-written
  code), serving that user's checkouts/worktrees.
- **Read-only:** `codalu` writes no files; anything that needs persistence is returned to
  `calu` to write atomically outside agent-writable directories.
- **Wire format:** JSON-RPC 2.0 over newline-delimited stdio; Rust message types generate
  the JSON Schema used to check the Python client.
- **Protocol version:** `codalu protocol-version` prints one integer and a newline (now
  `1`). It is raised with every change to the requests, the replies or their meaning. A
  caller compares it before the first request, because `codalu schema` describes requests
  only and stays the same when a reply changes shape.

| Method | Purpose |
|---|---|
| `open`, `view`, `release` | Register checkout (scope, search roots, optional `declared_bindings` and `excluded_bindings`); mint disk or overlay views; free old views. |
| `changes(old, new)` | Changed/added/removed units (old & new contract parts), changed bindings, obligation diffs, new `protocol_matches`, and `protocol_unmatches`. |
| `impact(old, new, targets)` | Batched sites (4-way answers), obligations, pending `protocol_matches`, gaps, active limits; selectors on request. |
| `unit`, `outline`, `types` | Single unit contract/span; file outline; project type list & hierarchy. |
| `parse` | Units of a given text, without a view. For a file as an edit will leave it, where linking the whole project would only cost time. Like `outline`, it says which names each unit's own code binds (`binds`), so a client can find the inner units that rely on a changed import or constant. |
| `bindings` | Obligations and structural protocol matches of a unit, or bindings established by a file. |
| `callees` | Definitions called inside a unit, with their contract parts (§12, item 4). |
| `lint`, `duck_types`, `stats` | Missing-annotation/claim diagnostics; grouped implicit duck-typing profiles & protocol suggestions (§8); counts by answer & cause, timings, limits. |

Unit identity in a view is `(path, qualname, kind, overload/accessor discriminator)`. A
rename shows up as one removed unit and one added unit. Lost views, timeouts, and
cancellations return JSON-RPC errors — never an empty success list.

---

## 8. Type tool, linter, and future languages

- **Optional pointwise type tool** (built 2026-12-25 for Python with `ty`; how it works is
  section 7 of `CALU_INTEGRATION_DESIGN.md`): Stage 1 Python runs standalone with no language server.
  After Stage 2 measures what causes the remaining `unknown`s, we can plug in an external
  type checker (`basedpyright`, `pyrefly`, `tsserver`) **only** to ask for the type of
  individual `unknown` expressions on the exact same view contents. Its answer feeds into
  §4's rules like any declared type; timeouts or mismatches fall back to `unknown`. We
  never use an external tool's `references` list.
- **Linter (`R20`, `R21`, `R27`, `R34`):** Surfaces the exact causes behind `unknown`
  answers — missing declarations at their origin where the called member matches a project
  unit — plus unchecked claims (§4.7) and dynamic lookups. Required boundary annotations
  stay compatible with existing checkers. Autofixes come after Stage 2, verified against an
  overlay view with the fix applied, and are never auto-applied.
- **Implicit duck-typing & missing-contract scan (`duck_types`):** Extends the linter's
  `unknown`-receiver analysis into a structured scan an LLM or developer can run to find
  where formalizing a contract (with an existing `Protocol`, a new `Protocol`, or a concrete
  type annotation) would make implicit assumptions explicit and reduce future `unknown`s:
  1. **Scope & detection:** Scan Python (`.py`, `.pyi`) and TypeScript (`.ts`, `.tsx`,
     `.mts`, `.cts`) files in review scope for member calls (`obj.close()`, `obj.flush()`)
     and attribute accesses (`obj.status`) whose receiver has no concrete class or named
     protocol in `bases` (unannotated parameter, `Any`/`any`/`unknown`/`object`, or return
     value of an unannotated factory). Skip plain JavaScript (no type annotation syntax —
     scanning `.js` would just be one huge finding) and statically typed nominal languages
     (Rust, Kotlin, Java). Unlike `lint`'s `receiver` check, include calls to non-project /
     stdlib method names (like `close`, `read`, `write`) by default (`include_external: true`)
     so file-like and context-like duck typing is surfaced too. Optional `path` filter scopes
     the scan to one file or subtree.
  2. **Grouping by `(owner, receiver)` and root `origins`:** Aggregate all members invoked,
     read, or written on the same untyped receiver inside a unit into one profile (`owner`,
     `receiver`, `origins`, `called_methods` with observed arities, `read_attributes`,
     `written_attributes`, and `sites`). Also return a top-level `origins` summary ranked by
     fan-out (how many sites and profiles trace back to one unannotated factory or helper) so
     an LLM can annotate the highest-leverage chokepoints first.
  3. **Candidate matching:** For each profile's observed member set, report:
     - `matching_protocols`: existing named `Protocol`s / TypeScript `interface`s / structural
       `type` aliases that already supply those members (so the LLM can reuse an existing
       contract instead of inventing one).
     - `matching_classes` (capped at 10, with `matching_class_count` for the total): concrete
       project classes that supply all observed members (helping the LLM choose between a
       concrete type, a small union, or a new `Protocol`).
  4. **Read-only core:** `codalu` only emits the compact structured report (in milliseconds
     over the existing view tables); deciding whether and how to annotate stays with the LLM
     or developer.
- **Languages (`R18`, `R30`):** Python, TypeScript/JavaScript (`oxc`), and Rust (`syn`,
  including PyO3 bindings) have native Rust adapters today. For Kotlin and deeper Rust
  inference (Stage 5), evaluate native tools (`rust-analyzer`, JetBrains Kotlin LS) behind
  the adapter interface before writing custom type inference.

---

## 9. Testing & measurements

1. **Two-version (and multi-edit) corpus:** Small projects in `(old, new)` pairs asserting
   exact units to review, obligations, allowed `ruled_out` sites, and gaps. Every case must
   produce identical output across four modes: cold build, incremental update, in-memory
   overlay, and process restart. Every bug fixed later gets a permanent case.

   | Scenario | Must produce |
   |---|---|
   | `upload_key` changes, `sync` untouched | `sync` reviewed — even if `sync` is dead code (`R4`) |
   | Override conforms, then violates base | `covered` with one obligation. Flag the change that broke it, even with hundreds of callers. |
   | `Deck` structurally matches `Drawable`, oracle marks it `unrelated`; `Circle` matches `Drawable`, oracle marks it `bound`, then `Circle` deletes `draw` | `Deck` emits one `protocol_match`, then becomes `ruled_out` once in `excluded_bindings`. `Circle` emits one obligation once in `declared_bindings`, then emits `protocol_unmatch(Circle, Drawable)` when `draw` is deleted. |
   | `RemoteLoggingComparator.__call__` sends whole strings instead of lengths | Find `report` via its selector (`select`). `my_sort` stays honest. |
   | `ByLength.__call__` documents and uploads strings | Calu flags the surprising behavior given the class name, even if the class declaration didn't change. |
   | `apply(f, x)` calls its parameter `f` | The parameter name alone cannot justify `ruled_out`. |
   | A protocol or base declaration changes its promise | Check unchanged implementations, including those bound by hand-over. |
   | A rewrite shares the previous scan's timestamp and file size. The next scan runs minutes later. | Re-hash the file and find the change. |
   | Subclass overrides a protocol-bound method | Subclass bound directly to protocol; removing 1 of 2 witnesses keeps obligation alive |
   | `Any` passed as a protocol | `unknown` work surfaced even though no concrete class is named |
   | `Square \| None`; `if isinstance(x, Circle)`; dep base without member | `None` ruled out; narrowed branch is `reaches`; dep base without member is `reaches` |
   | Re-export swap, base-class swap, param tightened to protocol | Changed binding reported; reaches unchanged callers/implementations |
   | `@property` getter; default arg; Hydra `_target_` constructor | Attribute read; module top-level owner; config `(file, key_path)` |
   | Half-written TS file adds only use; worker process dies | Explicit `coverage_gap` (+ raw text fallback), never silent empty list |
   | `A -> B -> C` while `B`'s review is pending | Diff is `A` vs `C`, not `B` vs `C` |

2. **Runtime trace recall check:** Instrument `calu`'s own test suite to record real
   caller → callee dispatches. Every observed dispatch must map to `reaches`, `covered`
   (with an active obligation), `unknown`, or a `coverage_gap`. Any `ruled_out` or missing
   site is a test failure. Run *before* feeding any traced facts back into `codalu`.
3. **Robustness & performance:** Fuzz adapters (no crashes/hangs; per-file panic marks that
   file unparsed with a gap). Benchmark against `R42` targets, reporting refresh,
   extraction, resolution, and transport times plus peak RAM.
4. **Real cost to `calu`:** Track per changed contract: distinct units to review, unique
   obligations, `unknown` sites broken down by cause, and gaps. Don't judge success on
   "`unknown` % of text hits" alone — a missed site shrinks that ratio for the wrong reason.

---

## 10. Known limits (reported in every reply and in `stats`)

These are accepted boundaries (`R26`, `R29`), not coverage gaps:

- Computed names (`getattr(obj, var)`), runtime-generated members, and `eval`/`exec`.
- Code hidden inside unexpanded macros.
- Callers outside the checkout.
- Until Stage 4: dependency functions that invoke a member on a passed object without either
  declaring a protocol parameter or appearing in the idiom table.
- A wrong annotation/claim that `calu` reviewed and accepted (`R33`).
- Anonymous untyped calls (`f(...)`) to a functor's `__call__`: covered via the functor's
  selectors (where it is constructed, passed, returned, or referenced) and typed calls
  (§4.4), not by scanning every untyped call in the repo.

---

## 11. Implementation stages

| Stage | Scope | Question it answers |
|---|---|---|
| **0. Measure first** | Curate real changes from `calu`'s git history + §9 corpus; prototype fact extraction, §4.1, and core §4.7 rules. | Which type sources actually cut `unknown`s, and what's left? |
| **1. Python (track mode)** | End-to-end two-view pipeline (`changes`, `impact`, 4 answers, obligations, selectors, Hydra/text, on-demand dep decls, idioms, gaps). Run alongside `calu`'s broad search in `track` mode. | Does `codalu` catch the same review work with far fewer LLM calls? |
| **2. Validate** | Compare against broad search on real sessions; test optional pointwise type tool on top `unknown` causes; add `lint` diagnostics. | Does an external type tool pay off? Which scopes are ready for `enforce`? |
| **3. TypeScript** | Build TS adapter; measure structural hand-overs, callbacks, accessors, and broken-file fallback. | Do hand-overs need a dedicated index table? |
| **4. Deps & autofixes** | Global package name scan, trace-to-facts, persistent cache, verified linter fixes — prioritized by actual measured misses. | — |
| **5. Rust & Kotlin** | Evaluate native tools (`rust-analyzer`, Kotlin LS) behind the adapter interface. | — |

**Enforcement gate:** `calu` switches `enforce-commit` / `enforce` to `codalu` for a scope
only after the multi-version corpus and runtime trace checks show **zero unexplained misses**
in that scope.

---

## 12. Settled design decisions

1. **Selectors and the `open` verdict (§2, §4.4).** Check conformance and review the code
   that chose the implementation when the declaration leaves the changed behavior open,
   including references to the class object itself.
2. **Order of work (§11).** Python and TypeScript come before the package scan (`R39`),
   traces as input (`R40`), persistent storage (`R43`), and lint fixes (`R21`) in Stage 4;
   use independent runtime traces earlier to verify recall.
3. **Optional type tool (§8).** Stage 1 Python runs without a language server; measure the
   cost of unresolved sites in Stage 2 before plugging in an external type tool.
4. **`callees` (§7).** Ship `callees` alongside caller search because `calu` needs the
   contracts of every definition an edited function depends on.
5. **Constructors (§4.3).** Subclasses legitimately change constructor signatures, so
   constructors aren't inheritance-bound and class-value construction (`cls(...)`) is
   handled separately.
6. **Two views (§3).** `calu` supplies the last-judged contents, the analysis and
   judgement scopes, and the dependency search roots.
7. **Python first (§11).** Validate Python soundness, speed, and recall on Calu before
   relying on Codalu for enforcement or expanding to new languages.
8. **Structural protocol matching + LLM oracle (§4.2, §4.3).** Maintain each named
   protocol's required methods and relaxed call signatures; surface unjudged structural
   matches (`protocol_matches`) for a one-time LLM oracle decision in Calu, accept
   caller-supplied `declared_bindings` / `excluded_bindings` plus inline binding comments,
   and emit `protocol_unmatches` when a class stops matching a protocol. Every `unknown`
   site carries `review: true` (Calu can bulk-prefilter large batches with a few lines of
   context per site). Keep anonymous `Callable` separate from named protocols.
9. **Simplicity in `codalu-core`.** Keep the resolver lean: structured `Site` fields,
   candidate generation separated from classification, per-query memoization, and direct
   typed hand-overs without speculative indirect dataflow heuristics.
10. **Operations & selector-first `__call__` (§4.4, §4.5).** A class with `__call__` is an
    Operation (like a `Runnable`, `Thread`, or PyTorch `Module`). Functions taking anonymous
    callables already document that they invoke whatever they're given, so `C.__call__`
    reports selectors (instantiation, typed pass/return/store, class references, callable
    decorators, metaclasses) and typed receiver calls — never a repo-wide scan of every
    anonymous untyped `f(...)` call.
11. **Implicit duck-typing scan (§7, §8).** Provide a read-only `duck_types` query that
    groups untyped/`Any` receiver member uses (`obj.close()`, `obj.flush()`) by
    `(owner, receiver)` and root `origins`, ranks high-leverage unannotated origins by
    fan-out, and lists matching existing `Protocol`s and concrete project classes so an LLM
    or developer can formalize contracts where helpful.

---

## 13. Explicitly rejected approaches

These ideas were evaluated and deliberately ruled out of Codalu's design:

- **Opaque dependency exclusions:** never exclude a call site just because a receiver has a
  third-party type whose declaration wasn't read.
- **Marking base-class calls `ruled_out`:** base-class dispatch can execute the override at
  runtime, so it must stay `covered` behind an explicit obligation.
- **Treating bare prose words as `unknown` sites:** comments, docstrings, and ordinary
  strings aren't call sites (only explicit qualified names or known lookup slots count).
- **Using stale ASTs on parse errors:** a half-written file could contain the newly added
  call, so broken files always fall back to raw token hits on the current text plus a gap.
- **Transitive per-package attribute scans:** crawling every installed package transitively
  pulls in every common verb (`get`, `close`, `run`) and narrows nothing.
- **Requiring a language server upfront:** Stage 1 runs standalone in Rust; any external
  type checker is optional, pointwise, and justified by measured `unknown` counts.
- **Chasing indirect protocol hand-overs via custom dataflow:** replaced by structural
  protocol matching + Calu's one-shot LLM oracle.
- **Splitting `unknown` into `review: true` vs. `review: false`:** every `unknown` carries
  `review: true` so nothing is silently dropped; bulk prefiltering lives in Calu.
- **Repo-wide anonymous call scans for `__call__`:** replaced by the selector-first
  Operation model.
