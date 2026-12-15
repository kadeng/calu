# codalu: Design v2 (Reconciled)

Status: Proposed reconciled architecture (2026-12-15), integrating `DESIGN.md`, `NOTES.md`,
`DESIGN_REVIEW.md`, and `CODEX_REVIEW.md`.

`codalu` is a fast, isolated Rust code-intelligence helper for `calu`'s code honesty system.
It answers two core questions for a checkout, always with **explicit accountability**:

1. **Upstream (blast radius & obligations):** Between a previously judged snapshot and the
   current checkout, which unchanged units, conformance obligations, or configuration entries
   can no longer rely on their earlier honesty judgement?
2. **Downstream & structure:** What are a file's units, contracts (signatures, doc comments,
   decorators, bases, import-time code), and project callees?

`codalu` supplies **facts, candidates, obligations, and coverage gaps**. `calu` owns all
semantic judgements (whether a contract's meaning changed, whether code conforms to a
contract, and whether a review result is accepted or invalidated).

---

## 1. Summary of Changes from Design v1

| Area | Design v1 (`DESIGN.md`) | Design v2 (This Document) | Why |
|---|---|---|---|
| **Outcome model** | 3-way: `reaches`, `unknown`, `ruled out` | **4-way:** `review`, `covered_by_obligation`, `excluded`, `unknown` | Separates "cannot execute" from "can execute, skipped only if Calu verifies conformance"; reconciles R38 with trace verification (T16). |
| **Open vs. closed interfaces** | All overrides/protocols treated as closed Liskov contracts | Distinguishes **closed behavioral contracts** from **open/weak dispatch interfaces** (`Callable`, undocumented TS `{ m() }`, generic `Task.run`) | Fixes silent misses on functors (`ByLength.__call__`), strategy subclasses, and signature-only structural interfaces. |
| **`Optional` & `holds(T)`** | D9 dropped `holds(T)`, breaking `Square \| None` | D9 adds a disjointness rule (`no class in holds(T) defines m`) for closed/primitive/nullish types | Prevents every `T \| None` / `T \| undefined` call from becoming `unknown`. |
| **Narrowing guards** | Ignored ("narrowing only rules out more") | Tracks lightweight guards (`isinstance`, `instanceof`, concrete assignments to wider vars) | Under R38, narrowing can **add** a required review (e.g. `if isinstance(x, Circle): x.draw()`). |
| **Dependency types** | Treated as opaque exclusions (D10/P2) | **Never opaque-excluded.** Read referenced declarations (incl. stdlib/typeshed) on demand; otherwise `unknown` | Fixes unsound exclusion when a project subclass adds a method not on the dependency base, or when a dependency type aliases `Any`. |
| **Unresolved `Any → Protocol`** | Dropped `finish(x)` with no binding created | Indexes unresolved hand-overs by `(protocol, member)` and surfaces them when matching methods change | Preserves the rule that `Any` slows analysis rather than silently hiding sites. |
| **State transitions & staleness** | Single-checkout queries + 2-spelling search (D12) | **Snapshot-to-snapshot diffs** (against last-judged snapshot) + resolution-change events (re-exports, base swaps, binding shifts) + in-memory overlays | Catches `A → B → C` edits, re-export swaps, base-class swaps, and pre-edit gate checks. |
| **Coverage & parse failures** | Stale facts on TS parse error (§5.7); `unknown` requires a site | Every response carries `snapshot_id` + **`coverage_gaps[]`** + raw text fallback for broken files; stale facts are hints only | Eliminates silent empty answers when files fail to parse or a worker crashes. |
| **Strings & non-code (D16)** | Bare words in strings are `unknown` | Qualified dotted names + format hooks (Hydra `_target_`, `mock.patch`, `getattr`, entry points); prose strings ignored | Avoids the ~41% string/docstring false-positive noise bomb. |
| **Architecture & scope** | Custom type system + venv scanner + runtime tracer + custom linter/autofixer in v1 | **3-layer inverted hybrid:** lean Rust Layer 1 + optional **pointwise type oracle** Layer 2 (`basedpyright`/`pyrefly`/`tsserver`) + Calu LLM Layer 3. Venv scan, tracer-to-facts, and custom linter/autofixer deferred until measured | Cuts ~60% of v1 complexity while giving full generics, TS structural/contextual types, and zero false negatives. |
| **Callee lookup** | Not in `codalu` | Added `callees(unit)` and module import-time code to `codalu` | Almost free on the same index; replaces Python-only AST logic in `calu` across languages. |

---

## 2. Core Principles & Guarantees

1. **No silent empty answers.** Every skipped review must be justified by either (a) a
   machine-checkable execution exclusion (`excluded`), or (b) an explicit, verifiable
   conformance obligation (`covered_by_obligation`) that `calu` tracks and settles.
2. **Completeness is anchored outside type checkers.** Candidate generation always starts
   from `codalu`'s own syntax/text index over the project checkout. Type resolution —
   whether inside `codalu` or in an external pointwise oracle — may only narrow candidates
   with an explicit reason; errors, timeouts, or missing declarations leave candidates
   visible (or emit a `coverage_gap`).
3. **Separate execution from review obligations.** A call `paint(x: Shape)` *can* execute
   `Circle.draw`, yet needs no caller review *if and only if* `Circle.draw` conforms to
   `Shape.draw`'s behavioral contract. `codalu` never conflates "cannot run" with
   "covered by conformance".
4. **Separate syntax facts from checkout semantics.** Syntax facts of a file depend only
   on `(content_hash, language, parser_mode, extractor_version)` and may be shared across
   worktrees and snapshots. Module identity, relative imports, inheritance, and bindings
   always resolve within a specific checkout snapshot.
5. **One hop per query.** `codalu` computes direct impact and changed resolutions for a
   snapshot pair; `calu` judges whether any unit's semantic contract changed and decides
   whether to query the next hop.
6. **Checkout isolation & explicit scope.** A query stays inside one checkout. `calu`
   passes explicit **analysis scope** (files readable to resolve imports/types) and
   **judgement scope** (files subject to honesty review, respecting `honesty.excluded_*`,
   `exclude_hidden`, `exclude_ignored`, `generated_paths`). `codalu` never guesses scope
   solely from `.gitignore`.

---

## 3. Domain Model

### 3.1 Units & Identities

A **unit** is any executable or contract-bearing entity with a stable identity within a
snapshot:

- **Module top-level unit (`path:`)**: executable import-time statements (top-level calls,
  loops, attribute/item mutations, non-defining assignments — excluding pure definitions,
  `if TYPE_CHECKING`, and `if __name__ == "__main__"`).
- **Function / method / class (`path:QualName`)**: signature, decorators/annotations,
  base classes / implemented interfaces, and attached doc comment.
- **Accessors have distinct identities**: `@property` getter (`C.x#get`), setter
  (`C.x#set`), deleter (`C.x#del`), and TypeScript `get x` / `set x` are distinct targets
  matched by read, write, and delete syntax respectively.
- **Overload groups**: overload signatures and their implementation body share a group
  identity while preserving each overload's parameter arity range.
- **Configuration nodes (`path#key.path`)**: non-code entries that reference executable
  units (e.g. Hydra/OmegaConf `_target_`, `pyproject.toml` `[project.scripts]`). They are
  returned with their file, key path, referenced target, supplied keys, and unresolved
  interpolations — never forced into a fake function unit.

### 3.2 Evaluation-Time Unit Ownership

Every site carries its **owning unit(s)**. Where an expression runs at definition/import
time rather than (or in addition to) call time, `codalu` attributes it accurately:

- Function default arguments (`def report(dst=choose_dest()): ...`) and decorator
  expressions (`@retry(make_policy())`) are attributed to **both** the enclosing module
  unit (runs at import/class-definition time) and the decorated/defined unit.
- Class body statements belong to the class and enclosing module import-time unit.

### 3.3 The Four-Way Accountability Model

For a target unit `C.m` (or function/class/module `U`), every candidate site gets one of
**four** answers, each carrying structured evidence:

| Outcome | Meaning | What `calu` Does |
|---|---|---|
| `review` | Site directly uses the target (or constructs/passes a concrete class into an open interface). | Judge the enclosing unit(s) again. |
| `covered_by_obligation` | Dispatch *can* reach `C.m`, via declaration `D.m`, and the site sees only `D.m`. | Verify or reuse a valid conformance verdict for `(C.m <= D.m)` **provided `D.m` has a closed behavioral contract**. If `D.m` is missing, unreadable, unjudged, or open/weak, promote to `review` or report an unresolved obligation. |
| `excluded` | Proven impossible to invoke `C.m` (different local/import binding, disjoint receiver type with no path to `C.m`, strictly disjoint overload arity). | Skip, recording the proof reason. **Invariant:** no runtime-traced call to `C.m` may ever fall here. |
| `unknown` | Missing/unresolved receiver type, `Any`, unmodeled guard, uninspected dependency, or dynamic construct. | Pass to Layer 2 (pointwise type oracle) if enabled, else Layer 3 (`calu`'s LLM judge). |

Many sites may cite the same obligation ID `(impl_unit, decl_unit, binding_kind, evidence)`.
`calu` judges each unique obligation once for the current pair of `(impl_version, decl_version)`.

---

## 4. Decision Rules

### 4.1 Direct Name Sites (Functions, Classes, Decorators, Value Aliases)

For a non-method unit `U`:
- Resolve the name through local scopes, imports, renames, re-exports, and **simple
  module-level / class-level value aliases** (`publish = save`).
- Candidate search uses **all spellings** through which any file can see `U` (original
  name, aliased imports, re-exports, value aliases, qualified `mod.U`), across both the
  baseline and current snapshot.
- Outcomes:
  - Resolves to `U` → `review` (site kind: `call`, `construct`, `decorate`, `reference`,
    or `alias_import` if renamed under a non-generic alias).
  - Resolves to a different concrete definition → `excluded`.
  - Plain non-aliased `import` or `type_use` → **not** a `review` site for `U` itself;
    plain `import` *is* a `review` site when the **module's import-time unit** changes.
  - Wildcard import, ambiguous binding, or unresolved forwarding → `unknown`.

### 4.2 Receiver-Typed Member Sites (Revised D9)

Let the site be an access/call `e.m` (or `e.m(...)`, `e.m = v`, `del e.m`) with target
`C.m`. Let `T` be the **effective static type** of `e` at the site (incorporating
narrowing guards, §4.3).

Helper relations provided by each language adapter:
- `runs(K, m)`: the concrete or declared member selected by looking up `m` on static type
  `K`, **excluding catch-all dynamic hooks** (`__getattr__`, TS index signatures
  `[key: string]: any`).
- `holds(T)`: the set of classes whose instances a value of type `T` can hold.
- `cannot_have_member(K, m)`: true iff `K` is a closed/final/primitive/nullish type
  (`NoneType`, `null`, `undefined`, `int`, `str`, `bool`, `@final` class) or a closed
  project class with no subclass in `holds(K)` that defines `m` (and no dynamic hook).

For each union member `K` of `T`, classify `(K, m)`:

| Condition on `K` | Member Classification |
|---|---|
| `K` is `Any`, `unknown`, `object` (without `m`), unresolved, or an uninspected dependency type | `unknown` |
| `runs(K, m) == C.m` | `review` |
| `cannot_have_member(K, m)` is true | `excluded` |
| `runs(K, m) == D.m` (`D.m != C.m`) AND `C` cannot inhabit `K` (neither subclass nor structural match) | `excluded` |
| `runs(K, m) == D.m` (`D.m != C.m`) AND `C` can inhabit `K` (subclass, mixin MRO, or structural match) | `covered_by_obligation(C.m <= D.m)` |
| Otherwise (`K` does not declare `m` and is not proven disjoint from `C`) | `unknown` |

Combine across union members `K ∈ T`:
1. If **any** member is `review` → `review`.
2. Else if **any** member is `unknown` → `unknown`.
3. Else if **any** member is `covered_by_obligation` → `covered_by_obligation` (listing all
   applicable obligations).
4. Else (every member is `excluded`) → `excluded`.

**Why this fixes v1's soundness bugs:**
- `x: Square | None` calling `x.draw()` for `Circle.draw`: `Square` → `excluded` (assuming
  no `Squircle(Circle, Square)` mixin), `NoneType` → `cannot_have_member` → `excluded`.
  Combined: **`excluded`** (no longer `unknown`!).
- `m: torch.nn.Module` calling `m.export_weights()` for `MyModel.export_weights`:
  `torch.nn.Module` is inspected on demand, does *not* declare `export_weights`, and
  `MyModel` inherits from it → **`unknown`** (no longer unsafely excluded!).
- `x: Shape` calling `x.draw()` for `Circle.draw`: **`covered_by_obligation(Circle.draw <= Shape.draw)`**
  (distinct from `excluded`, so trace verification passes and Calu must verify the obligation!).

### 4.3 Local Types & Narrowing Guards (Revised D18/D19)

**Layer 1 (fast local resolver)** handles the high-yield 80/20 cases per language:
- Declared parameter, return, variable, and class-field annotations.
- `self` / `cls` / `this`, plus **unannotated `self.attr = expr` assignments in `__init__`
  / constructors** (upper bound across all assignments to `self.attr` in the class).
- Constructor calls (`x = Circle()`, `new Circle()`), simple local copies (`y = x`),
  `await coro()`, `with ctx() as x:` (via `__enter__`/`__aenter__`), `except E as e:`,
  standard container iteration/indexing (`list[T]`, `dict[K, V]`, `set[T]`, `tuple[...]`,
  `T[]`, `Promise<T>`), and `@property` return types.
- Chain resolution (`self.scene.active.draw()`).

**Narrowing & concrete-value safety rule (fixes Codex §1):**
An upper bound on runtime classes and the contract an author relied on are different
questions under R38:
- If a call `x.draw()` occurs inside a narrowing guard (`isinstance(x, C)`,
  `type(x) is C`, `x instanceof C`, TS discriminant guard) or after a direct concrete
  assignment (`x: Shape = Circle()`), use the **narrowed type** if modeled cleanly, or
  emit `unknown` if a guard mentions the target class / cannot be modeled — **never**
  downgrade a narrowed site to `covered_by_obligation(Shape.draw)`.

**Decorators (revised D21):**
- Decorators are part of a unit's contract (changes always trigger Calu review) and
  create a `decorate` site for the decorator unit.
- Return types of decorated functions are preserved for built-in/stdlib known-preserving
  decorators (`@staticmethod`, `@classmethod`, `@property`, `@override`, `@abstractmethod`,
  `@lru_cache`, `@cache`, `@overload`) and project decorators whose signature preserves
  return type (`ParamSpec` / `TypeVar` `Callable` pattern) or that are listed in project
  config; otherwise `unknown` (resolved by Layer 2 oracle if enabled).

### 4.4 Mandatory Obligations, Open Interfaces, and Unresolved Hand-Overs

#### A. Closed Behavioral Contracts vs. Open Dispatch Interfaces
When `codalu` emits `covered_by_obligation(C.m <= D.m)`, it supplies `D.m`'s signature,
doc comment, decorators, and provenance. `calu` classifies `D.m`:
- **Closed behavioral contract** (e.g. `Closeable.close`, `Drawable.draw`, `Shape.draw`
  with specific semantics): `calu` checks whether `C.m` conforms to `D.m`. If yes, callers
  seeing only `D.m` need no review. If no, `C.m` is marked dishonest.
- **Open / weak dispatch interface** (no doc comment / signature-only structural interface
  such as TS `{ draw(): void }`, `Callable`, generic `Task.run` / `Command.execute` /
  `Handler.handle`): conformance cannot rule out surprising side effects!
  - For **functors (`__call__`)** and **open dispatch interfaces**, `codalu` provides a
    query mode (or automatic expansion when `D.m` has no doc comment / is marked open)
    that returns **construction, reference, and upcast sites of class `C`** (`ByLength()`,
    `NightlyTask()`) as `review` sites — matching `calu`'s comparator rule ("the unit
    that chooses and hands over the concrete object must name its effects").

#### B. How Obligations Arise (Fixed Transitivity & Constructors)
1. **By inheritance / MRO:** `C` inherits from `D` and overrides `D.m`, or mixin `X(C, D)`
   takes `m` from `C` ahead of `D`.
   - **Constructors (`__init__`, `constructor`):** NOT mechanically Liskov-bound to
     superclass constructors (subclasses normally change constructor parameters). Bound
     only when constructed polymorphically (`cls(...)` on `type[D]`) or via a factory
     protocol.
   - **Cooperative `super().m()`:** For multiple-inheritance class `X(A, B)` where `A.m`
     calls `super().m()`, `A.m` is recorded as a `review` site if `B.m` changes.
2. **By hand-over to a protocol/interface:** A value of type `T` is passed, assigned, or
   returned where protocol/interface `P` is expected.
   - **Transitivity fix (S4):** The obligation `(P.m)` applies to `runs(T, m)` **and to
     every subclass `Sub` of `T` that overrides `m`** (not only `T.m`), so a subclass
     checked against `T.m`'s weaker docstring cannot silently violate `P.m`.
3. **Unresolved `Any → Protocol` hand-overs (fixes Codex §1):**
   - When an expression of type `Any` or `unknown` is handed to a parameter/variable/return
     declared as protocol/interface `P`, `codalu` indexes that hand-over by `(P, member)`
     for every member of `P`.
   - When any project method `C.m` matching `member` changes, `codalu` emits the
     unresolved hand-over site (and, if `C` structurally matches `P`, flags the protocol
     obligation as **unresolved** rather than silently dropping `P`'s callers).
4. **By language convention:** Special methods with universal conventions (`__hash__`,
   `__eq__`, `__lt__`, `__repr__`, `__len__`, `__getitem__`, `__iter__`, arithmetic
   operators) are reported as `convention_bound` and judged locally by `calu`'s honesty
   checker. Syntactic-form special methods with no universal contract (`__call__`,
   `__enter__`/`__exit__`, `__aenter__`/`__aexit__`, `__getattr__`, `__await__`) retain
   form-based sites (plus class construction/upcast sites for `__call__`).

### 4.5 Overloads & Variadics (Revised D14)

- Exclude a call by argument count **only** when the call's possible arity interval is
  strictly disjoint from the union of all matching overloads' accepted arity intervals.
- Any call containing spread/variadic arguments (`*args`, `**kwargs`, `...args`) has an
  unbounded upper arity and is **never** excluded by argument count.

### 4.6 Strings & Configuration Files (Revised D16)

- **Qualified dotted names** matching a project unit (`shapes.Circle.draw`,
  `shapes.cli:main`) in string literals or config files → `review` (kind: `name_in_text`).
- **Format-specific adapters:**
  - Hydra / OmegaConf YAML: `_target_` is resolved as a construct/call site, returning
    file, key path, target unit, sibling argument keys, and any unresolved interpolations
    (`${...}`).
  - Python packaging/test hooks: `pyproject.toml` `[project.scripts]` / entry points,
    `mock.patch(...)`, `monkeypatch.setattr(...)`, `getattr(obj, "lit")` / `setattr(...)`.
- **Ordinary prose strings, docstrings, comments, and arbitrary single words** are **not**
  sites (eliminating the ~41% noise bomb).

---

## 5. Snapshots, Resolution Diffs & Coverage Gaps

This is the backbone that ensures `calu` never acts on stale or partial answers.

### 5.1 Immutable Snapshots & In-Memory Overlays

- A checkout is refreshed **once per batch** (never once per target) to produce an
  immutable `snapshot_id`.
- Requests may supply **in-memory file overlays** (`{path: content}`) layered on top of
  the checkout (for pre-edit gate checks and `before`-vs-`after` comparisons without
  touching disk).
- Freshness walk (`T8` revised): compare `(mtime, ctime, size, inode)` against the last
  snapshot, **and** unconditionally re-hash any file whose `mtime` is within a configurable
  racy-filesystem window (default 2 seconds) of the previous scan, or when `calu` requests
  a full content-hash reconciliation (e.g. before final commit acceptance in `enforce`).

### 5.2 Snapshot-to-Snapshot Diffs (Fixes Codex §2)

`calu` tracks the `baseline_snapshot_id` against which units were last judged (handling
`A → B → C` sequences, merges, worktrees, and restarts — if a snapshot is no longer in
memory, `calu` supplies the historical file contents from git/state or widens review).

Given `(base_snapshot, current_snapshot)`, `codalu` reports **all** changes that can
invalidate prior judgements, even when neither endpoint's body or docstring changed:

1. **Changed / added / removed definitions** (with old & new contract parts: signature,
   doc comment, decorators, base classes, module import-time code) → `calu` judges which
   contracts semantically changed.
2. **Changed resolutions (effective contract shifts):**
   - **Re-export / alias target swap:** `facade.py` switches `from .local import save` →
     `from .remote import save`. `codalu` emits all importers of `facade.save` with the
     old and new target declarations so `calu` asks whether the effective contract changed.
   - **Base-class / MRO swap:** `class Report(LocalWriter)` → `class Report(RemoteWriter)`.
     `codalu` computes inherited member changes (`runs(Report, m)` changed) and emits
     affected callers of `Report.m` (and newly established/removed inheritance obligations).
   - **Binding shifts elsewhere:** Changing `def finish(x: Any)` → `def finish(x: Closeable)`
     creates new obligations for existing unchanged `finish(pool)` calls across the
     checkout; removing one of two hand-overs leaves the other intact.
3. **Invalidated assumptions for cross-session verdict reuse:** `codalu` can return the
   **assumption fingerprint** of a reviewed unit (resolved callees + active obligations +
   dependency declaration hashes) so `calu` only reuses a cached verdict across sessions or
   worktrees when those assumptions still match.

### 5.3 Explicit Coverage Gaps (Fixes Codex §3)

Every `codalu` response includes:

```json
{
  "checkout_id": "...",
  "snapshot_id": "...",
  "scope": { "analysis_files": 489, "judgement_files": 487 },
  "coverage_gaps": [
    {
      "kind": "parse_error | unreadable_encoding | missing_dependency_decl | broken_import | worker_degraded",
      "paths": ["src/ui/panel.tsx"],
      "detail": "oxc parse failed at line 42; raw text fallback applied",
      "invalidates_exclusions": true
    }
  ],
  "sites": [...],
  "obligations": [...]
}
```

- When a file fails to parse (common in `oxc` mid-edit on TypeScript), `codalu` **never**
  uses stale facts to rule out sites. It records a `coverage_gap` and runs an independent
  **raw text token scan** over the current file text, emitting any matching tokens as
  `unknown` sites. (Last-known parsed facts may be returned only as labeled UI outline
  hints, never for exclusions.)
- If the `codalu` worker crashes or times out, the Python client synthesizes a
  `worker_degraded` coverage gap so `calu` never mistakes a failure for a clean empty set.

---

## 6. Three-Layer Inverted Hybrid Architecture

Rather than re-implementing four full type checkers inside `codalu` (and building a custom
linter/autofixer to compensate for weak inference), responsibilities split cleanly across
three layers:

```
┌──────────────────────────────────────────────────────────────────────────┐
│ Layer 1: codalu (Rust daemon, project files + on-demand dep decls)       │
│  • Fast AST parsing (ruff_python_parser, oxc_parser, saphyr-parser)      │
│  • Unit outlines, contracts, import-time code, and callees(unit)         │
│  • Scope, import, alias, re-export, and value-alias resolution           │
│  • 80/20 local types + narrowing guards + Optional-safe 4-way D9         │
│  • Inheritance & hand-over obligations + unresolved Any->Protocol index  │
│  • Qualified strings & Hydra/YAML _target_                               │
│  • Snapshot diffs, batched queries, in-memory overlays, coverage_gaps    │
└───────────────────────────────────┬──────────────────────────────────────┘
                                    │  ~85–90% settled in <20 ms
                                    │  remaining `unknown` sites
                                    ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ Layer 2: Pointwise Type Oracle (optional, inverted, outside codalu)      │
│  • basedpyright / pyrefly (Python), tsserver (TS), rust-analyzer (Rust)  │
│  • Triggered ONLY when Layer 1 leaves > N `unknown` sites (e.g. N = 5)   │
│  • Queried ONLY for type/definition at exact (file, line, col)           │
│  • NEVER used for `references` -> CANNOT cause silent false negatives    │
│  • Never overrides a narrowing guard or drops an unresolved obligation   │
│  • Gives full generics, ParamSpec, TS Pick/Omit/contextual .map() FREE   │
└───────────────────────────────────┬──────────────────────────────────────┘
                                    │  small dynamic residual
                                    ▼
┌──────────────────────────────────────────────────────────────────────────┐
│ Layer 3: calu's LLM Judge (already exists)                               │
│  • Judges remaining `unknown` sites & semantic contract conformance      │
│  • Enforces D32 on edits (suspicious unchecked annotations on Any)       │
└──────────────────────────────────────────────────────────────────────────┘
```

### 6.1 Technology & Process Model

- **Language & licence:** Rust, MIT (`lib/codalu/` Cargo workspace). No AGPL/Affero
  dependencies (`cargo deny`).
- **Process model:** Separate `codalu serve` process speaking versioned JSON-RPC 2.0 over
  newline-delimited stdio, with JSON Schema generated from Rust message types. One worker
  process per session OS user (never running as root on agent-written files), supporting
  multiple checkouts/worktrees sharing content-addressed syntax facts.
- **Read-only worker:** `codalu` writes no files. Any persisted cache (if later added) is
  returned to `calu` to write atomically outside the agent's writable paths.
- **Parsers:** `ruff_python_parser` (pinned exact version behind one adapter module),
  `oxc_parser` + `oxc_semantic` + `oxc_resolver` (pinned exact version, JSX enabled for
  `.js`), `saphyr-parser` for YAML.

### 6.2 Dependencies & Idioms (Pragmatic v1)

What v1 reads from dependencies (including Python's stdlib / bundled typeshed stubs):
1. **On-demand declaration lookup (P2 items 1–2):** When a project class inherits from a
   dependency type `Dep`, or a receiver is annotated with `Dep`, or a project object is
   passed to a dependency function `dep.fn(...)`, `codalu` reads `Dep`'s or `dep.fn`'s
   declaration (member names, docstrings, parameter types, following simple type aliases
   and bounded type variables) on demand to populate `runs(Dep, m)` and obligation
   evidence. If a dependency declaration cannot be found or parsed, `codalu` emits
   `unknown` + a `missing_dependency_decl` gap (never an opaque exclusion).
2. **Explicit, extensible idiom table:** A small shipped table of well-known framework
   inversions (`torch.nn.Module.__call__ → forward`, `threading.Thread.start → run`,
   `contextlib.closing → close`, etc.) plus per-project config additions, with strict
   provenance tags (`shipped`, `project`, `traced`, `judged`).
3. **Security boundary on `D4` (annotations on `Any`/unknown):** `codalu` records the
   provenance of any exclusion that relied on an unchecked annotation over an `unknown`
   expression (`unchecked_claim` flag in evidence) and surfaces such declarations on edits
   so `calu`'s honesty checker enforces R33/D32 at write time — and knows which exclusions
   depend on external configuration/data assumptions.

### 6.3 Index Data Structures & Reverse Lookups

Per-file facts (immutable, keyed by `(content_hash, language, parser_mode, extractor_version)`):
- Units (with spans, contracts, decorators, bases, import-time statements)
- Imports, re-exports, and top-level value aliases
- Member accesses/calls/constructs/references with local receiver expressions & narrowing
  guards
- Callee references per unit (for `callees(unit)`)
- Hand-over sites (calls/assignments/returns targeting declared parameter/variable types)
- Qualified strings & config targets

Checkout-level incremental tables (updated from per-file diffs):
1. `token → files` (inverted identifier/attribute/qualified-text index)
2. `type → direct_subtypes` and `type → direct_supertypes`
3. `qualname → unit_def` and `module → importers`
4. **Reverse protocol/hand-over table (fixes F2 / Codex §"Build" #2):**
   `member_name → protocols_declaring_member` and `protocol → hand_over_sites` (both typed
   and unresolved `Any → Protocol`). If a language/project has an overly broad structural
   interface fan-out (e.g. TypeScript `{ length: number }` or `{ toString() }`), `codalu`
   applies a configurable fan-out cap and falls back cleanly to retaining broader
   candidates with a `coverage_gap` note rather than blowing latency budgets.

### 6.4 JSON-RPC Request Surface (`T3` Revised)

- `checkout.open(root, analysis_scope, judgement_scope, env_paths)` → `checkout_id`
- `checkout.refresh(checkout_id, overlays?, reconcile_hashes?)` → `snapshot_id`, `coverage_gaps`
- `snapshot.diff(base_snapshot_id, head_snapshot_id)` → changed/added/removed definitions,
  resolution changes (re-export swaps, base swaps, binding shifts), `coverage_gaps`
- `query.blast_radius(snapshot_id, targets[], base_snapshot_id?, include_open_interface_sites?)`
  → batched `sites[]` (4-way outcomes + evidence), `obligations[]`, `coverage_gaps`
- `query.unit_context(snapshot_id, unit_ids[])` → contract parts, active obligations,
  **`callees[]`** (with contracts), assumption fingerprint
- `query.file_outline(snapshot_id, path)` → units with spans and enclosing lookup
- `query.types(snapshot_id)` → project types, hierarchy, structural protocol matches
- `query.unchecked_claims(snapshot_id, paths[])` → annotations/casts over `unknown`
  expressions (for `calu`'s R33/D32 edit check)
- `stats(snapshot_id)` → index memory, file counts, `unknown` counts by cause

---

## 7. Explicitly Deferred Scope (Not in v1)

These items from Design v1 are **intentionally deferred** until real `calu` sessions prove
they pay for their complexity:

1. **Whole-venv transitive attribute-name scanning (D34) & persistent binary cache (T9):**
   High risk of exploding `unknown` sites on common verbs (`close`, `run`, `get`, `load`)
   plus high maintenance cost parsing executable `.pth` / editable installs / C extensions.
   If ever added, persist direct per-artifact scan facts keyed by `(artifact_hash, extractor_version)`
   and resolve transitive deps in the active environment only, never overriding idiom
   entries and never letting a single LLM negative judgement become a global rule.
2. **Runtime call tracing as a production fact source (D40):**
   Limited by C frames, `asyncio` event loops, RPC boundaries, and the enforce-mode
   chicken-and-egg problem (review finishes before tests run). **Keep tracing strictly as
   an offline recall-verification test harness first** (§8.2).
3. **Standalone custom annotation linter & autofixer (R20/R21):**
   With Layer 2's pointwise type oracle handling idiomatic Python/TypeScript, forcing extra
   local annotations is unnecessary for v1. Existing linters/type checkers (`basedpyright`,
   `pyrefly`, `tsc`) already cover boundary annotations where desired. Revisit only if
   measured `unknown` counts on real projects remain high after Layer 2.
4. **Rust & Kotlin adapters (R30/D33/T13):**
   Keep the core language-agnostic, validate Python + TypeScript first, then evaluate
   `rust-analyzer` / JetBrains Kotlin LS (behind the same 4-way Layer 1 + Layer 2 contract,
   running build-free or sandboxed so untrusted build scripts never run before review).

---

## 8. Verification, Targets & Phased Delivery

### 8.1 Performance Targets (Preserved from R42, Plus Recall & Cost)

| Metric | Project like `calu` (500 files / 250k LOC) | Large (10k files / 3M LOC) |
|---|---|---|
| Cold index build | < 1 s | < 10 s |
| Incremental refresh (1 file) | < 10 ms | < 10 ms |
| Batch refresh walk | < 10 ms | < 100 ms |
| Batched query (typical target) | < 20 ms | < 50 ms |
| Batched query (common name, 1k+ hits) | < 0.5 s | < 2 s |
| Peak memory | < 100 MB | < 1 GB |
| Unexplained recall misses on corpus | **0** | **0** |

Track **Calu's real downstream cost** alongside `unknown` %: distinct units to review,
distinct obligations, Layer 2 oracle calls, LLM requests, and input tokens per changed
contract (broken down by normal names, common names, and syntactic-form calls like `__call__`).

### 8.2 Verification Strategy (Revised T16)

1. **Snapshot-pair corpus:** Small projects testing *pairs of checkout states* (and
   `A → B → C` sequences, restarts, worktrees) asserting exact `review`,
   `covered_by_obligation`, `excluded`, `unknown`, and `coverage_gaps` — covering every
   edge case in §§4–5 (functors, open interfaces, `Optional`, narrowing guards, `Any → Protocol`,
   re-export swaps, base swaps, `@property`, variadics, Hydra YAML, import-time default args,
   broken TS files).
2. **Independent trace-based recall audit:** Run `calu`'s own test suite under a Python
   `sys.monitoring` test harness recording real caller → callee dispatches. For every
   in-scope dispatch, assert `codalu` produces `review`, `covered_by_obligation` (with a
   valid obligation), `unknown`, or a `coverage_gap` — **zero** `excluded` false negatives
   and **zero** silent misses (evaluated *before* importing any traced facts).
3. **Cold vs. incremental equivalence & fuzzing:** Assert incremental updates produce
   byte-identical query outputs to cold builds; fuzz adapters for zero panics/hangs.

### 8.3 Phased Implementation Plan

- **Phase 0 — Empirical Validation (1–2 days, before freezing `codalu-core`):**
  Measure Layer 1's Python rules (`Optional`-safe D9, `self.x = param`, narrowing guards)
  against `calu`'s existing 50-sample benchmark and trace audit. Report actual `unknown`
  rate by cause, distinct units/obligations, and whether Layer 2 oracle is needed immediately.
- **Phase 1 — Python MVP End-to-End (tracking mode in `calu`):**
  Build `codalu-core`, `codalu-python`, `codalu-text` (qualified strings + Hydra YAML),
  and `codalu-cli` (`serve`). Support batched snapshot queries, snapshot diffs, overlays,
  4-way outcomes, obligations, `callees`, import-time code, on-demand stdlib/dependency
  declaration lookup, and `coverage_gaps`. Run in `calu` tracking mode and compare against
  broad search.
- **Phase 2 — Pointwise Type Oracle (Layer 2) + TypeScript Adapter:**
  Add optional `basedpyright`/`pyrefly` Layer 2 oracle for queries with >N `unknown` sites.
  Build `codalu-typescript` (`oxc_parser` + `oxc_semantic` + `oxc_resolver` + `tsserver`
  Layer 2) and validate structural interfaces, accessors, overloads, JSX, and broken-file
  raw text fallback.
- **Phase 3 — Enforce-Mode Hardening & Data-Driven Expansion:**
  Switch `calu`'s `enforce-commit` / `enforce` to `codalu` after zero-miss corpus + trace
  verification. Only then evaluate whether D34, D40 fact promotion, custom lint fixes, or
  Rust/Kotlin adapters are warranted by real session metrics.

---

## 9. Remaining Decisions for the Owner

1. **Open/weak interfaces (`Callable`, generic `Task.run`, undocumented TS `{ m() }`):**
   Confirm that `codalu` should automatically treat signature-only / open dispatch
   interfaces as propagating to construction/upcast sites of the concrete class (fixing the
   functor & strategy hole), rather than assuming all interfaces have strict behavioral
   contracts.
2. **Layer 2 pointwise type oracle priority:** Confirm promoting D22 (`basedpyright` /
   `pyrefly` / `tsserver` queried pointwise on leftover `unknown` sites) ahead of building
   custom inference rules or a custom annotation linter/autofixer (R20/R21).
3. **Deferring D34 (venv scan) and D40 (production tracer) to Phase 3+:** Confirm starting
   v1 with on-demand declaration reading + small extensible idiom table, and using
   `sys.monitoring` strictly as a recall-verification test harness first.
4. **Constructors under R38:** Confirm that subclass `__init__` / `constructor` methods are
   *not* Liskov-bound to superclass constructors except when called polymorphically through
   `type[Base]` / factory protocols.
5. **Broadening `codalu` slightly to serve `callees(unit)` and import-time code:** Confirm
   giving `calu` one unified multi-language code-intelligence backend instead of keeping
   separate Python-only AST logic alongside `codalu`.
