# Codalu work plan

Codalu finds the unchanged code that might rely on a changed function, method, or class so
Calu can re-check only what's affected. Right now you can run Codalu offline and compare it
against Calu's existing reference search. **Calu stays on its existing search for
enforcement** until Python has zero unexplained misses on both the corpus and Calu's full
test-suite trace.

See [DESIGN_FINAL.md](DESIGN_FINAL.md) for the spec and [REQUIREMENTS.md](REQUIREMENTS.md)
for the numbered requirements.

## Direction (2026-12-17)

1. **Python first.** Get Python sound, fast, refactored, and validated on Calu before
   resuming feature work on TypeScript, Rust, or PyO3. Keep existing non-Python tests
   passing, don't add new non-Python features yet.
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

**Immediate removals (cut ~700–900 LOC of dead or premature machinery first):**

- [ ] Remove `via_declaration` (`unknown` + `review: false`), `View.unresolved`, and
  `View::uncertain_inputs` across [resolve.rs](crates/codalu-core/src/resolve.rs) and
  [service.rs](crates/codalu-cli/src/service.rs). Every `unknown` now goes to an LLM.
- [ ] Remove the repo-wide `__call__` scan, `Callable` as a protocol role, and the
  hardcoded ~110-name `calls::standard()` / `standard_call()` whitelist in
  [calls.rs](crates/codalu-core/src/resolve/calls.rs) and
  [resolve.rs](crates/codalu-core/src/resolve.rs).
- [ ] Remove the backwards `packages` positive-transfer path, the `scan` and `attributes`
  RPC commands, and `Worker.scan_package` from
  [resolve.rs](crates/codalu-core/src/resolve.rs),
  [protocol.rs](crates/codalu-cli/src/protocol.rs),
  [service.rs](crates/codalu-cli/src/service.rs), and [codalu.py](python/codalu.py)
  (Stage 4 feature; re-add only as a negative-only filter if Stage 2 data justifies it).
- [ ] Remove premature Stage 2/4 experiments: [codalu_tools.py](python/codalu_tools.py)
  (`probe_type`, `suggest_none_returns`), `Impact.type_hints`, and `Impact.observations`
  from the RPC schema/worker. Keep `observations()`, `compare_observations()`, and
  `missing_edges()` in [codalu.py](python/codalu.py) as the independent recall harness.
- [ ] Remove `SiteKind::Store` (unannotated store recording that bloated `Facts.sites`
  and broke `View::refresh`) and trim [transfers.rs](crates/codalu-core/src/resolve/transfers.rs)
  (~396 LOC → ~100 LOC): drop container-mutator chasing (`append`/`add`/`push`/`insert`/
  `extend`/`set`), 12-level `match_types` unwrapping, transitive protocol-to-protocol
  fixed-point loops, and `role_names`/`transfer_names` invalidation hacks. Keep only
  high-confidence direct typed hand-overs (direct call args, annotated assigns/returns,
  dataclass fields).

**Core refactor & new protocol model:**

- [ ] **Refactor [resolve.rs](crates/codalu-core/src/resolve.rs):**
  - Replace raw string splitting on `Site.expr` with structured fields (receiver / member /
    subscript base) so generic calls (`ChangeQueue[str]()`), attribute factories, and
    member lookups don't rely on brittle string parsing.
  - Split the ~640-line `impact()` function into candidate generation + per-kind
    classification.
  - Add per-query memoization for `types()`, `ancestors()`, and `bound_method()`.
- [ ] **Implement structural protocol matching + oracle protocol (`DESIGN_FINAL.md` §4.2–4.3):**
  - Maintain a lightweight per-view table of named `Protocol`s (with ≥1 required method)
    and their relaxed call signatures (positional arity + keyword param names, ignoring
    return types; `*args`/`**kwargs` match permissively). Keep anonymous `Callable`,
    0-method marker protocols, and `__getattr__`-only classes out of auto-matching.
  - Accept caller-supplied `declared_bindings` and `excluded_bindings` on `open`/`view`,
    plus inline binding comment syntax (e.g. `# codalu: implements Drawable`).
  - Emit `protocol_matches` (new unjudged structural matches) and `protocol_unmatches`
    (types that matched in `old` and stopped matching in `new`) in `changes(old, new)`,
    and include pending `protocol_matches` in `impact` / `bindings`.
  - Verify `test_dataclass_keeps_the_last_witness` and the indirect-input cases
    (`emit = show; emit(Circle())`, untyped `s.run(Circle())`, `yield`, Hydra, etc.)
    under the structural-match + oracle model (including `protocol_unmatch` on member
    deletion).

### 2. Fix remaining Python soundness bugs (false exclusions & dropped callers)

- [x] Subscripted generic construction (`ChangeQueue[str](...)` → `ChangeQueue.__init__`),
  keeping indexed callback tables separate.
- [ ] **`None`-only evidence & external writes:** Stop marking `self.mail = None` (written
  later as `job.mail = Mailer()` in another function), `global`/`nonlocal` initialized to
  `None`, or `except ImportError: Encoder = None` as `ruled_out`. Fold typed `obj.attr = v`
  writes into class fields and keep `None`-only unannotated bindings `unknown`.
- [ ] **Override & builtin-subclass exclusions:**
  - Check project subclasses of builtins (`class Cache(dict)` overriding `get`) before
    ruling out `bound_method("dict", "get")`.
  - Fix `#2` conditional overrides called through a base class (`b: Base; b.check()`
    currently returns `ruled_out` for `Platform.check#2`).
- [ ] **Callable decorators, metaclasses, and class-as-value constructors:**
  - Don't skip `@Cached def compute(x)` when querying `Cached.__call__` just because
    `compute` is in `defs`.
  - Handle `class C(metaclass=Meta)` (`Meta.__call__`), `self.cls()` on
    `self.cls: type[Log]`, `map(Point, rows)`, `field(default_factory=Point)`,
    `partial(Point, 5)`, and imported generic aliases (`StrQueue = ChangeQueue[str]`).

### 3. Fix Python performance & operational blockers (R42 targets)

R42 targets for a Calu-sized repo (~500 files, 250k LOC): cold build <1 s, one-file update
<10 ms, typical query <20 ms, common name / `__call__` <0.5 s, RAM <100 MB.

- [ ] **Rework `__call__` as selector-first Operations (`Console.__call__` was 9.36 s / 4,284 owners):**
  - Drop the repo-wide scan of every untyped Python `Call` for `__call__` and strip out
    the brittle hardcoded builtin/stdlib call whitelists in `calls.rs` that only existed
    to survive it.
  - Report selectors for `C` (construction, typed pass/return/store, class references,
    `@C` callable decorators, metaclasses) plus calls on receivers typed as `C`, a
    subclass, or a bound named `Protocol` (including typed imported module globals like
    `from app.ui import console; console("hi")`).
  - Re-measure `Console.__call__` on Calu (expected: well under 50 ms and ~10–30 owners).
- [ ] **Fix one-file update latency (was ~433 ms for a body edit vs. <10 ms target):**
  - Narrow `View::refresh` invalidation instead of falling back to full `View::build` on
    every site-index shift or unrelated gap.
  - Decouple per-file gaps from the global `links_complete` kill-switch in
    [service.rs](crates/codalu-cli/src/service.rs).
  - Verify incremental answers match a fresh cold process identically.
- [ ] **Fix on-demand Python dependency loading ([dependencies.rs](crates/codalu-cli/src/service/dependencies.rs)):**
  - Load referenced declarations on demand instead of greedy transitive BFS up to 2,048
    files.
  - Handle real Python stdlib and `.venv` stub roots cleanly without flooding missing-dep
    gaps on `os`, `json`, `pathlib`, etc.

### 4. Validate on Calu (Stage 2) & integrate in `track` mode

- [ ] **Fix & expand runtime trace recall (`tools/check_trace.py`):**
  - Separate compiler-generated `__annotate__` frames on Python 3.14 from project
    definitions (don't filter by name alone).
  - Expand `check_trace.py` from 9 files to Calu's full unit test suite; require zero
    unexplained misses (every observed call must map to `reaches`, `covered` with a live
    obligation/pending match, `unknown`, or a `convention`).
- [ ] **Audit real historical edits (`tools/compare_history.py`):**
  - Inspect the 259 unmatched and 131 excluded word positions from the 36-edit Calu replay
    and expand the replay to include protocols, re-exports, deleted definitions,
    constructors, and `__call__`.
  - Track distinct review owners, obligations, `protocol_matches`, `unknown` causes, gaps,
    and p50/p95 timings.
- [ ] **Wire Codalu into Calu in `track` mode:**
  - Run alongside Calu's existing reference search in `track` mode, supplying last-judged
    contents, scopes, and cached `declared_bindings` / `excluded_bindings`.
  - Add bulk LLM prefiltering for `unknown` batches and one-shot oracle checks for
    `protocol_matches` / `protocol_unmatches`.
  - Keep existing search as fallback on timeout, crash, or `coverage_gap`.

### 5. Deferred until Python is solid

Keep existing tests green; don't invest in new features here until §§1–4 are done:

- **TypeScript:** `tsconfig` path mappings (including renamed imports like `save as persist`),
  structural `type` aliases, `TSPropertySignature`, and structural protocol matching for TS
  interfaces.
- **Rust & PyO3:** non-path `impl` blocks (`impl Render for &Circle`), blanket impls,
  multi-trait UFCS (`<X as B>::run`), explicit `Default`/`From`/`FromStr` caller policy,
  cross-file PyO3 `#[pyclass(name = ...)]` + `#[pymethods]` linking, PyO3 `__call__` and
  Hydra paths.
- **Stage 4 tools:** negative-only package scan, trace-to-facts, persistent cache, and
  measured evaluation of [codalu_tools.py](python/codalu_tools.py) (`probe_type`,
  `suggest_none_returns`).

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
