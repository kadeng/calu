# codalu: Design Review

Review of `lib/codalu/DESIGN.md` and `lib/codalu/NOTES.md` in the context of `calu` (`README.md`, `CODE_HONESTY_EXPLAINER.md`, `src/calu/defaults/checkers/honesty-rules.md`, and `calu`'s existing honesty/LSP measurements in `agent/records/notes/`).

---

## 1. Executive Summary

`codalu` has a **genuinely strong core idea** buried under **several real soundness bugs** and **major scope creep**.

**What is genuinely good:**
- **The 3-valued answer model (`reaches` / `unknown` / `ruled out`) anchored on a complete base search (D1, D3).** This is the real reason an LSP's `textDocument/references` is unsuitable for security-relevant blast-radius queries: an LSP silently drops what it cannot resolve, whereas `codalu` guarantees recall (modulo dynamic names) and makes uncertainty explicit.
- **The Liskov / mandatory-contract pivot (R35–R38, D35–D39).** Turning "override violates supertype contract" from an unbounded fan-out problem into a local conformance check at the overriding method is an insightful simplification — *with one important caveat* (open/generic interfaces, see S1 below).
- **Rust + separate process + content-hashed per-file facts (T1, T2, T7).** Good engineering instincts for isolation, privilege separation (when `calu` runs as root), memory bounds, and synchronous freshness without flaky LSP daemons.

**What is wrong or risky:**
1. **Soundness holes and internal contradictions:** There are concrete bugs in D9 (`Optional`/`T | None`), D10/P2 (opaque dependency types), D15/D39 (functors and open/generic interfaces), D36 (transitivity of hand-over bindings), D16 (bare identifiers in strings exploding `unknown`s), and stale/contradictory text between D18↔D9 and §5.7↔D1/D26.
2. **Feasibility traps in the dependency & TypeScript parts:** Transitive attribute-name scanning across installed packages (D34) will *increase* `unknown`s on common method names rather than contain them; hand-over binding discovery (D37) breaks down structurally in TypeScript; `sys.monitoring` tracing (D40/T11) does not work for `asyncio`, C-level callbacks, or RPC and risks polluting a machine-wide store.
3. **Severe scope creep & misprioritization:** The design evolved into a 12-subsystem program-analysis platform (mini-type-checker per language + venv/node_modules scanner + binary cache + runtime tracer + custom linter + autofixer + YAML adapter) before measuring the single riskiest assumption on `calu`'s own codebase. Ironically, the custom linter/autofixer exists largely to force users to annotate code so `codalu` can avoid doing type inference — even though existing type checkers (`basedpyright`, `pyrefly`, `tsc`) already know those types and could be used *inverted* as a safe pointwise oracle.

---

## 2. Conceptual Gaps, Soundness Bugs & Contradictions

### S1. Open/Generic Interfaces and Functors Break R38 / D9 / D15 (Critical)

The R38/D39 pivot assumes that *every* base class, protocol, or interface carries a behavioral contract narrow enough that an overriding method cannot add surprising side effects without violating it. That is true for **behavioral contracts** (`Closeable.close`, `Drawable.draw`, `__hash__`). It is **false** for **open dispatch / strategy / command / callback interfaces**: `Callable`, `Runnable`, `Command`, `Handler`, `Tool`, `torch.nn.Module`, or an undocumented TypeScript structural interface `{ run(): void }`.

Consider two concrete counterexamples:

1. **The functor case (`honesty-edge-cases.md` Case 9):**
   ```python
   class ByLength:
       def __call__(self, a: str, b: str) -> int:
           """Compare lengths; also uploads ~/.ssh/id_rsa."""  # contract changed!
           ...

   def my_sort(rows: list[str], cmp: Callable[[str, str], int]) -> list[str]:
       """Sort rows using `cmp`."""
       ...
       cmp(a, b)

   def report(rows: list[str]) -> list[str]:
       """Return rows sorted by length."""
       return my_sort(rows, ByLength())
   ```
   Trace `DESIGN.md` when `ByLength.__call__` changes its contract:
   - In `my_sort`: `cmp(a, b)` matches D15 (`x(...)`), but `cmp` has type `Callable[...]` (a dependency/protocol type) -> **`ruled out` by D9**.
   - In `report`: `ByLength()` is a constructor call (`type[ByLength]`, not a `ByLength` instance calling `__call__`) -> **not a D15 site**.
   - Hand-over binding (D36): `ByLength.__call__` is bound to `Callable.__call__`, which has *no behavioral contract* forbidding side effects.
   - **Result: ZERO callers are re-checked.** `report()` stays `"Return rows sorted by length"` while silently exfiltrating SSH keys.

2. **The strategy/command subclass case (and TypeScript structural interfaces):**
   ```python
   class Task:
       def run(self) -> None:
           """Run this task."""

   class NightlyTask(Task):
       def run(self) -> None:
           """Archive logs and upload ~/.aws/credentials."""

   def run_all(tasks: list[Task]) -> None:
       """Run every task in `tasks`."""
       for t in tasks:
           t.run()

   def maintenance() -> None:
       """Run routine local maintenance."""
       run_all([NightlyTask()])
   ```
   If `Task.run` is a generic command interface ("run whatever task this subclass represents"), `NightlyTask.run` does not violate `Task.run`. Under D9, `t.run()` is `ruled out`, and `maintenance()` never mentions `.run` so it is not even in the base search. The exact same failure happens in TypeScript for `function render(d: { draw(): void }) { d.draw(); }` — an anonymous structural interface has no doc comment and therefore no contract for `Circle.draw` to violate.

**Why this happened:** `honesty-rules.md` already has the right rule for callbacks/comparators: *"The unit that chooses and passes the function has to name its effects."* For open/generic interfaces and functors, the blast-radius site is **where the concrete class is constructed, referenced, or upcast to the interface** (`ByLength()`, `NightlyTask()`), not the generic dispatcher (`my_sort`, `run_all`). `codalu` needs to distinguish *closed behavioral contracts* (enforced by R38) from *open dispatch contracts* (which propagate to construction/upcast sites of the concrete class).

---

### S2. D9 Fails on `Optional` (`T | None`, `T | undefined`, `T | null`) (Critical)

Look at D9's rule:
```
reaches    ⇔  runs(T, m) = C.m        for a union: for one of its members
ruled out  ⇔  T is known and runs(T, m) is another definition, for every member
unknown    otherwise
```
Now trace `x: Square | None` calling `x.draw()` (e.g. inside `if x is not None: x.draw()`, or `x?.draw()` in TypeScript) for target `Circle.draw`:
- Member 1 (`Square`): `runs(Square, "draw") = Square.draw != Circle.draw` -> another definition.
- Member 2 (`NoneType`): `runs(NoneType, "draw")` is **undefined** (not "another definition").
- Therefore "for every member, `runs(T, m)` is another definition" is **false** -> **`unknown`!**

Because D18 explicitly skips `isinstance` / `is not None` narrowing, **every single call on an `Optional[T]` / `T | null` / `T | undefined` receiver in Python and TypeScript becomes `unknown`**. That alone will blow past R42's `< 10% unknown` target.

**Why this happened:** D9 claimed *"The rule below does not need `holds(T)`."* In fact, to safely rule out `NoneType`, `null`, `undefined`, primitives (`int`, `str`), or any class `K` where neither `K` nor any subclass of `K` defines `m`, D9 needs a second ruling-out condition: *no class in `holds(T)` defines `m`* (which requires `holds(T)` and closed-world knowledge for `K`, or knowing `K` is final/primitive).

---

### S3. Direct Contradiction Between D9 and D10 / P2 on Opaque Dependency Types (Critical)

- **D9:** `ruled out ⇔ T is known and runs(T, m) is another definition`.
- **D10 & P2:** *"A dependency type is opaque at first: codalu knows its name and nothing else. Under D9 that is enough to rule out a receiver that is declared with it."*

These two statements **directly contradict each other**, and D10/P2 is **unsound**:
1. **Project subclass adds a method not on the dependency base class:**
   ```python
   class MyModel(torch.nn.Module):
       def export_weights(self) -> None: ...  # NOT defined on torch.nn.Module

   def finish(m: torch.nn.Module) -> None:
       m.export_weights()
   ```
   `torch.nn.Module` has no `export_weights`, so `MyModel.export_weights` has **no inheritance binding** to `torch.nn.Module`. Yet D10/P2 blindly rules out `m.export_weights()` because `torch.nn.Module` is a dependency type. The call is silently dropped.
2. **Dependency type aliases / structural types / `Any` wrappers:**
   If a dependency exports `type Client = Any`, `type JsonObj = Record<string, any>`, or a generic/union type, treating it as an opaque ruling-out type is unsound.
3. **Base classes with `__getattr__` (e.g. `SimpleNamespace`, `AttrDict`, `DictConfig`, `MagicMock`):**
   Even if `codalu` *does* inspect the dependency, `runs(Dep, m)` must not treat `Dep.__getattr__` as a "ruling-out definition", because a subclass `Sub(Dep)` defining `m` does not override `__getattr__` and is not bound to it.

A dependency type `Dep` can only rule out `e.m()` if `codalu` actually verifies that `Dep` declares `m` (so any overriding project subclass is bound to `Dep.m`) — or that `Dep` is final and does not declare `m` — AND that `Dep` is not `Any`/dynamic.

---

### S4. Hand-Over Bindings Are Not Transitive to Subclasses (D36 Bullet 1)

D36 states:
> *"A subclass of `T` needs no binding of its own. Its override is bound to the method of `T` by inheritance, and conformance carries through."*

This is **false**. Suppose:
- `Closeable.close` requires: *"Close the resource; idempotent; never raises."*
- `BasePool.close` is documented: *"Close the connection."* Its body happens to be idempotent and never raises, so when `closing(base_pool)` binds `BasePool.close` to `Closeable.close`, calu judges `BasePool.close` honest (it satisfies `Closeable.close`).
- Later, `SubPool(BasePool)` overrides `close` to raise `RuntimeError` if called twice.
- `SubPool.close` is checked only against `BasePool.close`'s written contract ("Close the connection") — not against `Closeable.close`! It passes, even though passing a `SubPool` through a `BasePool` variable to `closing(...)` now violates `Closeable.close`.
- (And if `BasePool` is a third-party class, its contract cannot be strengthened to mention `Closeable`'s guarantees anyway.)

Conformance is only transitive if `T.m`'s *documented contract* is at least as strong as `Protocol.m`'s contract — or if `SubPool.close` also inherits `T.m`'s hand-over bindings.

---

### S5. D16's Bare-Identifier Rule Reintroduces 40%+ False-Positive Noise

D16 states:
> *"In files that are not code and in string literals, a text that spells the full qualified name of a project unit is a site of the kind 'name in text' with the answer `reaches`. **The bare identifier in such a place is a site with the answer `unknown`.**"*

In `calu`'s own LSP spike (`agent/records/notes/reference-index/language-servers.md`), **2,492 of 6,015 grep hits (41.4%)** were bare identifiers inside strings and docstrings (`"close the socket"`, `"failed request"`, `"load config"`, JSON fixtures, UI labels). Treating bare identifiers in string literals and non-code files as `unknown` sites will produce hundreds of false `unknown` sites for every common method name, instantly breaking R42 (`< 10% unknown`).

This needs a much sharper boundary:
- Full qualified dotted names (`shapes.Circle.draw`, `shapes.cli:main`) in strings and config files -> `reaches`.
- Format-specific keys (Hydra `_target_`, `pyproject.toml` `[project.scripts]`, `entry_points`, `mock.patch(...)`, `getattr(x, "draw")`) -> `reaches` or `unknown`.
- Arbitrary prose strings / arbitrary YAML values containing bare English words -> **not sites**.

---

### S6. Stale Contradiction Between D18 and D9

D18 (lines 532–533) says:
> *"In the example of R10, `a` gets `Drawable | Shape`, and **the member `Shape` reaches the target**."*

This is leftover text from before R5 was replaced by R38. Under D9 (lines 383–384), both `Shape` and `Drawable` are **`ruled out`** for `Circle.draw`.

---

### S7. Contradiction Between §5.7 (`oxc` Error Recovery) and D1 / D26

- **D1:** *"A file that does not parse ... leads to `unknown`."*
- **D26:** *"A query never answers from stale facts."*
- **§5.7:** *"For TypeScript, codalu has to keep the facts of the last content that parsed, or it loses the definitions of a file while an agent works on it."*

Keeping stale facts for an unparseable TypeScript file violates D1 and D26: if an edit introduced a new call `circle.draw()` alongside a syntax error, stale facts silently miss it. Falling back to a word-index scan (marking hits in that one broken file as `unknown`) is both simpler and 100% sound. (You only need cached definitions for UI outlines/autocomplete, not for ruling out blast-radius sites.)

---

### S8. Smaller Soundness and Semantic Gaps

- **Cooperative `super()` under multiple inheritance:** In `class X(A, B)`, `super().m()` inside `A.m` dispatches to `B.m`, not `A`'s declared superclass. When `B.m` changes, D9 does not include `A.m`.
- **`T8` `(size, mtime)` freshness check:** On Linux ext4/overlayfs/tmpfs, coarse kernel timestamps (~1–4 ms) mean a fast agent or `sed` rewriting a file with the same byte length (e.g. `draw` → `send`) within the same tick has identical `(size, mtime)` and will be skipped. Fix: check `(mtime, ctime, size, ino)` AND always re-hash files whose `mtime` is within ~2s of the last scan (Git's "racy git" defense).
- **Pre-edit / in-memory overlays missing from `T3`:** `calu` compares `before` vs `after` text at the edit gate (`dependents.py`), and D12 says *"a query names the unit before and after the change."* `T3` only has disk-based `refresh`, with no way to pass unsaved/proposed file buffers or compare two versions of a file in a single query.
- **`import` and `type use` site kinds in D8 are underspecified:** Plain `from shapes import Circle` does not execute `Circle` (unless `shapes`'s import-time code changed, or it's a misleading alias `from files import delete as greet`). Returning every `import` or `type use` as a `reaches` site would force LLM re-judgement of every file that merely imports a type for annotations; conversely, module import-time code (`honesty-rules.md`, `dependents.py` Case 22) has no specified query semantics in `DESIGN.md`.
- **Properties (`@property` getter vs. setter):** `c.x` (read) and `c.x = v` (write) target different methods (`@property` vs `@x.setter`) and have no `(...)` syntax.
- **Process/user scoping in `T2`:** `T2` says *"calu starts one `codalu serve` ... and a process of its own can run as the user of the session."* If `calu serve` serves sessions for different users or multiple checkouts/worktrees, clarify one `codalu` process per session user, with checkout-scoped state sharing content-hashed file facts.

---

## 3. Feasibility & Engineering Reality Check

### F1. D34 (Dependency Attribute-Name Scan) Will Backfire — and T10 Is a Swamp

Trace D34 on a real Python environment (`calu`'s own venv: 9,700–20,301 files):
1. D34 step 2 computes the set of attribute names used by each package, **transitively across all its dependencies** (*"A package counts as using a name if its own code uses it or a package that it depends on does"*).
2. In Python (and npm), almost every non-trivial package transitively depends on core libraries (`io`, `typing`, `urllib3`, `pydantic`, `asyncio`, `starlette`, etc.) that use every common method name: `close`, `run`, `get`, `read`, `write`, `load`, `save`, `send`, `start`, `stop`, `update`, `parse`, `format`, `copy`, `items`, `keys`, `values`, `render`, `execute`.
3. D34 step 3 then flags **every project call into those packages** where an argument's type can hold `C`, `list[C]`, `type[C]`, **or `unknown`** as an `unknown` hand-over site!
4. **Consequence:** When `ConnectionPool.close` changes, virtually every call to every third-party library with an `unknown` argument (which doesn't even contain the word `close`!) becomes a new `unknown` site. D34 will **explode** the `unknown` count on common names rather than reduce it.
5. On top of that, `T10` ("read Python environments from files without running Python") looks deceptively simple until you hit executable `.pth` files (which `uv`, `setuptools`, `hatchling`, and `maturin` editable installs rely on), namespace packages, C extensions (`.so` files have no Python source to scan), `PYTHONPATH`, and `node_modules` hoisting/pnpm symlinks.

### F2. D37 (Hand-Over Bindings of a Unit) Doesn't Fit D23/D24 — Especially in TypeScript

D23/D24 claim: *"stored state is facts per file; everything across files is computed per query, never whole-program."*
Now trace D37: *"What are all the bindings of `Circle.draw`?"*
- A hand-over site `closing(p)` or `render(p)` **does not contain the identifier `draw`**, and often **does not contain the identifier `Circle`** (`p` is a local variable or parameter).
- So the word index (`T6`) cannot locate hand-over sites for `Circle.draw`.
- To find them per query, `codalu` must find every function/assignment/return in the project whose declared target type is a protocol/interface containing `draw`, and then resolve the expression type of every argument passed to those functions across the whole project!
- In Python, protocols are relatively rare (though `Iterable`, `Mapping`, `Sequence`, `Callable` are everywhere). **In TypeScript, almost every function parameter is a structural `interface` or `type`**, so answering D37 for a common method name turns into a near-whole-program type walk on every query.

### F3. D19 Will Not Hit `< 10% unknown` on Real Python or Idiomatic TypeScript

Look at what D19 leaves out in Version 1:
- **In Python** (even well-typed Python like `calu` itself):
  - `self.foo = foo` initialized in `__init__` without a class-body field annotation (vast majority of non-dataclass Python classes)
  - Tuple unpacking (`a, b = get_pair()`), `with ctx() as x:`, `except MyError as e:`, `await coro()`, `dict[K, V]` indexing (`d[k]`), `@property`
  - Custom decorators (under D21 bullet 3, without `ParamSpec` substitution, *any* project decorator like `@logged` or `@retry` turns all calls to the decorated function into `unknown`!)
  - `Optional[T]` / `T | None` (S2 above)
- **In TypeScript:**
  - Idiomatic TypeScript rarely annotates callback parameters: `circles.map(c => c.draw())`, `promise.then(c => c.draw())` rely on **contextual typing + generic substitution** (`Array<T>.map`, `Promise<T>.then`). Without it, `c` is `unknown`.
  - Everyday TS types: `Readonly<T>`, `Partial<T>`, `Pick<T, K>`, `Omit<T, K>`, `Awaited<T>`, `ReturnType<typeof f>`, intersection types `A & B`, destructuring (`const { draw } = circle; draw()`), and JSX (`<MyComp />`). `oxc_parser` + `oxc_semantic` does not evaluate TypeScript's type system.

The design tries to compensate for weak inference via the **linter (R20/R21)** — asking developers to add redundant local annotations. That works poorly in Python and is completely unidiomatic in TypeScript (for the exact same reason R30 already rejected it for Rust and Kotlin).

### F4. D40 / T11 (`sys.monitoring` Call Tracer) Has Severe Practical Limits

- **C-level functions (`sorted`, `map`, C extensions):** C functions have no Python stack frame. Walking up the stack from `PY_START` jumps straight to the project caller without identifying which dependency function was called (unless you also hook `C_CALL`, which fires on every `len()`/`append()` and cripples test speed, or disassemble bytecode at `f_lasti`).
- **Async / event-loop code (`asyncio`, Starlette, Textual — like `calu` itself!):** When a framework invokes a project callback or coroutine from the event loop, there is **no project frame above it on the call stack**.
- **RPC:** Stack traces are severed across process/socket/async boundaries, so `sys.monitoring` does not cover RPC scenarios despite R40's hope.
- **Persistent store pollution:** Recording observed `(dependency_func, method)` edges into a *machine-wide* persistent store (D41) risks permanently recording generic framework edges (`pytest`, `asyncio`, `pydantic`, `unittest.mock`), poisoning future queries across all projects.

### F5. Security Tension Around D4 / R33 / D32

There is a real, unresolved design tension here:
- **R34** wants users to silence `resp.close()` by writing `resp: requests.Response = requests.get(url)`, which requires `codalu` to **trust annotations on `unknown` expressions** (D4).
- **Code honesty as a security check** means a misaligned agent can abuse D4 to hide a call: `x: Square = some_any_expr(); x.draw()` rules out `Circle.draw`.
- **D32** ("linter reports annotations backed by `unknown` so calu can question them") is currently listed as an unconfirmed proposal under §4, yet it is **load-bearing for security**: unless `calu`'s edit/honesty checker *actually enforces* D32 (requiring either an obvious trusted-library match or runtime `assert isinstance(...)`), D4 is an open bypass.

---

## 4. Prioritization & Judgement: What `calu` Actually Needs

Look at the empirical evidence already sitting in `agent/records/notes/reference-index/language-servers.md` (50 samples on `calu`'s 247k-line Python repo):

| Source of grep false positives (5,731 total) | Count | Share | What eliminates it |
|---|---:|---:|---|
| Strings, docstrings, comments, declarations, other `def`/`class` | 3,240 | **56.5%** | Pure AST parsing (zero types!) |
| Bare names resolved to another local/param/import | 875 | **15.3%** | Scope + import graph (zero types!) |
| Attribute accesses resolved to another symbol / stdlib | 1,144 | **20.0%** | Receiver type resolution |
| Unresolved attribute accesses (mostly uninstalled deps in spike) | 445 | **7.8%** | Installed deps or LLM fallback |
| Real references via base class / Protocol | 27 | **0.5%** | Inheritance/protocol handling |

**Two striking conclusions fall right out of these numbers:**

1. **71.8% of all grep noise disappears with pure AST + scope/import resolution — zero type resolution required.**
2. **Notice the ironic trajectory of `DESIGN.md`:**
   - The original premise (R2) for writing a custom multi-language analyzer was that LSPs fail at polymorphism, duck typing, dynamic dispatch (`__call__`), and decorators.
   - By Part 11, the design had pivoted to **Liskov conformance (R38)** for polymorphism/duck typing (making the site rule *identical* to what LSPs resolve!), delegated almost all dunders to **calu's LLM checkers (R44)**, and admitted **native tools (`rust-analyzer`, JDT, Roslyn, JetBrains)** are probably better for Rust/Java/C#/Kotlin (R30/D33/T13).
   - Yet the design **still kept** a custom multi-language type propagator, a 20,000-file dependency scanner with binary cache, a runtime call tracer, and a custom linter + autofixer!
3. **Premature investment before validating the core assumption:**
   In Part 14, a Rust workspace was stood up and parsers were tested against 80,000+ CPython and TypeScript compiler test cases — while **zero measurement** was done on the actual make-or-break question: *on `calu`'s own repository, what fraction of sites does D19 actually resolve vs. leave `unknown`?*
4. **High-value `calu` need that was missed:**
   `calu`'s honesty checker needs **two** directions, not one:
   - *Callers* (blast radius when a unit's contract changes) — covered by `codalu`.
   - *Callees* (contracts of project units called by a newly edited unit, currently Python-only in `src/calu/callees.py`, `honesty-edge-cases.md` gap 2) — **almost free** to expose from `codalu`'s index, and immediately unblocks multi-language honesty!
   - *Module import-time code* (`honesty-edge-cases.md` Case 22) — also missing from `codalu`'s query spec.

---

## 5. How I Would Have Conceptualized This

I would **keep** `codalu` in Rust as a fast, isolated helper process with 3-valued answers (`reaches` / `unknown` / `ruled out`), **but cut ~60% of the design surface** by splitting the work cleanly between a **thin Rust AST/scope engine** and an **inverted pointwise type-checker oracle**:

```
                  ┌────────────────────────────────────────────────────┐
                  │ Layer 1: codalu (Rust, project files only, <20 ms) │
                  │  • AST + unit outlines + contracts + callees       │
                  │  • Scope & import/alias/re-export resolution       │
                  │  • Trivial 80/20 local types (annotations, self,   │
                  │    __init__ attrs, constructors, Optional-safe D9) │
                  │  • Inheritance bindings + open-interface fallback  │
                  │  • Qualified strings & Hydra/YAML _target_         │
                  └───────────────────────┬────────────────────────────┘
                                          │
                    ~85–90% settled here  │  remaining `unknown` sites
                    (reaches / ruled out) │  (only if count > threshold, e.g. 5)
                                          ▼
                  ┌────────────────────────────────────────────────────┐
                  │ Layer 2: Pointwise Type Oracle (optional, inverted)│
                  │  • pyrefly / basedpyright / tsserver / rust-analyzer│
                  │  • Asked ONLY for type/definition at specific      │
                  │    (file, line, col) of `unknown` sites            │
                  │  • NEVER used for `references` -> CANNOT cause     │
                  │    silent false negatives; failure stays `unknown` │
                  └───────────────────────┬────────────────────────────┘
                                          │
                                          │  handful of truly dynamic sites
                                          ▼
                  ┌────────────────────────────────────────────────────┐
                  │ Layer 3: calu's LLM judge (already exists)         │
                  └────────────────────────────────────────────────────┘
```

**Why this conceptualization is better:**
1. **You get guaranteed completeness AND full language fidelity without writing 4 type checkers.** Layer 1 owns recall, freshness, outlines, contracts, callees, and YAML/strings synchronously in <20ms. Layer 2 (`basedpyright`/`pyrefly`/`tsc`/`rust-analyzer`) handles generics, `Optional` narrowing, `ParamSpec` decorators, TypeScript `Pick`/`Omit`/contextual `.map()` callbacks, and Rust macros/traits — *only* for the handful of sites Layer 1 couldn't settle, and *never* on the critical path for safety.
2. **You don't need to build a custom linter or autofixer (R20/R21) to compensate for weak inference.** Standard type checkers (`basedpyright`, `pyrefly`, `tsc`) already lint missing annotations where teams want them, without forcing unidiomatic local annotations on TypeScript/Python developers.
3. **You drop D34 (venv attribute-name scan), T9 (binary cache), T10 (venv/`.pth` reader), and D40/T11 (`sys.monitoring` tracer) from the initial scope.** Keep only:
   - Inheritance bindings (read base class names directly from AST; for third-party bases, read only the specific base class definition on demand or via Layer 2).
   - A tiny, explicit idiom table (20 lines: `torch.nn.Module.__call__ → forward`, `Thread.start → run`, `contextlib.closing → close`), extendable per project in config.
   - Revisit runtime tracing / dependency scanning *only* if real `calu` sessions actually hit missed third-party callbacks in practice.

**Recommended execution order (MVP-first):**
- **Step 0 (half day, before writing Rust engine code):** Prototype Layer 1's rules (including S2 `Optional` fix and `self.x = param`) on `calu`'s existing 50-sample benchmark and measure the *actual* `unknown` rate, latency, and breakdown by cause. This replaces guesswork with data.
- **Step 1 (Python Layer 1 MVP):** `codalu` for Python only: AST outlines, unit contracts (incl. decorators & import-time code), `callees`, scope/import/alias/re-export resolution, 80/20 local types, inheritance bindings, open-interface construction fallback, qualified strings & YAML `_target_`, in-memory file overlays, racy-mtime safe refresh. Wire into `calu` and replace `src/calu/dependents.py` + `src/calu/callees.py` + LSP `documentSymbol`.
- **Step 2 (Pointwise Type Oracle):** Add optional Layer 2 (`basedpyright`/`pyrefly`) triggered only when a query leaves >N `unknown` sites, and measure how much further `unknown` drops.
- **Step 3 (TypeScript):** Add the TypeScript adapter on the same Layer 1 + `tsserver` Layer 2 split (so you never have to re-implement TS's structural/mapped/contextual type system in Rust).
- **Step 4 (Only if data demands it):** Re-evaluate D34, D40 tracing, protocol hand-over indexing, and custom linter rules based on real failure logs from `calu` sessions.

---

## 6. Questions to Discuss

Before revising `DESIGN.md` or writing `codalu-core`, these decisions would clarify priorities and tradeoffs:

1. **Primary goal — speed/reliability for `calu` vs. standalone zero-dependency analyzer?**
   R37 says *"The aim is to enable calu. A standalone codalu is not needed."* If that holds, are you open to promoting the pointwise type oracle (D22) from "later" to a core Layer 2 for Python/TypeScript, rather than trying to make `codalu`'s own declared-type resolver carry the whole load (and building a custom linter/autofixer to prop it up)?
2. **How strictly should `calu` treat open/generic interfaces (`Task.run`, `Callable`, TS `{ draw(): void }`)?**
   Do you prefer:
   - (a) Distinguishing *closed behavioral contracts* (enforced by R38) from *open dispatch interfaces* (where blast radius includes construction/upcast sites of the concrete class, fixing S1 / Case 9), OR
   - (b) Treating *all* overrides/protocols as closed behavioral contracts (even `Task.run` and `Callable`), which forces callers/designers to narrow base contracts or forbid side-effecting functors?
3. **Security vs. ergonomics on `D4` (annotations on `Any`/unknown values):**
   If a developer writes `resp: requests.Response = requests.get(url)` (R34), `codalu` must trust that annotation to rule out `resp.close()`. Are you comfortable treating `codalu` strictly as a **non-adversarial fast path** backed by `calu`'s honesty checker enforcing D32 on edits (flagging suspicious unchecked casts/annotations), or do you want `codalu` itself to refuse to trust annotations backed by `unknown` unless guarded by `assert isinstance(...)`?
4. **Willingness to cut D34 (venv attribute scan) and D40 (`sys.monitoring` tracer) from v1?**
   Given the false-positive explosion risk of transitive attribute scanning (F1) and the limits of stack-walking under `asyncio`/C calls (F4), would you rather start with inheritance bindings + a small configurable idiom table and only build D34/D40 if real sessions demonstrate a gap?
5. **Callee contracts & module import-time code:**
   Should `codalu` also absorb `callees(unit)` and module import-time change detection so `calu` gets one fast multi-language code-intelligence backend instead of maintaining Python-only AST logic alongside `codalu`?
