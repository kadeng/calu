# Codalu Second Engineering Review

**Reviewer:** Google Gemini 4 Neon
**Reviewed commit:** Calu `85597cc17449471e0bb939bf1a0dc69c3ac49e6b` (`lib/codalu`)
**Independent Verdict:** **Meaningful progress on core concepts and Rust linking, but still unsound in structural hand-overs and new Python exclusions, and still unvalidated at repo scale.** Round 2 added the right conceptual vocabulary for the owner's clarified intent (`check: "compatibility" | "conformance"`, `review: false` on unwitnessed open protocols, `conflict_unit`), fixed several concrete bugs, and wired cross-file Rust `impl` linking. However, the biggest Round 1 soundness flaw (incomplete structural hand-over discovery) was **disguised rather than fixed** by turning misses into `unknown` + `review: false` with zero obligations and zero `review_owners`, while Round 2's new Python exclusions and Rust trait rules introduced fresh silent misses.

- **Ready for shadow / track measurement:** **Conditionally yes for narrow Python tracking** (ordinary methods/functions, with `search_roots` omitted and `__call__` time-capped or excluded); **not yet ready for smooth full-repo shadow runs** because `dependencies.rs` floods stdlib gaps under `search_roots`, `packages` floods `unknown`s, and `__call__` stalls/floods on real repos.
- **Ready for enforcement:** **No.** Multiple concrete counterexamples silently lose callers or obligations with zero `coverage_gaps`, and `compare_observations` now passes `review: false` misses silently.

---

## Assessment of Earlier Findings (`ac1cc110` -> `85597cc1`)

1. **False `ruled_out`s (Round 1 #1) — Partially resolved, partly disguised:**
   - *Resolved:* Spaced/multiline member access (`crates/codalu-python/src/extract.rs:166-171`, `crates/codalu-typescript/src/extract.rs:413-425,988-1006`), `try/except ImportError` fallback shadowing (`crates/codalu-core/src/resolve/exports.rs:45-55,350-358`), `TypeVar` bounds (`crates/codalu-core/src/resolve/transfers.rs:214-224`), and Python default arguments (`crates/codalu-python/src/extract.rs:514-521`).
   - *Disguised:* Protocol/interface completeness misses moved from `ruled_out` to `unknown` + `review: false` — still producing zero review work (Finding 1).
   - *Incomplete:* Duplicate `#2` methods (`crates/codalu-core/src/resolve.rs:1420-1425`) still silently become `ruled_out` through base-class calls (Finding 2).
2. **Full-repo scans & `unknown` floods (Round 1 #2) — Partially resolved:**
   - *Resolved:* Python `__init__` no longer triggers TS `super()` (`resolve.rs:1822-1825`); `instance_only` filters typed local instances (`calls.rs:232-243`); free-function vs. concrete bound-method collisions are ruled out (`resolve.rs:2004-2034`).
   - *Unresolved:* `__call__` still scans and floods (Known Issue B); `packages` (`resolve.rs:1578-1580,1642-1651`) and `select` repo-wide scans were untouched.
3. **Dependency loading & `View::refresh` (Round 1 #3) — Mostly unresolved:**
   - *Improved:* `View::refresh` (`resolve.rs:374-385`), sequential `local_scope` (`lib.rs:517-522`), and literal assignment normalization (`extract.rs:389-411`) preserve cache hits across blank lines, docstrings, and literal edits.
   - *Unresolved:* `dependencies.rs` had zero edits; `links_complete = gaps.is_empty()` (`service.rs:441`) still disables incremental refresh globally on any gap; `i == j` (`resolve.rs:377`) still breaks reuse whenever any site is inserted above a `Store`/`Return`.
4. **Stage 1–2 validation vs. breadth (Round 1 #4) — Unresolved:** Zero changes in `tools/` (`check_history.py`, `compare_calu.py`, `check_trace.py`) or `compare_observations`, while Round 2 added ~900 LOC of Rust features.
5. **Rust & TypeScript adapters (Round 1 #5) — Partially resolved for Rust, untouched for TS:** Cross-file Rust `impl` blocks now link (`exports.rs:97-129`) and `Trait::method(c)` returns `covered` (`resolve.rs:1778-1788`), but new Rust edge cases break (Finding 3) and TS `tsconfig` paths / `type` aliases / `TSPropertySignature` remain missing.

---

## Analysis of Known Issues (Not Counted as Fresh Findings)

### A. Missed `ChangeQueue[str](...)` for `ChangeQueue.__init__`
- **Root cause:** `Collector::access` (`crates/codalu-python/src/extract.rs:166-171`) falls through on `Expr::Subscript` and returns raw source `"ChangeQueue[str]"`. `Facts::site` (`crates/codalu-core/src/lib.rs:493`) keys `uses` by `resolve::last("ChangeQueue[str]")` (`"ChangeQueue[str]"`), so searching for `"ChangeQueue"` never adds the `Call` to `work`. Meanwhile, `extract.rs:841-843` visits the subscript and emits a `SiteKind::Reference` for `"ChangeQueue"`, which `View::impact` (`resolve.rs:1767-1768`) rejects because `ctor` is `true` and `s.kind` is `Reference`.
- **Same root cause breaks five adjacent paths:**
  1. `q = ChangeQueue[str]()` fails `Lookup::infer` (`crates/codalu-core/src/resolve/types.rs:386-388` resolves `"mod.ChangeQueue[str]"` -> not in `defs` -> `"?"`), degrading all `q.method()` calls and protocol transfers.
  2. `ChangeQueue[str].from_items(...)` fails `types.rs:379-385` (`element` on a class returns `"?"`).
  3. Generic dataclass `Box[str]()` misses `__post_init__` (`indirect.rs:77-90`).
  4. `Box[Drawable](Circle())` misses protocol transfers (`transfers.rs:138,282`).
  5. `StrQueue = ChangeQueue[str]; StrQueue()` is ignored by `alias_value` (`extract.rs:413`).
- **Practical fix & soundness caveats:** Do not blindly strip `[...]` during extraction because `X[Y](...)` is syntactically identical to callback-table dispatch (`SCENARIOS[name]()`, tracked in `indexed_calls` at `extract.rs:804-809`). Keep `indexed_calls`, index subscript calls under `last(subscript.value)` as well when `subscript.value` is a `Name`/`Attribute` chain, and strip `[...]` in `resolve`/`types`/`transfers` only when the resolved base is a class in `bases` not shadowed by a local value binding. Keep the site `unknown` (not `ruled_out`) if the class defines a custom `__class_getitem__` that could return another type.

### B. `Console.__call__` Taking ~9s with >4,000 Candidate Owners on Calu
- **Latency causes:** When `bound_arity` is `None` (e.g. `*args`/`**kwargs` or any decorator), `View::impact` (`resolve.rs:1580-1610`) inserts every reviewed Python `Call` into a serial `BTreeSet`, runs unmemoized `direct`, `types(f, scope, receiver)` (`resolve.rs:1918`), and `bound_method` (`calls.rs:185-219`, cloning `ancestors()` twice per provider), and then **re-infers `recv.method` a second time** via `evidence()` (`resolve.rs:1932`) whenever `bound_method` returns `false`.
- **4,000+ owner causes:** `bound_method` (`calls.rs:185-219`) returns `false` for:
  1. Almost all builtin methods (only 21 whitelisted — omits `str.lower`/`splitlines`/`encode`/`removeprefix`, `list.copy`, `tuple`/`int`, etc.).
  2. **Every class inheriting from `object`, `Generic`, `ABC`, `TestCase`, `Exception`, `Enum`, `BaseModel`, or any `.pyi` stub:** `python_instance` (`resolve.rs:1328-1339`) requires `.py` + `bases.contains_key`, and `calls.rs:210` requires every ancestor in `self.defs` (even explicit `class C(object):` fails!).
  3. Every decorated method (`@override`, `@staticmethod`, `@classmethod`, `@abstractmethod` fail `u.decorators.is_empty()` at `calls.rs:208`).
  When `bound_method` fails, `types.rs:226` evaluates uncalled method `obj.m` as `unknown()`, making every such call `unknown` (`review: true`). `standard()` (`calls.rs:34-141`) also omits common stdlib functions (`os.path.*`, `re.search`, `functools.partial`, `itertools.*`, `pytest.*`).
- **Practical alternatives & soundness limits:**
  - *Immediate (high leverage, sound):* Pre-filter `defs` and `standard_call`s before building `work`; add per-query memoization for `types()`, `ancestors()`, and `bound_method()`; parallelize site evaluation with Rayon. Fix `bound_method` to whitelist nominal stdlib bases (`object`, `Generic`, `ABC`, `Enum`, `NamedTuple`, matching `lacks` at `resolve.rs:1268`), allow method-preserving decorators (`@staticmethod`, `@classmethod`, `@override`, `@abstractmethod`, `@lru_cache`, `@cache`), and support `.pyi` stub methods when no project subclass/field shadows them.
  - *Unsound exclusions to avoid:* Skipping files that don't mention `Console` misses dependency injection (`ctx.out(...)`) and aliases (`emit = console`). Skipping `obj.m()` on untyped `obj` or dynamic classes (`SimpleNamespace`, `MagicMock`, `__getattr__`) misses callable attributes (`obj.m = console`). Skipping calls solely because `direct` is in `self.defs` already misses callable decorators (`@Console def f(): ...`; Finding 2). *Prediction (unverified — no code executed):* Memoization + `bound_method` fixes will cut latency by >5x and drop most bogus `self.assert*`/stdlib/method owners, leaving genuinely untyped calls for `lint` (`D29`).

---

## Ranked Significant Findings

### 1. `via_declaration` (`unknown`, `review: false`) Disguises Missed Structural Hand-Overs and Blinds `check_trace.py` (Critical — Soundness & Intent Model)

The clarified model distinguishes coincidental name matches (`obligations: []`, `review: false`) from binding uses (`obligations` with `check: "compatibility"`). That distinction is sound **only if** every real hand-over either creates an obligation or produces a `review: true` site / `coverage_gap`. It does not:

- **Silent loss of real bindings (`resolve.rs:1414-1419,2052-2057`, `service.rs:754-766`, `transfers.rs:93-192,263-307`):** Any hand-over that `transfers.rs` misses adds neither a provider nor an `unresolved` entry. The protocol call then returns `answer: "unknown", review: false`, yielding **`obligations: []`, `review_owners: 0`, `coverage_gaps: []`** — zero work reaches Calu. This happens for:
  - `@dataclass` constructors (`Frame(Circle())` — `parameter_slots` has no generated `__init__`), untyped receivers (`s.run(Circle())`), and local aliases (`emit = run; emit(Circle())`). Remarkably, `tests/test_exclusions.py:20-56` exercises all three and passes **only** because line 56 asserts `site["answer"] in {"unknown", "covered"}` without checking `site["review"]`, `review_owners`, or `obligations`.
  - Empty-list accumulators (`items = []; items.append(Circle()); render_all(items)`): `Lookup::infer("[]")` (`types.rs:371-377`) returns an **empty** `Vec`, so `transfers.rs:291` iterates 0 times — emitting neither an obligation nor an `unresolved` hand-over.
  - Starred/kwargs calls to non-first protocol parameters (`def render(canvas: list[str], d: Drawable)` called as `render(*args)` or `render(**kw)` — `transfers.rs:178-186` gets `site.args.get(1) == None`).
  - `xs: list[Drawable] = []; xs += [Circle()]` (`extract.rs:644-649` emits no `Store`), `d.update(...)`/`d.setdefault(...)` (`transfers.rs:154` omits them), and TypeScript `type Drawable = { draw(): void }` or `interface Frame { item: Drawable }` (`codalu-typescript/src/extract.rs` has no `visit_ts_type_alias_declaration` or `visit_ts_property_signature`).
- **`judgement` scope drops `uncertain_inputs` (`resolve.rs:2150`):** If `choose(d): render(d)` (passing `Any`) lives in an `analysis`-only file while `render(d: Drawable)` is in `judgement` scope, `uncertain_inputs` skips `choose`, while `render` stays `review: false` -> `review_owners == 0`.
- **Trace recall gate defeated (`python/codalu.py:463-469`):** `compare_observations` accepts any `unknown` site on the executed line **ignoring `site["review"]`**, so `check_trace.py` reports a passing `"unknown"` match even when zero review work or obligations reach Calu.
- **Obligation / attribution gaps (`resolve.rs:830,910,1015`, `python/codalu.py:254-292`):** Deleting `draw` on explicit `class Circle(Drawable)` (without a transfer witness) or deleting `__call__` on a `Callable`-bound class (`resolve.rs:910` checks `self.protocols`, omitting `Callable`) silently removes the obligation with no `unresolved_member`. `conflict_unit` returns `None` for single edits tightening a method parameter (`transfer_location` at `resolve.rs:1015` uses `self.direct`, which omits `callee` for `r.render(...)`), a `__init__` parameter (`callee` is `Frame`, changed unit is `Frame.__init__`), a field annotation, or a base class (`Witness::Inheritance` records `Circle`, not `Shape`, at `resolve.rs:830`). Also, if a prose promise sits on an ancestor `Shape` without `Shape.draw` (or on `Drawable`), editing `Circle.draw` gives Calu only `enclosing_class: Circle` unless Calu tracks prose bindings independently.

**Smallest concrete checks:**
1. In `tests/test_exclusions.py:55`, add `self.assertTrue(r.impact["review_owners"] > 0 or (target, "m.Drawable.draw") in r.obligations(old=old))` -> fails on all three subtests of `test_indirect_inputs`.
2. Pass `items = []; items.append(Circle()); render_all(items)` to `def render_all(xs: list[Drawable]): ...` -> `obligations == []`, `review_owners == 0`, yet `missing_edges` reports `[]`.

---

### 2. New Python Exclusions and Lookup Shortcuts Silently Drop Real Callers (Critical — Soundness)

Four concrete Python counterexamples silently omit or falsely `ruled_out` real callers with zero `coverage_gaps`:

- **Callable decorators & metaclasses (`resolve.rs:1469,1912-1915`, `extract.rs:466-469`):** For `class Cached: def __call__(self, *a): ...` applied as `@Cached def compute(x): ...; compute(5)`, `resolve.rs:1914` skips `compute(5)` because `self.defs.contains_key("app.compute")` is `true` (ignoring non-preserving decorators), and `classes` is empty (`select == false`), so `impact(app.Cached.__call__)` returns **`sites: []` and `obligations: []`**. The same drops `C()` for `class C(metaclass=Meta)` (`Meta.__call__`), and `map(console, xs)` for `Console.__call__` when `select == false`.
- **Attribute-stored class factories (`resolve.rs:1597-1599,1829-1832`, `extract.rs:321-331`):** `ctor` only inspects calls where `self.binding(f, scope, &s.expr).is_some()`. Because `self.cls` is stored under `Factory.cls` (not `Factory.make.self.cls`), `self.cls()` on `self.cls: type[Log]` is **silently omitted** for `Log.__init__`.
- **Builtin-subclass `bound_method` exclusion (`calls.rs:186-200` vs. `resolve.rs:1360-1374`):** Unlike `dispatch`, `bound_method("dict", "get")` returns `true` unconditionally without checking whether any project class subclasses `dict`. If `class Cache(dict)` defines `@property def get(self) -> Logger` or `self.get = free_get`, then `d: dict; d.get("k")` is falsely **`ruled_out`** for `app.free_get` (`resolve.rs:2018-2026`) and **silently omitted** for `Logger.__call__` (`resolve.rs:1922`).
- **`#2` method overrides via base classes (`resolve.rs:1384-1388,1420-1426,908`):** Round 2's `target.strip_prefix(&id)` only handles direct receivers (`p: Platform`). When `class Platform(Base)` conditionally defines `check` and `check#2`, `def run(b: Base): b.check()` gets `id = "m.Base.check"`, `possible = false`, and returns **`ruled_out`** for `Platform.check#2` (and drops `Platform.check#2`'s protocol obligation at `resolve.rs:908`).

**Smallest concrete checks:**
```python
# Check 1 (sites == [] for app.Cached.__call__)
class Cached:
    def __init__(self, fn): self.fn = fn
    def __call__(self, *a): return self.fn(*a)
@Cached
def compute(x: int) -> int: return x + 1
def main() -> int: return compute(5)
```
```python
# Check 2 (app.run is ruled_out for app.Platform.check#2)
class Base:
    def check(self) -> int: return 0
class Platform(Base):
    if cond:
        def check(self) -> int: return 1
    else:
        def check(self) -> int: return 2
def run(b: Base) -> int: return b.check()
```

---

### 3. Rust Multi-Trait Linking, Trait Conventions, and Cross-File PyO3 Drop Callers (High — Rust & PyO3)

- **Cross-file same-name trait impls falsely `ruled_out` (`exports.rs:119-125`, `resolve.rs:712-724,1378-1426`):** When `struct Circle` (`types.rs`) has `impl Render for Circle { fn draw(&self) }` (`render.rs`) and `impl DebugDraw for Circle { fn draw(&self) }` (`debug.rs`), `link_impls` sets `aliases["crate.types.Circle.draw"] = ""`. `View::member("crate.types.Circle", "draw")` then skips `Circle` (expands to `"?"`) and matches the first trait base `"crate.Render.draw"`. `dispatch` then marks `c.draw()` (and `<Circle as Render>::draw(c)`) **`ruled_out`** for *both* implementations (though a duplicate-member gap is emitted).
- **UFCS `<S as B>::run(s)` falsely `ruled_out` for `B.run` (`crates/codalu-rust/src/lib.rs:533-536`, `resolve.rs:1778-1788`):** `Collector::value` strips `as B`, emitting `"S.run"` (`Access::Path`). When `S` implements both `A::run` (`S.run`) and `B::run` (`S.run#2`), querying `crate.B.run` resolves `direct` to `"crate.S.run"` (obligated to `A.run`, not `B.run`) and marks the call **`ruled_out`**.
- **Domain-bearing Rust traits hidden as site-less conventions (`crates/codalu-rust/src/traits.rs:80-116,140-149`, `resolve.rs:1459-1461`):** Classifying `Default`, `From`, `TryFrom`, `FromStr`, `Iterator`, `Clone`, and `Deref` as `convention` suppresses **all** call sites (`sites: []`) — even direct calls like `Config::default()` or `Addr::from_str(s)` when a default value or parser contract changes (unlike `Future`/`Serialize`, which use `external_contracts`). `traits.rs:140-147` also fails to expand `use super::Display` (`".Display"`) in inline modules and misclassifies glob-imported local traits (`use crate::my::*; impl Clone for X`).
- **PyO3 cross-file constructor renames, `__call__`, and Hydra configs missed (`crates/codalu-rust/src/pyo3.rs:134-149`, `python_exports.rs:72-75,95-96`, `resolve.rs:1572-1575`):** `pyo3::constructors` only resolves `#[pyclass(name = "Model")]` within the same file; when `#[pymethods] impl PyModel { #[new] fn create() ... }` lives in another file, `create` exports `"PyModel"` and misses `native.Model()`. A `#[pymethods]` `fn __call__` searches Python only for spelling `"__call__"` (missing `model(x)` despite paying the full-repo scan). And `python.in_file` skips YAML/JSON/XML, missing Hydra `_target_: native.Model`.

**Smallest concrete check (PyO3 cross-file):** `model.rs` defines `#[pyclass(name = "Model")] pub struct PyModel;`, `ctor.rs` defines `#[pymethods] impl PyModel { #[new] fn create() -> Self { PyModel } }`, `client.py` calls `native.Model()`. Querying `crate.ctor.PyModel.create` returns `sites: []`.

---

### 4. Unfixed Dependency Loading, `packages`, and `View::refresh` Block Real-Checkout Shadow Runs (High — Operations & `R42`)

- **`dependencies.rs` (unchanged in Round 2, `crates/codalu-cli/src/service/dependencies.rs:124-183`):** Omitting `search_roots` silently suppresses missing-dependency gaps on every non-`__init__.py` file (line 165). Supplying `search_roots` floods `missing dependency declaration` gaps for every stdlib import (`os`, `sys`, `json`, `re`, `pathlib`, ...) because lines 175-177 only whitelist `typing`/`typing_extensions`/`collections.abc`/`__future__`, while line 153 greedily BFS-crawls transitive dependency imports into the 2,048-file cap (line 147) instead of loading referenced declarations on demand (`DESIGN_FINAL.md` §5).
- **Global refresh kill-switch (`service.rs:424,441,470`, `resolve.rs:345-385`):** `links_complete = gaps.is_empty()` permanently disables `restore_links` and `View::refresh` whenever *any* gap exists anywhere in the repo. Even with zero gaps, `View::refresh` still triggers full `View::build` on any contract edit (`R41`), any `@overload` file, or any edit inserting a site before a `Store`/`Return` (`i == j` at `resolve.rs:377`).
- **`packages` positive-transfer bug (`resolve.rs:1578-1580,1642-1651`):** Untouched in Round 2. Because `Lookup::infer` returns `"?"` for bare literals in call arguments (`extract.rs:391-402` only normalized assignment literals) and `possible_transfer` checks `packages.contains_key(pkg)` rather than whether *that* package uses `m`, passing any literal to any scanned package produces an `unknown` `hand_over` whenever *any* package mentions `m`. *Prediction (unverified):* On Calu with `search_roots` or `packages` enabled, gap/unknown volume and full rebuilds will break both usability and `R42` latency budgets.

**Smallest concrete check:** Open a checkout importing `json` and `pathlib` with `search_roots` pointing to a real `.venv` site-packages directory; inspect `coverage_gaps`, then insert `print(1)` above a `return` in one file and compare `build_us` against cold `open`.

---

### 5. Validation Gaps and Simplification Leverage (Medium-High — Strategy & Complexity)

- **Validation still misses real-Calu signal:** `tools/check_trace.py` still traces at most 9 hand-picked test files, `observations` (`python/codalu.py:376-378`) still drops `<module>` frames (missing decorators/defaults), and `compare_observations` (`python/codalu.py:463-469`) masks a `ruled_out` site if another `unknown` appears on the same line **and** now accepts `unknown` + `review: false` as passing.
- **Highest-leverage simplifications:**
  1. **Replace raw-text `Site.expr` splitting with structured fields** (`receiver` / `member` / `subscript_base` on `Site`) and add a per-query memoization cache in `codalu-core` — solves `ChangeQueue[str](...)`, cuts `resolve.rs` (2,355 LOC) fragility, and eliminates repeated `types()`/`ancestors()` recomputation.
  2. **Remove `packages` positive `hand_over` generation** (`resolve.rs:1578,1642-1651,1811-1821`) until redesigned as the global negative filter specified in `DESIGN_FINAL.md` §5.
  3. **Decouple per-file gaps from `links_complete` and replace `View::refresh`'s `i == j` all-or-nothing check** with incremental per-file updates only if full `View::build` still exceeds `R42` after fixing `dependencies.rs`'s transitive BFS.

---

## Next Highest-Value Actions

1. **Close the `review: false` and Python soundness holes before trusting shadow numbers:**
   - Decide explicitly how unwitnessed structural hand-overs work: either keep `via_declaration` (`review: false`) **only** after covering `@dataclass` fields, untyped-receiver method calls, local aliases, empty-list accumulators (`infer("[]")` -> `list[?]`), `*args`/`**kwargs` forwarding, `AugAssign`, and `judgement`-boundary `unresolved` propagation (or emit a `coverage_gap`/keep `review: true` when an unresolvable call target shares a protocol method name). Fix `compare_observations` to fail on `review: false` (unless covered by an active obligation) and on any `ruled_out` for an executed target.
   - Fix Finding 2 (`@Wrapper` callable decorators, `self.cls()` factories, builtin-subclass check in `bound_method`, base-class `#2` dispatch) and `ChangeQueue[str](...)` (including `types.rs`/`transfers.rs`/`indirect.rs`).
2. **Fix the two operational shadow blockers (`Console.__call__` and `dependencies.rs`):**
   - Add per-query memoization (`types`, `ancestors`, `bound_method`), pre-filter `defs`/`standard_call`s, and fix `bound_method` for `object`/`Generic`/`ABC`/stub classes and method-preserving decorators.
   - Change `dependencies::python` to on-demand declaration lookup (stop greedy transitive BFS), recognize Python stdlib modules cleanly without a gap storm, decouple gaps from `links_complete`, and disable the broken `packages` positive-transfer path.
3. **Run an end-to-end shadow replay on Calu's full `src/` + `tests/` and git history:**
   - Measure across 30–50 real historical Calu edits (including `__init__`, `__call__`, protocols, re-exports, and Hydra/config if used): (a) zero missed callers vs. Calu's reference search and full-suite trace, (b) actual reduction in `review_owners` + obligations vs. broad search, and (c) p50/p95 `view` and `impact` latency on realistic multi-line edits. Fix Finding 3's Rust/PyO3 bugs and TS `type` aliases/`tsconfig` paths before enabling shadow tracking on Rust/TS repositories.

### Evidence Required Before Changing the Verdict
- **For smooth full-repo shadow tracking:** Clean `coverage_gaps` with real `.venv` `search_roots`, `Console.__call__` well under `R42`'s 0.5 s / sane owner count on Calu, `ChangeQueue[str](...)` and Finding 2 regressions fixed, and `packages` disabled or negative-only.
- **For enforcement:** Zero unexplained misses across Calu's **entire** test suite trace with tightened `compare_observations` (rejecting `review: false` without an active obligation and any `ruled_out` on a traced call), zero silent losses on the Finding 1–3 counterexamples, and real Calu shadow telemetry confirming both zero recall regressions vs. Calu's existing search and meaningful LLM-review savings.

---

## Scope and Limitations

- **Inspected (read-only):** `README.md`, `REQUIREMENTS.md`, `DESIGN_FINAL.md`, `ADDING_A_LANGUAGE.md`, `_review/review1.md`, `_review/round2.diff` (complete), all `Cargo.toml` manifests, **100% of implementation source files** across `crates/` (`codalu-core`, `codalu-cli`, `codalu-python`, `codalu-typescript`, `codalu-rust`) and `python/` (`codalu.py`, `codalu_tools.py`), tools (`benchmark.py`, `check_history.py`, `check_trace.py`, `compare_calu.py`), and core test suites (`scenario.py`, `test_protocol_evidence.py`, `test_exclusions.py`, `test_pyo3.py`, `test_rust_bindings.py`, `test_rust_programs.py`, `test_python_ecosystem.py`, `test_python_values.py`, `test_typescript_projects.py`, `test_ts_programs.py`, `test_worker.py`, `test_package_exports.py`, `test_layout.py`, `test_runtime.py`, `test_conventions.py`).
- **Not inspected / not executed:** Directory listing and grep tools were unavailable in this environment (files were discovered from manifests, Rust `mod` trees, docs, and `_review/round2.diff`); remaining test files (`test_config.py`, `test_client.py`, `test_python_programs.py`, `test_ts_ecosystem.py`, etc. beyond their `round2.diff` hunks) and parent Calu files outside `lib/codalu` were not read. **No code, build, test, or benchmark was executed**; all counterexamples and performance predictions were derived by static code inspection and should be confirmed against the binary.
