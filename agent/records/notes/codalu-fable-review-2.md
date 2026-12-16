# Codalu — independent second engineering review

**Reviewer:** Claude (Anthropic), model Claude Fable 5.2 (`claude-fable-5-2`)
**Commit:** Calu `85597cc17449471e0bb939bf1a0dc69c3ac49e6b`, `lib/codalu`
**Verdict:** Sound core model, and several of review 1's false `ruled_out` cases are really fixed. The central one, an unseen protocol hand-over, was relabelled rather than fixed: it now returns `unknown` with `review: false` and no obligation, so no work reaches a reviewer. The tests and the trace comparator both accept that shape. I also found a new false-`ruled_out` class (values initialised to `None`).

- **Shadow measurement:** ready for Python, on two conditions: fix the comparator first (finding 1) and cap per-query time. TypeScript, Rust, PyO3 and Hydra are exploratory only.
- **Enforcement:** not ready.

Nothing was executed. Every claim below is traced from source and should be checked against the binary.

## Earlier findings

| Review 1 item | Status | Basis |
|---|---|---|
| `#2` duplicate methods | Resolved | `crates/codalu-core/src/resolve.rs` 1420–1425; `tests/test_exclusions.py` 99–113 |
| Import vs fallback `def` | Resolved | `resolve/exports.rs` 45–55. The `X = None` fallback variant is new (finding 2) |
| Whitespace after `.` | Resolved for Python and TS | `crates/codalu-python/src/extract.rs` 166–171 |
| TypeVar bound, parameter default | Resolved | `tests/test_exclusions.py` 58–77 asserts `covered` plus the obligation |
| Dataclass field, untyped receiver, local alias | Disguised | Finding 1 |
| Rust cross-file impl, UFCS | Resolved for path-typed impls | `exports.rs` 97–129; `tests/test_exclusions.py` 163–221 |
| `__init__`/`__call__` floods | Partly mitigated | `resolve/calls.rs` is new; the `__call__` scan and `select` scan remain (finding 4) |
| `packages` flood | Unchanged | `resolve.rs` 1642–1651 still only checks that the package key exists |
| Dependency loading, gaps disabling refresh | Unchanged | `service/dependencies.rs` 147–153, 165–182; `service.rs` 441, 470 |
| Breadth before validation | Worse | Round 2 added Rust traits, serde, `include!`, `#[path]`; `tools/` is untouched |
| TS path aliases | Unchanged | `crates/codalu-typescript/src/modules.rs` 36–48 |

## Ranked findings

### 1. A use that binds can vanish with no reviewer work (critical)

`dispatch` returns `via_declaration` for any protocol or `Callable` receiver with no recorded provider (`resolve.rs` 1414–1418). It is emitted as `unknown`, `review: false` (2052–2056). That is correct for coincidence and wrong whenever the hand-over scan missed a real use.

The scan sees resolved call arguments, annotated assignments and defaults, returns, stores and container mutators (`resolve/transfers.rs` 136–153, 266–286). The only escalation, `uncertain_inputs`, fires for an unknown argument type at a resolved slot (`resolve.rs` 884–887, 2129–2161).

Traced misses, each giving zero obligations and `review_owners == 0` for `Circle.draw`:

- **Generated constructor:** `@dataclass class Frame: item: Drawable` with `Frame(Circle())`. There is no `__init__` unit, so no slot.
- **Untyped receiver:** `def main(s): s.run(Circle())`.
- **Consumer escapes as a value:** `emit = run; emit(Circle())`, `partial(render, Circle())`, `pool.submit(render, c)`.
- **Generator:** `def shapes() -> Iterator[Drawable]: yield Circle()`. The extractor has no `yield` handling.
- **Hydra:** `trainer: {_target_: app.Trainer, model: {_target_: app.Net}}` with `Trainer.__init__(model: Predictor)`. Config sites never enter the scan, yet in Hydra projects this is where most hand-overs happen.

The first three are review 1's counterexamples. `tests/test_exclusions.py` 20–56 passes because it accepts `unknown` without checking `review` or obligations. `compare_observations` (`python/codalu.py` 463–469) counts any `unknown` as explaining a traced dispatch, so the "zero unexplained misses" gate cannot detect this class.

**A finding closes wrongly.** Suppose the project has `render(shape)` (seen) and `Frame(Circle())` (unseen), and `Circle.draw` breaks `Drawable`. The agent deletes the `render` call. `removed_obligations` reports the pair, `f.item.draw()` flips from `covered` to `unknown`/`review: false`, and Calu settles the finding while a use remains.

**The escalation fires on the wrong things (prediction).** `infer("None")` yields `?` because `resolve/types.rs` has no literal typing. Every `sink: Sink | None = None` default should therefore register an unresolved input and a `review: true` `hand_over` row for each same-named method. The same applies to lambdas and plain functions passed to a `Callable` parameter.

- **Smallest checks:** in those fixtures, require either `covered` plus the obligation or a `review: true` row. In the comparator, do not count `review: false`.
- **Direction:** use one "role is open" concept. Mark a role open, with one `hand_over` row at the cause, for:
  - an unresolved callee whose name matches a slot-bearing function;
  - a slot-bearing function referenced as a value;
  - a field-typed class constructed without `__init__`;
  - `yield`;
  - nested config targets.
- **Stop treating as unresolved:** `None`, lambdas, function references and resolved external classes.

### 2. `None`-only evidence yields `ruled_out` or a silent skip (high, new)

`dispatch` rules out `None` receivers (`resolve.rs` 1353–1355). Unannotated `x = None` binds the literal type `None` (`extract.rs` 391–411). Writes from elsewhere never join that slot: `obj.attr = v` is keyed under the writing function (`extract.rs` 321–331), and `global`/`nonlocal` are not handled.

```python
class Job:
    def __init__(self) -> None: self.notifier = None
    def finish(self) -> None: self.notifier.send("done")   # ruled_out "null receiver"
def wire(job: Job) -> None: job.notifier = Mailer()
```

The same happens with `_client = None` plus `global _client; _client = Client()`. This sits inside lint-clean code, because lint requires boundary annotations only.

A related case: `try: from .fast import Encoder` / `except ImportError: Encoder = None`, then `Encoder()`. The site is dropped for `Encoder.__init__` by `instance_only` (`calls.rs` 232–243; `resolve.rs` 1835–1837), with no row at all.

Missing local bindings can also turn a shadowed name into "resolves to X" `ruled_out` (`resolve.rs` 1999–2000). The extractor does not bind walrus targets, non-class `match` captures or starred targets. This is rarer.

- **Check:** the fixture above; expect `unknown`.
- **Fix:** a candidate set containing only `None` gives `unknown`; bind `global`/`nonlocal` to the outer key; fold `obj.attr = v` stores into the class field when the type of `obj` resolves.

### 3. Constructor and convention targets drop name-findable uses (high)

**`ChangeQueue[str](...)` (known issue, cause).** There are two independent reasons:

1. The call is spelled `ChangeQueue[str]` (`extract.rs` 794) and indexed under that key (`crates/codalu-core/src/lib.rs` 488–494). The constructor scan needs a local binding of that spelling (`resolve.rs` 1595–1599).
2. The inner `ChangeQueue` reference is found, but constructor targets accept only `Call` or `NameInText` (1767–1768), so it falls to `continue` (1927).

A fix: for constructor targets, walk `indexed_calls` (already recorded at `extract.rs` 804–808) and emit `construct` when the base resolves to a class in `classes`. Shadowing is safe because resolution prefers local bindings.

**Beyond it, the same drop hides every class-as-value use from `__init__`:** `field(default_factory=ChangeQueue)`, `defaultdict(ChangeQueue)`, `map(Point, rows)`, `partial(Client, url)`, registries. These should be `unknown`/`select` rows. An imported generic alias (`StrQueue = ChangeQueue[str]` used from another module) is also missed, since it has no alias and no local binding.

**Conventions.** `impact` returns before selection for any convention unit (`resolve.rs` 1459–1461). `selectors: true` therefore cannot help after an `open` verdict. Rust now classifies `From`, `TryFrom`, `FromStr` and `Default` this way (`crates/codalu-rust/src/traits.rs` 79–113, 147–150; `tests/test_rust_bindings.py` 142–163 asserts no sites). Explicit `Config::default()` and `Page::from(n)` are ordinary name hits and constructors in practice. A changed default reaches no caller.

- **Check:** change the body of `impl Default for Config` with a caller `Config::default()`; expect a site.

### 4. `Console.__call__` cost (known issue, cause and alternatives)

Causes I can see:

- **Full scan.** Every Python call passing the arity filter enters the work set (`resolve.rs` 1580–1609).
- **Two inferences per call.** One for the receiver and one for the callee (1917–1932), with no memoisation (`types.rs` 692–700), although the design promises per-batch memo.
- **Unknown by default.** Any callee typed `?` becomes `unknown` with review. Only about 100 standard names are excluded (`calls.rs` 34–141).
- **`select` is always on for external declarations.** One `Callable` hand-over of a `Console` sets `select` (1463–1466), which adds a type inference for every reference and read in the checkout (1602, 1802–1807).
- **`Callable` inputs.** The rows from finding 1 add owners.
- **Imported singletons are untyped.** `from app.ui import console; console(...)` cannot be typed, because `infer` only reads the current file's bindings (`types.rs` 337, 433, 455–526). This also makes `console.print()` `unknown` for every same-named method.

Practical alternatives:

1. **Type imported module globals** from the defining file's `types` table. This is roughly ten lines and gives positive `reaches`.
2. **Exclude callees that resolve through an import to an attribute of a non-project module** (`os.path.join`, `re.sub`). This is unsound if project code rebinds an external attribute (`sys.stdout = Console()`), so keep names that appear as write targets on external roots. Do not exclude project-module globals, results of external calls (`partial(console)`), or names with a missed local binding.
3. **Go selector-first for functors.** Emit individual review rows only for project-controlled holders (parameters, locals, fields, project globals) and for construct or typed-holder sites. Report the remainder as a counted limit.
4. **Memoise `types` per (file, scope, expression) within a query.**

### 5. Requested ecosystems: silent gaps (medium)

- **Rust impls on non-path types.** `impl Trait for &T`, `[T]`, tuples and `dyn X` return early (`crates/codalu-rust/src/lib.rs` 684–686). There are no units, no sites for calls inside those bodies, and no gap. Check: `impl Render for &Circle { fn draw(&self) { helper() } }`, query `crate.helper`.
- **Rust `lacks`.** It assumes all impls are visible (`resolve.rs` 1258–1282, 1393–1395). A blanket or macro-generated impl gives `ruled_out` for a concrete receiver when the trait declaration changes.
- **PyO3 `__call__`.** Python `tok(text)` is dropped because candidates match by spelling only (`resolve.rs` 1681–1684; `python_exports.rs` 95–96).
- **TS path aliases.** `import { save as persist } from "@/lib/store"` links to an external spelling with no gap (`modules.rs` 174–178), so `persist()` is not searched.
- **Dependencies.** With `search_roots`, stdlib imports should still produce gaps, and any link gap forces a full rebuild on each view (prediction).

## Design and simplification

- `impact` is one function of roughly 640 lines with about 25 order-dependent branches. Core has 26 path-suffix language checks. Split it into candidate generation and per-kind classifiers.
- Replace `unresolved`, `via_declaration` and the special cases in `lacks` with the single open-role concept from finding 1.
- Prose promises: Calu can find the documentation today, but must recompute the family itself. Accepting declared bindings (`{provider, role}`) as a witness kind would give obligations for the whole family and for subclasses added later.
- Remove the `packages` path and `type_hints`. Freeze Rust and TS feature work until Python shadow data exists.

## Uncertain claims

- Parser output shapes: Ruff's node for a subscripted callee, and `infer("None")` returning `?`.
- Frequency of each pattern in Calu.
- The timing attribution in finding 4, and whether Calu's `Console` is ever handed to a `Callable`.
- The `None`-default noise and the stdlib gap storm.

## Next actions

1. **Make the shadow harness honest, then run it.** Fix the comparator. Use the full Calu `src` and `tests`, 30–50 historical commits and the full-suite trace. Include `__init__`, `__call__` and common names. Record owners against the broad search, unknown causes and p95 latency.
2. **Fix the cheap soundness items:** `None`-only evidence, `global`/`nonlocal`, class-as-value and subscripted constructors, open-role marking, and a gap for non-path Rust impls.
3. **Rework `__call__`** as in finding 4 and re-measure.

**Evidence that would change the verdict:**
- Zero traced dispatches explained only by `review: false` rows, across the full suite.
- All fixtures above passing with the stricter assertions.
- Shadow telemetry showing no caller found by Calu's search that Codalu omitted or ruled out without a gap.
- A measured reduction in reviewed owners within the R42 latency budget.

## Scope and limitations

**Read in full:**
- `README.md`, `REQUIREMENTS.md`, `DESIGN_FINAL.md`, `_review/review1.md`
- all of `codalu-core`
- the Python extractor
- the Rust adapter's `lib.rs`, `pyo3.rs` and `traits.rs`
- `service.rs`, `yaml.rs`, `dependencies.rs`
- `python/codalu.py`
- `tests/scenario.py`, `test_exclusions.py`, `test_protocol_evidence.py`, `test_python_values.py`, `test_pyo3.py`
- `tools/check_trace.py`, `tools/compare_calu.py`

**Read in part:**
- `_review/round2.diff`
- the TS extractor and `modules.rs`
- `service/config.rs`
- other tests

**Not read:**
- `service/layout.rs`, `service/rust.rs`, `attributes.rs`, `main.rs`, `protocol.rs`
- `codalu_tools.py`
- `ADDING_A_LANGUAGE.md`
- the remaining tools
- most of `NOTES.md`

Nothing was built or run, and nothing outside this directory was inspected.
