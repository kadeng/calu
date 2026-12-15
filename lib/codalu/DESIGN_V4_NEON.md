# codalu — Design Spec (v4)

> **Status:** Proposed final design (2026-12-15), based on `DESIGN_V3.md` with the small
> review fixes from §15 folded in. Still needs sign-off on the six items in §12 before we
> freeze the protocol. Only the parser benchmark (`codalu parse-check`) exists so far.
>
> **Background docs:** `DESIGN.md` §2 holds the owner's requirements (`R1`–`R45`, all still
> in force); `DESIGN.md` §5.7 has the parser benchmarks. This is a clean-room spec (`R24`)
> and intentionally ignores `calu`'s current reference-search code.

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

Notice why **`covered`** and **`ruled_out`** have to be separate answers:

- Earlier drafts marked `s.draw()` (on `Shape`) as `ruled_out` because under `R38` an
  override must conform to its base class.
- The problem is that `s.draw()` *actually invokes `Circle.draw` at runtime*. Calling it
  `ruled_out` breaks our runtime trace tests (which assert that a real observed call is
  never `ruled_out`) and hides the fact that skipping `s.draw()` is only valid *if* `calu`
  actually verified that `Circle.draw` conforms to `Shape.draw`.

Splitting `covered` out solves both problems. Skipping a `covered` site is a transfer of
work, not a free pass:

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
   covered sites need no        dishonesty finding on C.m     D.m leaves this behavior open
   review                       (must fix code if D is        (e.g. Callable, Task.run).
                                third-party or stdlib, R35)   Still check what D.m DOES
                                                              promise, AND review selectors
                                                              (places that chose/passed C).
```

### Site fields, owners, and coverage

Every site in a reply includes:

- **Answer:** `reaches`, `covered`, `unknown`, or `ruled_out` (exact definitions below).
- **Kind:** `call`, `construct`, `reference`, `decorate`, `select`, `import`, `name_in_text`.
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
| `covered` | Site can dispatch to the target, but sees another declaration `D.m` (e.g. `Shape.draw`). | Skip the site **only if** the obligation `C.m <= D.m` holds. |
| `unknown` | `codalu` can't prove either way. | Send the site to a model (or optional type tool in §8). |
| `ruled_out` | Proven impossible to run the target. | Do nothing; keep the recorded reason. |

**Obligations:** Each unique `(impl_unit, decl_unit)` pair is emitted once with how it
arose (§4.3), its witness locations, and whether `decl_unit` has any documentation. Many
sites can reference the same obligation ID. A missing verdict never discharges an
obligation — it stays pending until `calu` judges it.

**Coverage gaps & limits:** Every query reply names the view(s) it ran on, the **active
limits** (§10) that apply to the result, and a **`coverage_gaps`** list for anything
`codalu` normally inspects but couldn't (parse errors, unreadable encodings, missing
dependency declarations, budget caps hit). An empty `sites` list alongside a gap is an
incomplete answer, not a clean bill of health. If the `codalu` process crashes or times out,
the client synthesizes a process-level gap so `calu` never treats a crash as "no callers".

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
                  + changed bindings (re-exports, base swaps, protocol param changes)
                  + appeared / disappeared obligations
                                    │
  2. calu judges which contracts and changed bindings actually changed in meaning (R41)
                                    │
  3. calu ──► impact(old, new, targets) ──► codalu
              ◄── sites (searched across BOTH views for old & new spellings)
                  + obligations to re-judge
                  + coverage_gaps + active limits
                                    │
  4. calu checks view is still current, then queues reviews / obligations (one hop only)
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
- One batch covers **one hop** (`R41`). If a caller's own contract later changes when the
  agent fixes it, the next batch picks up the next hop.

---

## 4. Resolution rules

### 4.1 Direct names (functions, classes, decorators, aliases)

Calls to free functions, class constructions, decorator applications, and bare references
don't need receiver types — name resolution decides them.

| Resolved target of the name at the site | Answer |
|---|---|
| Resolves to target via scopes, imports, renames, re-exports, or a single top-level/class-level alias (`publish = save`) | `reaches` |
| Resolves to a different concrete definition (local var, param, other import) | `ruled_out` |
| Ambiguous (two possible bindings, unresolvable wildcard import, rebound at runtime) | `unknown` |

The base search looks up every spelling under which a file can see the target across both
views (original name, aliased imports, re-exports, module-qualified `mod.fn`, value aliases).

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
  runtime: `T` plus its subclasses. For a protocol/interface `P`, this includes classes
  inheriting from `P`, classes handed over as `P`, and **transitively** classes in
  `holds(P2)` where a narrower protocol `P2` is handed over as `P`.
- **`lacks(K, m)`** — true iff no value declared as `K` can possibly run *any* `m`: `K` is
  null/primitive, `K` is final without `m`, or all members of `K` are known, no class in
  `holds(K)` defines `m`, and none of them is dynamic.

Decision table for each member `K` of a receiver's declared type:

```
  Is K Any, missing, unresolved, or an unread dependency type?
    ├── yes ──► unknown (+ gap if dependency couldn't be read)
    └── no
         │
         ├── runs(K, m) == C.m ─────────────────────────────► reaches
         │
         ├── runs(K, m) == D.m (another definition)
         │     ├── some class in holds(K) runs C.m ─────────► covered (C.m <= D.m)
         │     └── no class in holds(K) runs C.m   ─────────► ruled_out
         │
         └── K has no m
               ├── some class in holds(K) runs C.m ─────────► reaches (no contract in between)
               ├── lacks(K, m)                     ─────────► ruled_out
               └── otherwise (dynamic / incomplete) ────────► unknown
```

Exact rules for combining and refining this table:

- **Unions:** take the strongest answer across members in the order
  `reaches > unknown > covered > ruled_out`, and keep the obligations from all `covered`
  members.
- **Type variables:** evaluate using the upper bound; no bound gives `unknown`.
- **Concrete-class narrowing (fixes a subtle `R38` trap):** Suppose `preview(x: Shape)`
  checks `if isinstance(x, Circle): x.draw()` and promises *"local preview only"*. Even if
  `Circle.draw` still conforms to `Shape.draw`, `preview` specifically relied on `Circle`!
  So if the table yields `covered`, but the owning unit narrows `e` to `C` (via
  `x: Shape = Circle()`, `isinstance(x, Circle)`, `instanceof`, a class pattern, or a cast),
  upgrade the answer to **`reaches`**. If there's a narrowing check `codalu` can't parse,
  return **`unknown`**.
- **Unresolved protocol hand-overs (`Any -> P`):** Because `holds(P)` only knows about
  typed hand-overs, if *any* value of `unknown`/`Any` type is handed over as protocol `P`,
  and `C` has `P`'s member names, then a call on `P` returns **`unknown`** rather than
  `ruled_out`. That ensures `Any` slows analysis down instead of hiding sites (`R25`).
- **`super().m()`:** Inside a method of `A`, `super().m()` reaches the next definition in
  `A`'s lookup order. If some multiple-inheritance subclass in the project puts another
  class defining `m` after `A` in its MRO, return **`unknown`** for that other definition.

Sanity-check table for target `Circle.draw`:

| Declared receiver type | Result |
|---|---|
| `Circle`, or a subclass inheriting `draw` | `reaches` |
| `Shape` | `covered` (`Circle.draw <= Shape.draw`) |
| `Shape` inside `if isinstance(x, Circle):` | `reaches` |
| `Drawable` (with `Circle` handed over as `Drawable`) | `covered` (`Circle.draw <= Drawable.draw`) |
| `Square \| None` (no class inherits both `Square` & `Circle`) | `ruled_out` |
| Dependency `Base` (read, has no `export`) for `MyModel(Base).export` | `reaches` |
| Dependency type whose declaration couldn't be read | `unknown` (+ gap) |
| `Any` | `unknown` |

### 4.3 How obligations arise

| Source | Rule | Witness |
|---|---|---|
| **Inheritance** | Class `X` runs `I.m` and a class later in `X`'s MRO declares `D.m` (project class, dependency class per `R35`, or protocol listed as a base). Includes mixins: `X(Circle, Other)` binds `Circle.draw` to `Other.draw`. | The class definition |
| **Hand-over (`R36`)** | A value of declared type `T` goes where protocol/interface `P` is expected (call arg, assignment, field, return, standard container element). For every member `m` of `P`, `runs(K, m)` for `T` **and every subclass of `T`** (and transitively for `holds(T)` if `T` is a protocol) is bound to `P.m`. | The hand-over site |
| **Convention (`R31`, `R44`)** | `m` is a language-convention special method (`__hash__`, `__eq__`, etc.). | Adapter's convention table |

Key edge cases:

- **Why subclasses get bound directly to `P`, not just to `T`:** `BasePool.close` might
  happen to satisfy `Closeable.close` without restating every requirement in its own
  docstring. A subclass `SubPool.close` checked only against `BasePool.close` could then
  silently violate `Closeable.close`. Binding subclasses directly to `P` closes that gap.
- **No accidental binding (`R36`):** Merely having a `.close()` method does *not* bind a
  class to `Closeable` until it's inherited from or handed over as `Closeable`.
- **Witness lifetime:** A hand-over obligation lasts as long as at least one witness exists.
  `changes(old, new)` reports obligations that appeared or disappeared.
- **Unresolved hand-overs:** Passing `Any`/`unknown` into a `P`-typed slot is recorded as
  an unresolved hand-over under `P` (used by §4.2).
- **Constructors (`__init__`, `constructor`):** *Not* bound by inheritance — subclasses
  legitimately change constructor signatures. A polymorphic class-value call (`cls(...)` or
  `factory()` with `factory: type[Shape]`) yields `reaches` for `Shape`'s constructor and
  `unknown` for its subclasses' constructors.

### 4.4 Selectors (handling open/weak interfaces & functors)

Consider a functor passed to a generic sort:

```python
def report(rows: list[str]) -> list[str]:
    """Return the rows sorted by length."""
    return my_sort(rows, ByLength())   # my_sort takes Callable[[str, str], int]
```

If `ByLength.__call__` starts writing files, `my_sort` is still honest (it just calls what
it's given). Inside `my_sort`, the call is `covered` by `Callable`, which promises nothing
about side effects. The unit whose docstring actually became a lie is **`report`**, because
`report` is the place that *chose* `ByLength`.

The same holds for generic command/strategy bases (`Task.run` documented as *"run this
task"*) and undocumented TypeScript interfaces (`{ draw(): void }`).

For any obligation on `C.m`, `codalu` can return **selectors** — sites with answer
`reaches` and kind `select`:

- the hand-over sites that witness the obligation,
- units that construct `C` (or a subclass inheriting `m`),
- units that pass, return, or store a value declared as `C`,
- units that reference the class object `C` itself (e.g. `register(NightlyTask)`,
  `HANDLERS = [ByLength]`).

`codalu` returns selectors in two cases:
1. **Automatically** when the declaration `D.m` has **no documentation at all** (a bare
   signature promises nothing about side effects).
2. **On request**, after `calu` judges a documented obligation as `open` (remembering that
   `open` still requires `C.m` to conform to whatever `D.m` *does* promise).

### 4.5 Implicit syntax, accessors, and overloads

- **Syntactic-form special methods (`R44`):** `__call__`, `__enter__`/`__exit__` (and async
  variants), attribute hooks (`__getattr__`, etc.), `__await__`, and constructors have no
  universal behavior contract. Each adapter maps them to the syntax forms that trigger them
  (e.g. value call `x(...)` for `__call__`), and §4.2 decides by the operand's type.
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
  search roots `calu` passes — including Python stdlib/typeshed stubs. No interpreter or
  build tool is ever executed. If a declaration can't be found, return `unknown` + a gap.
- **Idiom table (`R39`):** A small shipped (and project-extensible) table mapping well-known
  framework inversions to the members they call: e.g. `torch.nn.Module.__call__ -> forward`,
  `threading.Thread.start -> run`, `contextlib.closing -> close`, scoped by version and
  argument/receiver position. Calls matching an entry are evaluated via §4.2 (so `model(x)`
  on `model: Model` returns `reaches` for `Model.forward`).
- **Missing idioms** don't rule anything out; they're a documented limit (§10).

### Stage 4 (package scan, tracing, persistent store — `R39`, `R40`, `R43`)

Deferred until Python tracking is proven, with three fixes baked in from review:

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
    key: (content_hash, lang, parser_mode, extractor_ver)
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

- **Hand-over lookup:** Walked on demand from `member -> protocols declaring member ->
  params/fields/returns of those protocols -> call/assignment sites`. No dedicated
  hand-over index until measurements show it's slow. If a search hits its budget cap,
  return partial results + a `coverage_gap`.
- **Scope:** `calu` explicitly passes both **analysis scope** (files readable to resolve
  imports/types) and **judgement scope** (files subject to honesty review). A file excluded
  from review can still resolve imports. `codalu` does not infer scope from `.gitignore`,
  and never leaves the checkout.
- **Freshness (once per batch, not per target):** Stat files in scope and compare
  `(size, mtime, ctime, inode)` against the previous view. Re-hash any file that changed
  **plus** any file modified within the last 2 seconds (prevents missing equal-size edits
  within a single kernel timestamp tick). `calu` can also request a full content-hash check
  (e.g. before accepting a commit in `enforce` mode). View ID = hash of `(paths, content
  hashes, settings)`.
- **Broken / unparseable files:** Never use stale facts from an earlier parse to exclude
  sites (in TypeScript, `oxc` often returns no AST on a half-written edit, so stale facts
  would hide a newly added call). Instead, run a raw token search over the current text,
  emit hits as `unknown` owned by the file, mark names resolved *through* that file as
  `unknown`, and attach a `coverage_gap`. Keep last-good facts only as UI outline hints.

---

## 7. Process & JSON-RPC protocol

Architecture choices locked by `R45`: **Rust**, **MIT license**, **separate worker
process** (`codalu serve`), and **native Rust parsers** per language (`ruff_python_parser`,
`oxc_parser`/`oxc_semantic`/`oxc_resolver`, `saphyr-parser` for YAML).

- One `codalu serve` process per session OS user (never running as root on agent-written
  code), serving that user's checkouts/worktrees.
- **Read-only:** `codalu` writes no files; anything that needs persistence is returned to
  `calu` to write atomically outside agent-writable directories.
- **Wire format:** JSON-RPC 2.0 over newline-delimited stdio; Rust message types generate
  the JSON Schema used to check the Python client.

| Method | Purpose |
|---|---|
| `open`, `view`, `release` | Register checkout (scope + search roots); mint disk or overlay views; free old views. |
| `changes(old, new)` | Changed/added/removed units (old & new contract parts), changed bindings, obligation diffs. |
| `impact(old, new, targets)` | Batched sites (4-way answers), obligations, gaps, active limits; selectors on request. |
| `unit`, `outline`, `types` | Single unit contract/span; file outline; project type list & hierarchy. |
| `bindings` | Obligations of a unit, or obligations established by a file. |
| `callees` | Definitions called inside a unit, with their contract parts (§12, item 4). |
| `lint`, `stats` | Missing-annotation/claim diagnostics; counts by answer & cause, timings, limits. |

Unit identity in a view is `(path, qualname, kind, overload/accessor discriminator)`. A
rename shows up as one removed unit and one added unit. Lost views, timeouts, and
cancellations return JSON-RPC errors — never an empty success list.

---

## 8. Type tool, linter, and future languages

- **Optional pointwise type tool:** Stage 1 Python runs standalone with no language server.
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
- **Languages (`R18`, `R30`):** Python first, then TypeScript. Include one structural
  TypeScript case in the Stage 1 corpus so the shared core/reply schema is sanity-checked
  early. For Rust and Kotlin (Stage 5), evaluate native tools (`rust-analyzer`, JetBrains
  Kotlin LS) before writing custom inference.

---

## 9. Testing & measurements

1. **Two-version (and multi-edit) corpus:** Small projects in `(old, new)` pairs asserting
   exact units to review, obligations, allowed `ruled_out` sites, and gaps. Every case must
   produce identical output across four modes: cold build, incremental update, in-memory
   overlay, and process restart. Every bug fixed later gets a permanent case.

   | Scenario | Must produce |
   |---|---|
   | `upload_key` changes, `sync` untouched | `sync` reviewed — even if `sync` is dead code (`R4`) |
   | Override conforms, then violates base | `covered` with one obligation; violation flagged on override; never `ruled_out` |
   | Functor (`ByLength.__call__`) gains effect | `report` found via selector (`select`), while `my_sort` stays honest |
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

## 12. Decisions needed from the owner

1. **Selectors & `open` verdict (§2, §4.4):** Confirm adding the `open` obligation verdict
   and reviewing selector sites (fixes the `ByLength` functor / `Task.run` hole left by
   `R38`).
2. **Staged order of work (§11):** Confirm keeping `R21` (lint fixes), `R39` (package scan),
   `R40` (tracing), and `R43` (persistent store) in Stage 4 rather than v1.
3. **Optional type tool (§8):** Confirm keeping Python Stage 1 standalone and treating an
   external pointwise type tool as an optional Stage 2 addition gated on measurements.
4. **Adding `callees` (§7):** `R1` only asked for caller search, but `calu` needs callee
   contracts when judging an edited unit and `codalu`'s index already has them. Confirm
   including `callees`.
5. **Constructors (§4.3):** Confirm that subclass `__init__`/`constructor` methods are not
   Liskov-bound to superclass constructors.
6. **Two-view contract (§3):** Confirm that `calu` will supply the last-judged file contents
   (`old` view) along with explicit analysis/judgement scopes and dependency search roots.

---

## Appendix: What changed across drafts

This spec keeps `CODEX_DESIGN_V2.md`'s overall structure (two views, three separate
questions of reachability/work/coverage, Python standalone before optional type tools,
owner requirements staged rather than dropped) and `NEON_DESIGN_V2.md`'s concrete rules,
4-value site enum, local type list, and RPC/reply shapes. It also folds in the six final
review fixes from V3 (searching both views in `impact`, requiring conformance to explicit
promises under `open`, reporting active limits per reply, transitive protocol `holds`,
class-object references as selectors, and aliased imports as sites).

Deliberately dropped from earlier drafts: opaque dependency exclusions, marking base-class
calls `ruled_out`, treating bare prose words as `unknown` sites, using stale TS ASTs on
parse errors, transitive per-package attribute scans, and forcing a language server as a
mandatory Layer 2 before measuring Stage 0–1.

