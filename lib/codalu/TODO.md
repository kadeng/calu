# Codalu handover

Codalu finds code that might rely on a changed function, method or class.
It's intended to help Calu decide whose promises need checking again.
Today you can build the worker on its own and compare its answers with
Calu's search offline. Calu still uses the existing search for enforcement.
**Keep it that way while known calls can disappear without a review or a
coverage gap.**

Start with [the backup example](README.md#your-first-lookup) to see a
query. [DESIGN_FINAL.md](DESIGN_FINAL.md) describes the worker and its
boundary with Calu. [REQUIREMENTS.md](REQUIREMENTS.md) records the owner's
decisions, including the later clarification about protocols in R36.

## The two reviews

Gemini 4 Neon and Claude Fable 5.2 (xhigh) independently read the same
tree at Calu commit `85597cc1`. Neither ran it. I checked their main
examples against that revision. In the Calu repository the full reports
and [my comparison](../../agent/records/notes/codalu-review-comparison.md)
are under `agent/records/notes/codalu-*-review-2.md` and
`agent/records/notes/codalu-review-comparison.md`. The rest of this file
can be used without that checkout.

- **Both** found that a real use of a protocol could disappear while a
  test still passed. They also found missing constructor and PyO3 calls,
  excessive work for `__call__` and problems with dependency discovery.
  Both support limited Python measurements and advise against enforcement.
- **Fable** gave the clearest order of work and the most useful test for
  closing a finding. It also caught false exclusions after `None`
  initializers, Rust impl bodies skipped by the parser and blanket impls.
- **Neon** supplied more regression cases. These include spread arguments,
  callable decorators, an override chosen through a base, multiple traits
  with the same method and a renamed PyO3 class in a different file from
  its constructor. Some cases retained a different review site or a gap.
  Always check the particular caller as well as the totals.

Keep Python first for measurements. Keep testing TypeScript, Rust and
the requested library integrations. There's no evidence yet for dropping
the optional type experiment, excluding all imported calls, or promising
a particular speedup from caching.

## Regression fixed in this checkpoint

```python
from dataclasses import dataclass
from typing import Protocol

class Drawable(Protocol):
    def draw(self) -> None: ...

class Circle:
    def draw(self) -> None: pass

@dataclass
class Frame:
    item: Drawable

def show(d: Drawable): d.draw()
def render(f: Frame): f.item.draw()
def main(): render(Frame(Circle()))
show(Circle())
```

Index this as `m.py`. Delete only the last line in an overlay. At the
reviewed revision, `changes` removed the obligation between `m.Circle.draw`
and `m.Drawable.draw`. Both calls were then `unknown` with `review: false`.
The generated constructor still accepts a circle as a drawable. A confirmed
conflict must stay open. The current worker retains two witnesses before
the edit and one afterwards. Run `test_dataclass_keeps_the_last_witness`
in [test_exclusions.py](tests/test_exclusions.py) to check both views.

Keep these rules when changing the resolver or connecting Calu.

1. A matching name alone creates no obligation. A loss of coincidental
   compatibility can warrant a warning. A declared relationship, an actual
   transfer or a documented promise binds. Passing a value declared as
   `Shape` binds all shapes that can arrive, including subclasses added later.
2. One implementation and one declaration need one verdict. Keep every
   witness. An unresolved input belongs at the place that supplied the
   value. Don't put a finding on every call through the interface.
3. Calu judges meaning and knows the edit order. Flag the edit that broke
   the agreement once. `conflict_unit` can suggest a unit for a single edit.
   A batch can require history. Accept either repair, restoring compatibility
   or removing every incompatible use, while honoring independent promises.
4. Calu's checker reads prose. When prose is the only evidence, suggest a
   test exercising the promised role. The worker can't infer such a promise
   from a method name. See [the evidence tests](tests/test_protocol_evidence.py).

## Work in order

### 1. Make lost uses observable

- [x] Require a reviewable site or a live obligation in the Python trace
  comparison. Keep convention checks distinct. Include module-level calls
  and distinguish expressions sharing a line when the runtime provides
  positions. See [the client tests](tests/test_client.py).
- [x] Connect generated Python dataclass initializers and `field(default_factory=...)`
  to protocol checks. Test the surviving witness above, inherited fields,
  keyword-only arguments and `init=False` fields. Dynamic decorator options
  and custom field helpers still need separate tests.
- [ ] Start with [test_indirect_inputs](tests/test_exclusions.py). Check
  `emit = show` followed by `emit(Circle())`, and `s.run(Circle())` on an
  untyped receiver with a matching project method. Assert the actual pair or a reviewable input.
  A guessed receiver mustn't create a binding.
- [ ] Extend [transfers.rs](crates/codalu-core/src/resolve/transfers.rs)
  for non-first `*args` and `**kwargs`, list accumulation, `+=`, dictionary
  updates, `yield`, callbacks passed to `partial` or `submit`, and nested
  Hydra targets. Include calls outside the judgement scope. Expose missing
  evidence without sending out-of-scope owners to the reviewer.
- [ ] Keep a required member visible after deletion, including callable
  classes. Check inherited defaults before treating a member as absent.
  Preserve the edited callee in a witness for a changed method parameter,
  field, initializer or base. Test both repairs and one remaining witness.

### 2. Stop excluding possible Python callers

- [x] Index `ChangeQueue[str](...)` for `ChangeQueue.__init__`. Keep
  indexed callback tables and custom class subscription behavior separate.
  See [test_python_values.py](tests/test_python_values.py).
- [ ] Check `self.mail = None` followed by `job.mail = Mailer()` in another
  function, `global`, `nonlocal`, and an optional import with a `None`
  fallback. Keep genuine optional unions precise. Check a `dict` subclass
  overriding `get` and a second conditional override through a base.
- [ ] Cover `map(Point, rows)`, imported generic aliases, fields typed
  `type[Point]`, `field(default_factory=Point)`, callable decorators,
  metaclasses and functors passed to library functions. Require the caller
  or the code that selected the implementation. A row in the wrapper's
  own body doesn't account for the caller.

### 3. Measure real changes and cut unnecessary work

- [x] Replay 36 Calu edits with [compare_history.py](tools/compare_history.py).
  The first run with the generic constructor fix found 568 review owners
  versus roughly 705 enclosing units in the word search, summed over new
  versions. There were four lookup budget gaps per view and **zero**
  obligations in this sample. Inspect the 259 unmatched and 131 excluded
  word positions before drawing conclusions about recall or cost.
- [ ] Reproduce the remaining trace failure with `check_trace.py --expanded`
  on Calu `6b385ef3` and Python 3.14.7. All 98 selected tests passed.
  Of 644 distinct observed calls, 552 matched `reaches`, 10 reviewable
  `unknown`, 4 `covered` and 25 a convention. The remaining 53 all target
  `__annotate__` during module loading. The command still exits 1. Distinguish
  compiler-generated annotation functions from project definitions and
  report generated frames separately. Don't filter by name alone. The
  earlier `MemoryJudgeCache` and `SearchIndex` misses now have witnesses.
  The test scope includes `calu/refindex/__init__.py` for the re-export.
- [ ] Expand the trace beyond nine files. Include explicit protocol cases,
  re-exports, removed definitions, constructors and common methods in the
  replay. Count distinct owners, obligations, unknown reasons, gaps,
  p50/p95 timings and actual model requests separately. A lower owner
  count can also mean a lost caller.
- [ ] Profile `View::impact` in [resolve.rs](crates/codalu-core/src/resolve.rs).
  On Calu `6b385ef3` the reviewed binary took 9.36 s and returned 4,284
  owners for `calu.run.Console.__call__`. Measure candidate collection,
  receiver lookup and selectors separately. Reuse repeated lookups within
  a query. Keep untyped holders, forwarded arguments and shadowed imports.
  Split candidate collection from classification as tests permit.
- [ ] Measure one-file updates separately from history replay. A blank line
  took 1 ms but a body edit took 433 ms. Narrow invalidation for changed
  site indices and imports. Verify against a fresh process. R42 targets
  for Calu include a cold build under 1 s, a one-file update under 10 ms,
  typical queries under 20 ms and common names under 500 ms.
- [ ] In [dependencies.rs](crates/codalu-cli/src/service/dependencies.rs),
  load referenced declarations on demand and test real stdlib and stub
  roots. Distinguish missing declarations from unrelated imports. Check
  which gaps prevent refresh. Package scans can support a negative answer
  only with evidence of absence across the environment. One dependency
  can forward a value to another. Preserve direct and traced evidence.

### 4. Keep the other adapters useful

- [ ] **Rust**. Keep calls inside `impl Render for &Circle` and other
  non-path impls or report a gap. Check blanket impls and retain the trait
  in `<X as B>::run(x)` when `A` and `B` both define `run`. Test both one
  file and separate modules. Don't bind each method to both traits.
  Revisit explicit calls such as `Config::default()` when a convention
  leaves application behavior open. Keep macro bodies conservative.
- [ ] **PyO3**. Link `#[pyclass(name = "Model")]` to a separate
  `#[pymethods]` block. Test `native.Model()`, `model(x)`, Python aliases
  and Hydra paths against the Rust constructor and callable. Compare
  qualified results and unresolved name hits on a disposable trading
  checkout. A name match alone can't prove extension registration.
- [ ] **TypeScript**. Check `tsconfig` path mappings and renamed imports.
  The import of `save as persist` survived the test, but the call to
  `persist()` didn't. Add structural aliases and typed properties. The
  tested calls remained reviewable without a binding.

### 5. Validate integration before changing enforcement

- [ ] Run alongside Calu's broad search in track mode. Supply the last
  judged contents, project roots, analysis and judgement scopes. On a
  timeout, worker failure or gap, keep the existing search available.
  Verify edit order, warning behavior and one finding per broken agreement.
  Avoid certifying any scope with unexplained runtime or corpus misses.
- [ ] Measure the benefit of optional type hints and lint suggestions.
  Persistent caches, broad framework rules and further languages can wait
  for evidence from real misses. Test on macOS when available. Linux
  memory reporting is optional. No cross-compilation is required.

## Reproduce from a checkout

Run these commands in `lib/codalu`. The first group works without Calu.
At this checkpoint 352 Python tests and 21 Rust tests passed, along with
Clippy, Rustdoc, formatting and Ruff. The Calu trace below is separate.

```sh
cargo build --release --locked
export CODALU="$PWD/target/release/codalu"
cargo test --workspace --locked
python3 -m unittest discover -s tests
cargo clippy --workspace --all-targets --locked -- -D warnings
RUSTDOCFLAGS="-D warnings -D missing-docs" cargo doc --workspace --no-deps --document-private-items --locked
```

The next group needs Calu's Git history and development environment
with the project installed.
`check_trace.py` runs tests in the selected trusted checkout. The history
tool reads old revisions as data and reports one JSON object per edit.
Use a fresh file for the report.

```sh
python tools/check_trace.py --root ../.. --expanded
report=$(mktemp)
python tools/compare_history.py --start 6b385ef3 --count 36 > "$report"
printf 'History report in %s\n' "$report"
```

For each fix, use [Scenario.compare](tests/scenario.py) to compare old
and new answers across disk refresh, overlay and restart. Check the
specific owner, position, review flag, witnesses and gaps. The
[language guide](ADDING_A_LANGUAGE.md) explains the adapter interfaces,
common failure modes and sample tests.
