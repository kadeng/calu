# Codalu work plan

Codalu finds the unchanged code that might rely on a changed function, method, or class so
Calu can re-check only what's affected. Right now you can run Codalu offline and compare it
against Calu's existing reference search. **Calu stays on its existing search for
enforcement** until Python has zero unexplained misses on both the corpus and Calu's full
test-suite trace.

See [DESIGN_FINAL.md](DESIGN_FINAL.md) for the spec and [REQUIREMENTS.md](REQUIREMENTS.md)
for the numbered requirements.

**Open work remaining:**
1. Stage 4 follow-ons: negative-only package scan, trace-to-facts, persistent cache, and
   measured evaluation of `probe_type` / `suggest_none_returns`.

## Architectural direction

1. **Python first (core validated).** We focused on making Python sound, fast,
   refactored, and verified on Calu's tests and git history before expanding TypeScript,
   Rust, and PyO3. With Python validated, the TypeScript/Rust/PyO3 wave below is also
   in place; the remaining Python milestone is wiring `track` mode into Calu.
2. **Simplify the core.** Simplicity is an explicit goal alongside soundness and speed.
   Strip out speculative or overbuilt machinery instead of layering more special cases on
   top of [resolve.rs](crates/codalu-core/src/resolve.rs).
3. **Structural protocol matching + LLM oracle (R36).** Instead of chasing every indirect
   dataflow pattern in Python, Codalu matches classes structurally against named `Protocol`s
   (method names + relaxed call signatures, ignoring return-type variance), surfaces new
   matches for a one-time LLM oracle verdict in Calu, accepts `declared_bindings` /
   `excluded_bindings` plus inline comment syntax, and emits `protocol_unmatch` when a
   class stops matching a protocol. Anonymous `Callable` stays handled by direct references
   and selectors.
4. **Every `unknown` goes to an LLM.** Remove the `unknown` + `review: false` split. Calu
   can bulk-prefilter batches of `unknown` sites with a few lines of surrounding context
   per site before running full honesty reviews.
5. **Callable classes (`__call__`) are Operations — selector-first.** A function accepting
   an anonymous callable documents that it invokes whatever callable it was given; the
   place that instantiates, passes, returns, or references `C` is responsible for honesty.
   Querying `C.__call__` reports selectors (construction, typed pass/return/store, class
   references, callable decorators `@C`, metaclasses) plus calls on receivers typed as `C`,
   a subclass, or a bound named `Protocol` (including typed imported globals) — never a
   repo-wide scan of every untyped `f(...)` call. This also lets us drop the brittle
   builtin/stdlib call whitelist in `calls.rs` that only existed to survive full-repo
   `__call__` scans.

---

## Work in order

### 1. Simplify `codalu-core` and replace indirect hand-over chasing

**Immediate removals (done):**

- [x] Remove `via_declaration` (`unknown` + `review: false`), `View.unresolved`, and
  `View::uncertain_inputs` across [resolve.rs](crates/codalu-core/src/resolve.rs) and
  [service.rs](crates/codalu-cli/src/service.rs). Every `unknown` now goes to an LLM.
- [x] Remove the repo-wide `__call__` scan, `Callable` as a protocol role, and the
  hardcoded ~110-name `calls::standard()` / `standard_call()` whitelist in
  [calls.rs](crates/codalu-core/src/resolve/calls.rs) and
  [resolve.rs](crates/codalu-core/src/resolve.rs).
- [x] Remove the backwards `packages` positive-transfer path, the `scan` and `attributes`
  RPC commands, and `Worker.scan_package` from
  [resolve.rs](crates/codalu-core/src/resolve.rs),
  [protocol.rs](crates/codalu-cli/src/protocol.rs),
  [service.rs](crates/codalu-cli/src/service.rs), and [codalu.py](python/codalu.py).
- [x] Remove premature Stage 2/4 experiments: deleted `python/codalu_tools.py`,
  `Impact.type_hints`, and `Impact.observations` from the RPC schema/worker while keeping
  `observations()`, `compare_observations()`, and `missing_edges()` in
  [codalu.py](python/codalu.py).
- [x] Remove `SiteKind::Store` and trim [transfers.rs](crates/codalu-core/src/resolve/transfers.rs):
  dropped container-mutator chasing (`append`/`add`/`push`/`insert`/`extend`/`set`) and
  kept direct typed hand-overs with per-file `QueryCache` memoization and per-file
  caching for incremental refreshes.

**Core refactor & new protocol model (done):**

- [x] **Refactor [resolve.rs](crates/codalu-core/src/resolve.rs):**
  - Split `View::impact()` into `ImpactPlan`, `plan_impact()`, `impact_file()`,
    `classify_site()`, and `classify_member_site()`, parallelized per file with Rayon.
  - Added per-query `QueryCache` memoization in [types.rs](crates/codalu-core/src/resolve/types.rs)
    and zero-copy `Cow<'_, [String]>` `View::ancestors()`.
- [x] **Implement structural protocol matching + oracle protocol ([protocols.rs](crates/codalu-core/src/resolve/protocols.rs)):**
  - Pre-indexes concrete classes by required method names and class/instance attributes
    (PEP 544: `self.<attr>` / dataclass fields satisfy `@property` requirements on a
    `Protocol`) and checks relaxed call signatures (`CallShape::matches_protocol`,
    ignoring return-type variance).
  - Accepts `declared_bindings` and `excluded_bindings` on `open`/`view`, plus inline
    `# codalu: implements Proto1, Proto2` comments.
  - Emits `protocol_matches` and `protocol_unmatches` in `changes(old, new)`, and
    includes pending `protocol_matches` in `impact` and `bindings`.

### 2. Fix remaining Python soundness bugs (done)

- [x] Subscripted generic construction (`ChangeQueue[str](...)` → `ChangeQueue.__init__`),
  keeping indexed callback tables separate.
- [x] **`None`-only evidence, `global`/`nonlocal`, and `except ImportError`:**
  - `None`-only receiver evidence stays `unknown` (`null-only receiver evidence`) while
    `Square | None` still rules out `Circle`.
  - `instance_only` no longer drops `None`-only fallback constructor bindings.
  - [extract.rs](crates/codalu-python/src/extract.rs) honors `global` and `nonlocal`
    declarations across lexical scopes.
- [x] **Override & builtin-subclass exclusions:**
  - `bound_method()` checks project subclasses of builtins (`dict`/`list`/`set`/`str`)
    that override or shadow the attribute before ruling out a call.
  - Fixed `#2` conditional overrides called through a base class (`matches_target` in
    `dispatch`, `super_dispatch`, and `plan_impact`).
- [x] **Callable decorators, metaclasses, class-as-value constructors, and PEP 562:**
  - Tracked `@Cached` callable decorators and `metaclass=Meta` for `__call__`.
  - Tracked `self.cls()` on `self.cls: type[Log]` (`value_binding`), higher-order class
    values (`map(Point, rows)`, `partial(Point, 5)`, `field(default_factory=Point)`,
    `defaultdict(Point)`) without flagging `Point.helper()`, and imported generic class
    aliases (`StrQueue = ChangeQueue[str]`).
  - Added PEP 562 module-level `__getattr__` support for lazy package exports
    (including packages with `if TYPE_CHECKING:` re-exports).

### 3. Fix Python performance & operational blockers (done — all R42 targets met)

Measured on Calu (496 Python files, 11,511 units, ~95 MB peak RSS):
cold open **417–466 ms** (<1 s), single-file body edits **1.4–9.9 ms** (<10 ms),
ordinary queries **0.5–6.0 ms** (<20 ms), `Console.__call__` **179.5 ms / 6 owners**
(<500 ms; down from 9.36 s / 4,284 owners).

- [x] **Reworked `__call__` as selector-first Operations** with resolved-type file
  filtering (`relevant_files_for_types`) and imported typed global resolution.
- [x] **Fixed one-file update latency (down from ~433 ms to 1.4–9.9 ms):**
  - Decoupled static link/dependency gaps from the global `links_complete` kill-switch
    in [service.rs](crates/codalu-cli/src/service.rs).
  - Rebuilt `View::refresh` around per-file transfer caches and `visible_types_equal`
    so function-body edits (new locals, new calls shifting site indices, moved budget
    gaps) reuse lookup tables and update transfer witnesses in place.
- [x] **Fixed on-demand Python dependency loading ([dependencies.rs](crates/codalu-cli/src/service/dependencies.rs)):**
  - Replaced greedy 2,048-file transitive BFS with symbol-driven on-demand loading and
    exempted Python stdlib modules from missing-dependency gap storms.
  - Opening Calu with `.venv/lib/python3.14/site-packages` dropped from 22.7 s / 2,544
    files / 2,306 gaps to 5.2 s / 719 files / 22 gaps (0 budget exhaustion, 2 missing
    non-installed test-helper imports).

### 4. Validate on Calu (Stage 2) & integrate in `track` mode

- [x] **Fix & expand runtime trace recall ([check_trace.py](tools/check_trace.py)):**
  - Separated PEP 649 compiler-generated `__annotate__` frames on Python 3.14 from
    user-written `def __annotate__` via AST check in [codalu.py](python/codalu.py);
    aligned class-body frames, nested comprehension/async-for calls, and `#2` property
    setters.
  - Expanded `tools/check_trace.py --expanded` from 9 to 21 Calu unit test suites:
    **269 pytest tests, 964 observed calls to 257 targets, 0 unexplained misses**
    (`reaches: 912, unknown: 23, covered: 4, convention: 25`).
- [x] **Audit real historical edits ([compare_history.py](tools/compare_history.py)):**
  - Replayed all 36 commits from `6b385ef3` with **0 snapshot/gap/impact discrepancies**
    across overlay, disk refresh, and cold open (cold p50 353 ms, impact p50 1.2 ms /
    p95 48.9 ms, single-file commit 10.3 ms overlay / 0.7 ms impact). Audited sample
    unmatched and excluded word hits — all were genuine non-call noise (imports, string
    literals, other classes' methods, local variables).
- [ ] **Wire Codalu into Calu in `track` mode** (see [CALU_TODO.md](CALU_TODO.md) for the
  high-level "what and why" notes; held until the active Calu fork merges into `main`).

### 5. TypeScript, Rust & PyO3 improvements

With Python validated on Calu, the next wave of non-Python support and the implicit
duck-typing scan are in place:

- [x] **TypeScript ([codalu-typescript](crates/codalu-typescript)):**
  - `tsconfig.json` `paths` and `baseUrl` resolution inside the isolated snapshot filesystem
    (JSONC comments, trailing commas, overlay invalidation on `tsconfig.json` edits, and
    gap-reporting fallback to plain relative resolution on malformed configs).
  - Structural object-type aliases (`type Drawable = { ... }`), intersection types
    (`type Colored = Drawable & { ... }`), non-generic type alias expansion
    (`type Shape = Circle | Square`), `TSPropertySignature` (both function-typed methods
    and value properties satisfied by class fields or getters), optional member markers
    (`label?: string`), and inline `// codalu: implements Proto` comments.
- [x] **Rust & PyO3 ([codalu-rust](crates/codalu-rust), [codalu-core](crates/codalu-core)):**
  - Non-path `impl` blocks (`&T`, `&mut T`, `Box<T>`, `Arc<T>`, `Rc<T>`, `Pin<T>`),
    `impl`-level generic bounds propagated into method bodies and generic struct fields,
    and bounded blanket impls (`impl<T: Render> Helper for T`) with gap disclosure for
    unbounded `impl<T> Trait for T`.
  - Per-method trait contracts (`impl_contracts`, `trait_impl_methods`) and explicit UFCS
    disambiguation (`<Worker as B>::run` vs `<Worker as A>::run`, same-file, cross-file,
    and generic `<T as B>::run`), skipping Python/TS MRO shadowing for Rust structs.
  - Cross-file PyO3 `#[pyclass(name = ...)]` + `#[pymethods]` `#[new]` linking (including
    import aliases, `outline`, `changes` candidates, and Python caller impact across renames).
  - Explicit caller lookup for Rust `Default`, `From`, `TryFrom`, and `FromStr` alongside
    their `std.*` obligations (without spurious `select` noise on external contracts).
  - PyO3 `__call__` selector-first Operation lookups (Python class selectors + explicit
    `.__call__`) and PyO3 Hydra/YAML/JSON/XML `_target_` config references.
- [x] **Real-world multi-language & large-repo benchmarks:**
  - Calu VSCode TypeScript extension (`extensions/vscode`): 138 files, 3,120 units,
    48,407 sites — cold open **137 ms**, 34 obligations, 28 pending protocol matches.
  - Codalu Rust workspace (`lib/codalu`): 68 files, 978 units — cold open **142 ms**,
    0 coverage gaps.
  - Large polyglot Python + Rust + PyO3 repo (`trading`): 1,565 files, 35,529 units,
    915,550 sites — cold open **2.98 s** (~399 MB peak RSS), 4 gaps, 974 obligations,
    96 pending protocol matches across 21 protocols; single-file overlays **8.9–10.7 ms**,
    PyO3 cross-language `impact` **4.5 ms**, `callees` **0.9–1.6 ms**.
- [x] **Implicit duck-typing & missing-contract scan ([DESIGN_FINAL.md](DESIGN_FINAL.md) §8, [duck_types.rs](crates/codalu-core/src/resolve/duck_types.rs)):**
  - Added read-only `duck_types(view, path?, include_external?, min_members?)` query
    (and `codalu duck_types ROOT` CLI shorthand) grouping untyped/`Any`/factory-derived
    receiver calls and attribute reads by `(owner, receiver)` and fan-out-ranked `origins`.
  - Cross-references observed member sets against `protocol_roles` (`matching_protocols`)
    and concrete project classes (`matching_classes`), parallelized across files with Rayon.
- [x] **Type oracle for Python** (`type_oracles` of `impact`, [type_oracle](crates/codalu-cli/src/type_oracle/mod.rs)):
  point lookups to `ty` for the `unknown` sites, decided by `View::settle`.
- [x] **Kotlin ([codalu-kotlin](crates/codalu-kotlin)):** packages, implicit receivers,
  extension functions, overloads, properties, operators, delegation and function literals.
  The lookup rules are in `scoping.rs` of [codalu-core](crates/codalu-core/src/resolve) and
  apply to every language whose adapter fills `Facts::scoping`. The answers were compared with
  the Kotlin compiler on calu's two extensions and on eight open-source libraries.
- [x] **C, C++ and CUDA ([codalu-cfamily](crates/codalu-cfamily/src/lib.rs)):** words as possible uses, and
  `clangd` for what they mean. Macros and templates are left to the reader on purpose.
- [x] **Java ([codalu-java](crates/codalu-java)):** Kotlin's rules, with overloads by argument types. The answers
  were compared with `javac` on six open-source projects.
- [x] **C# ([codalu-csharp](crates/codalu-csharp/src/lib.rs)):** the same rules, with parts of classes, extension
  methods and all branches of `#if`. The answers were compared with the C# compiler on six open-source projects.
- [ ] **C#, open:** the namespaces that a `.csproj` file opens, the assemblies of a checkout with several projects, and
  the result of a generic method from its arguments.
- [ ] **Kotlin, open:** a type oracle for the `unknown` sites, and overloads that differ only in
  the types of their parameters (`overloads.rs` does it for Java).
- [ ] **Java, open:** the result of `T find(Class<T> type)` from its argument, and record patterns as uses of the accessors.
- [x] **Type oracles for TypeScript and Rust** ([typescript.rs](crates/codalu-cli/src/type_oracle/typescript.rs),
  [rust_analyzer.rs](crates/codalu-cli/src/type_oracle/rust_analyzer.rs)).
- [ ] **Type oracle, open:** in Python the context manager of a `with` statement (`__exit__`), class
  targets and `__call__`; in TypeScript a type alias as the type of a variable.
- [ ] **Rust packages without configuration:** work out the package roots from the `Cargo.toml` files, so
  that `crate::` paths and traits of other packages resolve without `projects`. Calu passes neither
  `projects` nor Rust source roots, so there only `rust-analyzer` follows them.
- [ ] **Stage 4 tools:** negative-only package scan, trace-to-facts, persistent cache, and
  measured evaluation of `suggest_none_returns`.

---

## Reproduce & verify

Run from `lib/codalu`:

```sh
cargo build --release --locked
export CODALU="$PWD/target/release/codalu"
cargo test --workspace --locked
python3 -m unittest discover -s tests
cargo clippy --workspace --all-targets --locked -- -D warnings
RUSTDOCFLAGS="-D warnings -D missing-docs" cargo doc --workspace --no-deps --document-private-items --locked
```

Against Calu's test suite and git history (with Calu's dev env active):

```sh
python tools/check_trace.py --root ../.. --expanded
report=$(mktemp)
python tools/compare_history.py --start 6b385ef3 --count 36 > "$report"
printf 'History report in %s\n' "$report"
```
