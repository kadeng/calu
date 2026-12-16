# Adding a language to Codalu

Try this edit in the language you're adding. A client imports `send` as
`publish`. We switch the implementation of `send` from local to remote
storage. Which line in the client should someone read again?

```text
before   app.run -> publish() -> facade.send -> local.save
after    app.run -> publish() -> facade.send -> remote.save
```

In [the TypeScript test](tests/test_typescript_projects.py), the only
change is in `facade.ts`. The client, both implementations and even the
text of the call stay the same.

```diff
-export { save as send } from "./local.js"
+export { save as send } from "./remote.js"
```

Write the equivalent of `test_reexports` first. If the language has no
re-exports, redirect an import or swap a base class. Start with two files
and a direct call if the worker doesn't even recognize the extension yet.

Use [Scenario.compare](tests/scenario.py) to run the edit. It takes the
original files, replacements by path (`None` deletes a file), and the
qualified targets to query. Here's what the TypeScript example should prove.

```python
result = self.compare(
    files,
    {"facade.ts": 'export { save as send } from "./remote.js"'},
    ["local.save", "remote.save"],
)
self.assertTrue({"local.save", "remote.save"} <= set(result.diff["candidates"]))
self.assert_calls(result, "local.save", [("app.run", "reaches")], old=True)
self.assert_calls(result, "remote.save", [("app.run", "reaches")])
```

If you only test the new destination, you can lose the people who relied on
the old one. Also try deleting the replacement. The old call still matters,
and an unresolved export should leave a gap where the import chain broke.
Check both the site and the gap. An `unknown` site by itself tells you
nothing about clients that the broken link made impossible to find.
Python package initializers have a dedicated check for missing exports.
Test an ordinary forwarding module as well. [The alias resolver](crates/codalu-core/src/resolve/exports.rs)
looks for another module importing or calling the public name. A local
assignment alone doesn't tell you whether anyone else relies on it. When
two conditional branches assign different functions, keep both destinations
and test an edit that changes only one of them.

## Where the code goes

Use paths relative to this directory. The worker is a Rust binary. There
isn't a language trait to implement or a registry to update. Each adapter
exposes ordinary Rust functions and produces the same [Facts](crates/codalu-core/src/lib.rs).

```text
raw bytes -> decode -> parse -> Facts for one file
                                  |
             project roots + all paths in this view
                                  |
                                  v
                      files with linked imports
                                  |
                           View::build / refresh
                                  |
                    changes(old, new) -> impact(...)
```

| Task | Where to start | What to check |
| --- | --- | --- |
| Pick a parser | [Workspace](Cargo.toml), [requirements](REQUIREMENTS.md) R19, R30 and R45 | Try the grammar on real files and half-written edits. Check spans, dialects, memory and failure behavior. Use a Rust parser, keep the adapter under MIT and avoid Affero dependencies. If you need compiler help, measure it on a point query with the exact overlay contents. |
| Add the crate | `crates/codalu-<language>/Cargo.toml`, workspace `members` and `workspace.dependencies`, [CLI dependencies](crates/codalu-cli/Cargo.toml) | Depend on `codalu-core`. Keep parser types private to the adapter. Pin the parser version as the other crates do. Run Cargo to update `Cargo.lock` before testing with `--locked`. |
| Survey parsing | [main.rs](crates/codalu-cli/src/main.rs) | Update help, `Language`, `parse_options`, `language_of`, `parse` and the language list in `parse_check`. Use `check` for the survey. Verify `codalu --help` and `codalu parse-check --only LANG PATH`. |
| Index files | [service.rs](crates/codalu-cli/src/service.rs) | Wire `supported`, `dialect`, `module` and `parse`. A new extension otherwise risks falling through to TypeScript. Test a real disk open and a file created only in an overlay. |
| Resolve imports | [layout.rs](crates/codalu-cli/src/service/layout.rs), [TypeScript linker](crates/codalu-typescript/src/modules.rs) | Give each path a module name relative to its source root. Add a linking pass if file syntax alone can't determine an import. Run it after discovery, before building the view. Revisit `Layout::restore_links` when the inputs to linking change. |
| Resolve calls | [resolve.rs](crates/codalu-core/src/resolve.rs), [types.rs](crates/codalu-core/src/resolve/types.rs), [transfers.rs](crates/codalu-core/src/resolve/transfers.rs) | Follow a site through `View::impact`, then check `callees` in the other direction. Check how the language chooses overrides and supplies interface implementations before sharing an existing dispatch rule. |
| Expose the result | [protocol.rs](crates/codalu-cli/src/protocol.rs), [client](python/codalu.py), [benchmark](tools/benchmark.py) | Ordinary adapters reuse the wire format. If a new option is needed, check the request types, validation, view identity, `codalu schema` and client tests together. Update the benchmark's file list and edit generator. Package scanning has its own extension list. |

A parser survey only tells you whether the grammar accepted the file. It
doesn't visit declarations, connect imports or decide which call to review.
For example, parsing `facade.ts` tells us nothing about whether `./remote.js`
can resolve to `remote.ts` in the new view.

Even an empty survey or one with syntax errors can exit successfully. Use
`--jsonl` and check the file count, language and outcome of each row. Put
the report outside the source tree. The survey respects ignore rules by
default. Worker views use the explicit scopes in `open`.

For another extension of an existing language, reuse its crate. Search for
the old suffix in the worker, the shared resolver, [dependency discovery](crates/codalu-cli/src/service/dependencies.rs),
client and [optional type tools](python/codalu_tools.py). For example,
recognizing a Python dialect in the parser doesn't automatically give its
methods Python's lexical scope rules. Check which optional tools actually
accept that dialect before enabling them.

## What the adapter owns

Start a successful extraction with `Facts::new(text)`. Unit zero represents
the module. Use the parser's spans in that same decoded UTF-8 buffer,
with inclusive starts and exclusive ends in bytes. Check that offsets fit
in `u32`. A character column from a diagnostic needs conversion before it
can identify a site. Put a multibyte character on the same line before a
call, then check the slice the reply points to.

- Call `Facts::define` for each reviewable declaration, parents before
  children. Fill in the file-local name, kind, full range, signature, docs,
  parameters, return type, decorators and bases where applicable. Use the
  returned index. An overload can join the preceding group and repeated names
  can acquire a suffix such as `#2`. Check that sibling ranges don't overlap.
- Call `Facts::site` for uses. It also records the final spelling in
  `Facts::uses`. Pushing directly onto `sites` leaves reverse lookup blind.
  The site's `owner` answers “who needs review?” Its `scope` answers “where
  does this name come from?” An inline callback often shares its owner's
  review but binds its own arguments. Use `local_scope` and restore the
  previous scope after the callback.
- Match `SiteKind` to the operation. Distinguish a call from a reference, a
  getter read from a setter write, and an alias from a plain import. A
  compound update can trigger two accessors. Keep arguments in source order.
  For `Assign` and `Return`, argument zero holds the expected type. For
  `Store`, it holds the destination. The transfer code reads those slots.
- Record imports with `alias`, type evidence with `bind`, and narrowing
  tests with `guard`. Keep alternative assignments, including the unknown
  branch. The current resolver uses `?` for an unknown type and `=expression`
  for a value to resolve later. Check `Lookup::infer` before introducing a
  new spelling. A type annotation alone isn't a runtime call.
- Finish successful extraction with `Facts::finish(text)`. It computes each
  unit's own text hash. Editing a method body should leave its siblings
  alone. If parsing fails, use `Facts::broken(current_text, reason)`. The
  worker needs word hits from the new, incomplete text and a coverage gap.

Keep only owned syntax in `Facts`. Two worktrees can share the same bytes
and resolve the same import differently. Store destinations in the view's
`File.links` and `File.star_exports`. Include every grammar switch in
`dialect` so the syntax cache can't confuse two parses of identical bytes.
When adding a fact that can change a lookup or obligation, check the reuse
conditions in `View::refresh`. Compare against a cold build after an edit
that changes just that fact.

## Where the three adapters differ

### Python

[Python decoding](crates/codalu-python/src/lib.rs) runs before
[the visitor](crates/codalu-python/src/extract.rs) asks Ruff to parse a
module or a stub. A default argument runs when the
function is defined. A call in its body runs later. The two sites can have
different owners even when both spans fall inside the function definition.
Look at `Collector::visit_stmt` and the test for defaults in
[test_worker.py](tests/test_worker.py).

Python also has calls with no method name in the source. In `with pool() as
x`, record entry and exit, then use the entry result for `x`. A generator
wrapped with `contextmanager` exposes the yielded type. A loop over
`tuple[A, B]` can reach both types. Only positional unpacking gets to pick
one. The [value tests](tests/test_python_values.py) catch both mistakes.

Separate three kinds of indirect calls. A functor's `__call__` has call
sites. A [language convention](tests/test_conventions.py) such as `__len__`
has one obligation per implementation. A [library rule](tests/test_python_ecosystem.py)
can connect `model(x)` to a PyTorch module's `forward`. An override of
`__call__` can bypass it, and runtime hook registration can change the
outcome. Keep that uncertainty visible. A library name alone is weak
evidence when a local declaration shadows it.

Two examples came from tracing Calu's tests. A dataclass constructor can
call `__post_init__` on a subclass, even if the subclass has no decorator.
The generated initializer has to know about the hook when it is created.
A manual initializer controls its own calls. In `SCENARIOS[name]()`, the
literal dictionary supplies possible callbacks, but the contents can
change. [The resolver](crates/codalu-core/src/resolve/indirect.rs) keeps
those calls as `unknown` and the registrations as separate references.
Test both endpoints. An edit can redirect a callback without changing its
definition or the function that invokes it.

### TypeScript and JavaScript

[The Oxc visitor](crates/codalu-typescript/src/extract.rs) uses lexical
information to distinguish value references from type-only syntax. An arrow
assigned to a named constant can be a review unit. An inline arrow passed to
`forEach` needs its own parameter scope even if the surrounding function owns
the call. Check optional chains, destructuring and compound updates against
the [program tests](tests/test_ts_programs.py).

Oxc resolves module paths against an in-memory filesystem built from the
view. A deleted file must disappear even if it still exists on disk.
Test `.js` imports of `.ts` files, default and namespace imports, wildcard
exports and ambiguous names. The current linker doesn't use package
metadata or `tsconfig` path mappings.

Structural interfaces need evidence. Two classes can both have `close`.
Passing one of them to a parameter typed as `Closeable` can bind its
`close` to the interface. A matching method name on the other class
creates no obligation. It also doesn't rule out the call. A generated
constructor or an assignment through a callback can supply the second
class without a visible hand-over. A call through the interface stays
`unknown` with `review: false` for a class with no known relationship.
If the input has unknown type, keep its origin for review. Check both the
[obligations](tests/test_typescript_projects.py) and the
[cases where we must keep a caller](tests/test_exclusions.py).

Test what happens when a project starts relying on that relationship.
[The Shape example](tests/test_protocol_evidence.py) passes a value
typed as `Shape` to a parameter typed as `Drawable`. The obligation
extends to every subclass. Even 300 such uses give one question about
`Circle.draw` and `Drawable.draw`. Keep the witnesses so the reviewer
can cite one and locate the edit that introduced a conflict. Delete the
method while leaving the uses in place. The class must still supply it.

### Rust

[The Rust visitor](crates/codalu-rust/src/lib.rs) uses `syn` and
`proc_macro2` spans. It represents structs and traits as classes, collects
explicit implementations and attaches their bases after the walk. An
`impl` can precede its type. When they live in separate files,
[`link_impls`](crates/codalu-core/src/resolve/exports.rs) resolves the
type and trait in the module containing the implementation. Keep the
source ID for the method so the reviewer can find its body. Test moving
a block across files without touching the call sites.

Codalu doesn't load a Cargo workspace or expand macros. A call inside
`assert!(save())` still leaves a `macro` site for `save`. Keep it
`unknown`, since `stringify!(save())` contains the same tokens and
doesn't make the call.

A local value can have the same name as a module. In
`let id = id::pack();`, the initializer names a path. In `id.pack()` the
receiver is a value. Record `Access::Path` or `Access::Method` when the
syntax decides this. Preserve `Access::Unspecified` in a language where
either interpretation is possible. Check [the Rust cases](tests/test_rust_programs.py)
for module trees, trait objects, generic bounds and closure scopes. The
shared transfer pass skips Rust files because explicit trait implementations
supply the relationship.

Try a crate where a function and a module share a name, and a library
with both a binary and an integration test. Trace the roots and explicit
`#[path]` imports through [Rust file linking](crates/codalu-cli/src/service/rust.rs).
Check that a missing module or a computed `include!` path leaves a gap.
For `#[serde(default = "one")]`, the only client of `one` might be a
generated deserializer. [Attribute lookup](crates/codalu-rust/src/attributes.rs)
keeps the literal as a possible callback. Compare that with a field
rename, which selects a data key. The [Rust binding tests](tests/test_rust_bindings.py)
also show why a local trait called `Clone` needs different treatment from
a standard trait imported under an alias.

## Cross-language bindings

If a project ships an extension, look at how clients actually import it.
Search the calling language for a few exported names, then compare the
file and line of each use with `impact`. A missing call can be a binding
library convention that neither parser knows.

For example, which two Rust units should a reviewer check for the call
to `Train()` below?

```rust
#[pyclass(name = "Model")]
struct PyModel;

#[pymethods]
impl PyModel {
    #[new]
    fn create() -> Self { PyModel }
}
```

```python
from native import Model as Train

def fit():
    return Train()
```

A search for either `PyModel` or `create` misses the caller. PyO3 gives
the class the Python name `Model` and uses `create` as its constructor.
The Python import gives the same class a third name. Check that both
the class and the constructor report `fit` as a possible caller. See
[the PyO3 adapter](crates/codalu-rust/src/pyo3.rs) and
[its mixed-language tests](tests/test_pyo3.py). The attributes alone
don't tell us which binary Python loaded or whether
it registered this class. Keep the sites `unknown` and say why.

Consider a library-specific rule when several projects use the same
convention and you can read it from source. Put the syntax in the
adapter for the implementation language. Pass the public spelling,
client language and operation to the lookup code. Don't give a
Python-only name to unrelated Rust uses. Treat code generated at
build time as a limit unless you have evidence in the indexed files.

Test at least one public rename, an import alias, a constructor with
a different name, and separate property reads and writes. Include
unrelated code with the same name, a library client that loads its
module dynamically and an edit that removes an export. Compare both
views. If an export change leaves the implementation untouched,
`changes` still needs to nominate it. Check a real project against an
independent list of call sites. Counting matches alone can hide a miss
when an unrelated caller has the same spelling.

## How to tell whether a lookup is right

Follow one call in both versions. Use `outline` to verify the module, local
ID and span. If the target is right but a caller is missing, inspect
`Facts::uses` for every spelling along the import chain. If the site is
present with the wrong answer, inspect receiver types, base order and
transfer witnesses. `changes` must also nominate the destination of a
redirected binding even when its own text didn't change.

For a change to `Circle.draw`, test these four outcomes separately.

| Caller | Expected evidence |
| --- | --- |
| A concrete `Circle` calls `draw` | `reaches` with the caller's owner and location |
| A `Shape` can dispatch to `Circle.draw` through `Shape.draw` | `covered` and a witnessed obligation from `Circle.draw` to `Shape.draw` in the same view |
| A known unrelated type calls its own `draw` | `ruled_out` with the reason the target can't run |
| A receiver has no useful type or an unknown branch | `unknown` with the cause and any available origin |

Across alternatives the order is `reaches`, `unknown` needing review,
`covered`, `unknown` relying only on a declaration, then `ruled_out`.
Keep the obligations even when another arm wins. Test a caller
that explicitly narrows `Shape` to `Circle`. It may rely on the concrete
implementation, so it needs review. With `selectors=True`, also check the
code that chose `Circle` for an open contract.

## Cases worth keeping

Use the smallest project that reproduces each failure. Include the negative
case that would catch an overconfident answer. Pick the rows that apply to
the language and record unsupported behavior in the README.

| Change or use | What can go wrong |
| --- | --- |
| Rename, remove or move a definition. Edit a nested body or just its documentation. | The parent absorbs a child's edit, a removed target loses its callers, or the worker keeps stale locations. Check both `unit` and `changes`. |
| Swap a re-export, then try a missing symbol in an existing module. | The new module parses but the old binding disappeared. Follow aliases through a second module and a client. See [package exports](tests/test_package_exports.py). |
| Give two projects the same module name. Move a file across source and test roots. | Imports cross project boundaries or analysis-only files appear as review owners. Include a dependency used by only one project. See [layout tests](tests/test_layout.py). |
| Pass a function, a bound method and an inline closure to a higher-order function. | A parameter shadows the imported function. The caller that selects a callback matters even when the invocation inside the library can't be resolved. Include a wrapper that changes the return type. |
| Change a base or an interface. Pass an implementation through a field, argument, return or collection. | A subclass inherits an obligation or its own override replaces one. Remove one of two witnesses and verify the surviving obligation. Repeat with an unknown provider. |
| Use an accessor, overload, constructor through a value or implicit protocol. | A write can select a different definition from a read. Spreads and defaults can invalidate arity assumptions. Include a user override of the usual library path. |
| Use a literal qualified name, a short name in a lookup and the same word in prose. | Only the qualified name gives a definite reference. A dynamic lookup may need an unknown site. Ordinary prose shouldn't add review work. |
| Leave a new call in a syntax error, then repair it. Add Unicode, CRLF and identical spellings on one line. | The parser returns a partial tree, spans point to the wrong occurrence or an earlier successful parse justifies a false exclusion. Check the text under the span, gap and recovery. |
| Change a file twice during review. Keep the size and timestamp fixed. | The last judged version is A even after B arrives. Compare A with C. Test disk refresh, full hashing and a worker restart. |

## Before handing it over

Document the crate, each module, classes, functions, methods and tests.
State the intent, preconditions, side effects, failure behavior and return.
For Rust, use `//!` for module docs and `///` on declarations. List each
named argument except the receiver in order under `Args:` as
``- `name`: meaning``. Describe an explicit result under `Returns:`. The
[contract test](crates/codalu-rust/tests/contracts.rs) checks the names.
A reviewer still needs to be able to tell what a correct implementation
would do from its contract. Python uses Google-style docstrings and
[its own check](tests/test_contracts.py).

Run from the directory containing this guide. Build the release worker
before the Python tests so an old executable can't mask a regression. If
you set `CARGO_TARGET_DIR`, set `CODALU` to the absolute path of that
build's worker. The tests and benchmarks otherwise use `target/release/codalu`.

```sh
cargo fmt --all --check
cargo clippy --locked --workspace --all-targets -- -D warnings
RUSTDOCFLAGS="-D warnings -D missing-docs" cargo doc --locked --workspace --no-deps --document-private-items
cargo test --locked --workspace
cargo build --locked --release
python3 -m unittest discover -s tests
```

`Scenario.compare` checks overlays, disk refreshes, cold builds and a restart
with the original files reconstructed. It compares the full answers after
removing timings. Assert the actual callers too. Four identical wrong answers
will pass an equality check.

For a repair, `changes` and `impact` include gaps from both views. Check
`result.bindings[True]["coverage_gaps"]` for the original and
`result.bindings[False]["coverage_gaps"]` for the repaired version. A gap
from the old file should still be visible in the comparison.

For runtime evidence, use [test_runtime.py](tests/test_runtime.py) as a
pattern. Execute a small fixture you control outside the worker. Record the
caller, line and callee before supplying any observations to `impact`.
Check each missing call and every observed `ruled_out` result. A convention
obligation may explain why a special method has no sites. A callback stored
in a table can have a visible registration and an unresolved invocation.
Report those separately so a good registration match can't hide a missing call.

Finally run [benchmark.py](tools/benchmark.py) on a disposable copy of a
real project with a known caller. It copies supported files and changes only
its copy. Measure cold indexing, unchanged refresh, overlay and disk edits,
common and uncommon names, peak memory where available, unknown causes,
gaps and distinct review owners. Compare with R42 in [the requirements](REQUIREMENTS.md).
Report which tools and dialects actually ran, including skips. An adapter
can be useful for tracking while the enforcement gate in
[the design](DESIGN_FINAL.md) remains open.
