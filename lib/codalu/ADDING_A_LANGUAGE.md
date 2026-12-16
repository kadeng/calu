# Adding a programming language to Codalu

Codalu finds code that might need another review after an edit. Calu uses
that information to check whether the code still does what its name and
documentation say. You can also run Codalu on its own to find callers.

This guide is for an engineer adding support for a language to the Rust
worker. You'll need to know how the language resolves names and calls.
You can work through the examples without installing Calu or setting up
a database. All paths and commands below start in `lib/codalu`.

Suppose your project contains a library written in a language Codalu
doesn't read. Someone changes `save` so it sends a copy to a server.
A function in another file still promises to keep its data on the machine.
You'd like the reviewer to see that function, even if it imports `save`
under another name.

Codalu skips unsupported file types. Once you add an **adapter**, the
worker can read those files, find the definitions and follow calls between
them. A text search for `save` is useful when parsing fails. It won't
find a caller that knows the function only as `publish`.

If you only need another extension or dialect of a language we already
read, start with its existing adapter. Follow the file selection and cache
steps below, then run its caller tests with the new extension.

## Code map

The worker reads a set of files as one snapshot, called a **view**.
An unsaved edit can replace a file in a view while the original file
remains on disk. We keep both views so we can compare the same caller
before and after the edit.

```text
one file                              whole checkout

source bytes  ->  adapter  ->  Facts  ->  link imports  ->  View
                              ^                            |
                         syntax only              definitions and callers
```

There's no Rust trait to implement. Each language crate exposes a few
functions. The main interface is the [`Facts` struct](crates/codalu-core/src/lib.rs)
that `extract` returns for one file. The worker owns the files and calls
the adapter. The shared resolver works on the resulting view.

| File | Responsibility |
| --- | --- |
| [`Cargo.toml`](Cargo.toml) and [`crates/codalu-cli/Cargo.toml`](crates/codalu-cli/Cargo.toml) | Register the adapter crate and its dependencies. |
| [`crates/codalu-cli/src/main.rs`](crates/codalu-cli/src/main.rs) | `parse-check` calls the adapter's `check` function to survey syntax support. |
| [`crates/codalu-cli/src/service.rs`](crates/codalu-cli/src/service.rs) | `supported`, `dialect`, `module` and `parse` decide which files the worker indexes and call `extract`. `Snapshot::read` assembles a view. |
| [`crates/codalu-core/src/lib.rs`](crates/codalu-core/src/lib.rs) | `Unit` describes a definition. `Site` describes one use. `Facts` holds both, together with imports and type information. |
| [`crates/codalu-cli/src/service/layout.rs`](crates/codalu-cli/src/service/layout.rs) | `Layout` assigns files to projects and source roots. Language-specific linkers can then resolve imports against those files. |
| [`crates/codalu-core/src/resolve.rs`](crates/codalu-core/src/resolve.rs) | `View::build` and `refresh` connect the files. `changes` identifies affected definitions, `impact` finds their users and `callees` follows calls in the other direction. |

A **unit** is something Calu can review on its own, such as a function,
method or the top-level code of a module. A **site** is a place in the
source where code might use a unit. Each site has an owner. If `run`
calls `publish` twice, we want both locations so a reviewer can inspect
them, but only one review of `run`.

## An example from the TypeScript adapter

The [re-export test](tests/test_typescript_projects.py) has four files.
Both `local.ts` and `remote.ts` export a function called `save`.
The other two files give it new names.

```typescript
// facade.ts
export { save as send } from "./local.js"

// app.ts
import { send as publish } from "./facade.js"
export function run() { publish() }
```

Change the export in `facade.ts` to point to `"./remote.js"`. Neither
implementation changed. Neither did `app.ts`. Yet `run` now calls a
different function.

```text
old    app.run  ->  publish()  ->  facade.send  ->  local.save
new    app.run  ->  publish()  ->  facade.send  ->  remote.save
```

You can run just this test. We use the Python standard library to drive a
real worker process. The test creates its own temporary project.

```sh
cargo build --locked --release
export CODALU="$PWD/target/release/codalu"
export PATH="$PWD/target/release:$PATH"
python3 -m unittest discover -s tests -p test_typescript_projects.py -k test_reexports
```

Here's how to follow the example in the source.

1. [`extract`](crates/codalu-typescript/src/extract.rs) asks Oxc to parse
   `app.ts`. The visitor records the function `run`, a call whose spelling
   is `publish`, and the import that introduced that name. The source
   alone can't tell us which file supplies `"./facade.js"`.
2. [`link_modules`](crates/codalu-typescript/src/modules.rs) gives the Oxc
   resolver an in-memory filesystem containing the view's paths. It can
   resolve the `.js` import to `facade.ts`. The linker attaches the result
   to the file in this view. The new view can reuse the syntax of `app.ts`.
3. [The shared alias resolver](crates/codalu-core/src/resolve/exports.rs)
   follows `publish` through `send` to the selected `save`. The module name
   turns the file-local `run` into the ID `app.run`.
4. `changes` includes **both** `local.save` and `remote.save` in
   `candidates`. When we ask `impact` about the two targets, it reports
   a call owned by `app.run` that reaches `local.save` in the old view
   and `remote.save` in the new one.

If your language doesn't have re-exports, try changing an import or a base
class instead. You want a test where an edit in one file changes the meaning
of code in another.

## Choosing an existing adapter to follow

The three adapters share the unit and site format. They get their evidence
from different places.

**Python** is a useful example for languages with runtime binding.
[The Python crate](crates/codalu-python/src/lib.rs) decodes the source
before [the Ruff visitor](crates/codalu-python/src/extract.rs) reads it.
In `def send(client=connect()): ...`, the call to `connect` happens when
Python defines `send`. A top-level definition makes that call part of module
execution. A call in the body belongs to `send`. The visitor keeps the
scope used for lookup separate from the owner that needs review.

**TypeScript and JavaScript** illustrate module resolution and structural
interfaces. Oxc helps distinguish a type name from a value. In
`items.forEach(x => x.close())`, the arrow parameter has its own scope,
but we review the enclosing function. A named function assigned to a
constant can have its own unit. The current linker handles relative module
paths and barrel exports. Package metadata and `tsconfig` path mappings
remain outside it.

**Rust** is the example to read when a type and its methods can live in
different files. [The syn visitor](crates/codalu-rust/src/lib.rs) records
a struct, its trait and its `impl` blocks separately. [Rust module
linking](crates/codalu-cli/src/service/rust.rs) handles crate roots and
`#[path]`. [`link_impls`](crates/codalu-core/src/resolve/exports.rs)
resolves the type and trait in the module containing the `impl`. The method
keeps the ID of the file that contains its body. Explicit trait
implementations supply evidence that Python and TypeScript often have to
get from assignments or arguments.

## Implementing an adapter

### 1. Pick a small project and a parser

Start with a function and one place that calls it in the same file.
Write down the module name, the two function names and the line that
should appear in the answer. Then move one function to a second file
and import it. Those two examples will let you test parsing and linking
separately.

Try the parser on those examples, a file from a real project and an
incomplete edit. Check which grammar versions it accepts, how it reports
errors and whether you can recover byte ranges in the original text.
The worker must be able to index a checkout without executing its code,
running its build or loading its plugins.

We use Rust parsers and distribute Codalu under MIT. Check the parser's
licence and those of its dependencies. See [the requirements](REQUIREMENTS.md)
R18, R19, R30 and R45 for the constraints on parsers and optional compiler
or language server support.

### 2. Add the crate and run the parser survey

Use [`codalu-python/Cargo.toml`](crates/codalu-python/Cargo.toml) as a
template for `crates/codalu-<language>/Cargo.toml`. Add the crate to
`members` and `workspace.dependencies` in the workspace manifest.
Pin the parser version and add the adapter to the CLI's dependencies.
Keep parser types inside the new crate so upgrading a grammar takes one
adapter change.

Start with `check`. It parses one file and reports syntax problems and
a count or list of definitions. Its signature can vary. The Rust adapter
takes `&str`. The TypeScript adapter also takes `&Path` because the
filename tells Oxc which grammar to use.

In [`main.rs`](crates/codalu-cli/src/main.rs), extend `Language`, the
help text, `parse_options`, `language_of`, `parse` and the language list
in `parse_check`. Run `cargo build --release` to update `Cargo.lock`.
Try the following command with your new language name and source directory.

```sh
report=$(mktemp)
codalu parse-check --only typescript --jsonl "$report" path/to/sources
printf 'Parse report in %s\n' "$report"
```

Read the counts and inspect the rows in the report. A successful exit can
mean the survey found no files, or that it finished reporting syntax errors.
The survey respects ignore rules by default. The index uses the scopes you
pass to the worker.

### 3. Let the worker open a source file

Expose an `extract` function returning `codalu_core::Facts`. For example,
the [TypeScript entry point](crates/codalu-typescript/src/extract.rs) is
`pub fn extract(text: &str, path: &Path) -> Facts`. The worker has already
read the bytes. Use the supplied text. A file in an editor's unsaved
buffer may never have existed on disk.

In [`service.rs`](crates/codalu-cli/src/service.rs), make four decisions.

| Function | Decision |
| --- | --- |
| `supported` | Which extensions should the worker open? |
| `dialect` | Can two files with identical bytes share a parse? For example, `.d.ts` and `.ts` need separate keys. |
| `module` | Which module name does a path have relative to its source root? |
| `parse` | Which decoder and extractor handle these bytes? Add a branch before the TypeScript fallback. |

If decoding or parsing fails, call `Facts::broken(text, reason)`. Pass the
best available text from the current buffer as `&str` and explain the
failure in a `String`. This leaves a coverage
gap and lets Codalu search for words while someone is typing. A previous
successful parse might be missing the very call they just added.

Try `codalu stats path/to/project` and inspect one file with
`codalu query outline path/to/project '{"path":"app.ts"}'`. Substitute
your file's path relative to the project. Check the module name and
`coverage_gaps` before debugging the visitor.

### 4. Record the first definition and call

For the TypeScript line `export function run() { publish() }`, the
visitor needs to record a function called `run` and a call to `publish`.
The worker will add the module prefix later.

1. Create `Facts::new(text)`. Unit zero owns the module's top-level code.
2. On entering a declaration, call `facts.define(unit, text)`. Supply its
   file-local name, kind, byte range and signature. Keep the adjacent docs,
   parameters, result type, decorators and bases when the language has them.
   Save the returned index. Repeated definitions can get a suffix such as
   `#2`, and an overload can join the previous group.
3. At the call, use `facts.site(owner, start, end, SiteKind::Call, "publish", vec![])`.
   Here `owner` is the index of `run` and the empty vector is the argument
   list. This method also puts `publish` in `Facts::uses`, the table that
   makes reverse lookup possible. Pushing directly onto `sites` skips it.
4. Visit nested declarations inside their parents. Restore the previous
   owner and scope on the way out. Finish with `facts.finish(text)` so the
   worker can tell which unit's own text changed.

Use half-open UTF-8 byte ranges in the decoded buffer. To test a conversion
from line and column, put `"é"` on the same line before the call and check
the exact bytes under the reported range. Offsets must fit in `u32`.

The first test should now work. Here's a complete example to adapt in
`tests/test_<language>_projects.py`. Replace the fixture, paths and
expected IDs with the ones you picked in step 1.

```python
"""Exercise the TypeScript worker on a temporary project."""

from scenario import Scenario


class DirectCalls(Scenario):
    """Index a local function and a caller without executing the source."""

    def test_changed_callee(self):
        """Check that editing save leaves run visible in both versions."""
        source = "function save() { return 1 }\nfunction run() { return save() }"
        result = self.compare(
            {"app.ts": source},
            {"app.ts": source.replace("return 1", "return 2")},
            ["app.save"],
        )
        for old in (True, False):
            self.assert_calls(result, "app.save", [("app.run", "reaches")], old=old)
```

[`Scenario.compare`](tests/scenario.py) runs a worker with an in-memory
edit, a disk refresh, a fresh index and a restart that reconstructs the
original files. It compares the full results apart from timings. The
assertion in your test gives the expected caller. All four modes could
otherwise agree on the same wrong answer.

### 5. Connect the files

Move `save` to the second file and import it as `publish`. Record the
spelling used by the importer and the destination it names with
`Facts::alias`. Keep alternatives when two branches can bind the name.
`alias_value` records an assignment such as `publish = save`.

If finding the destination requires other paths, add a linking step in
`Snapshot::read` before `View::build` or `View::refresh`. Follow the
TypeScript example above. Store resolved destinations on `File.links`
and wildcard exports on `File.star_exports`. The same `Facts` may belong
to two views with different answers.

Add the re-export edit from the example. Try a missing export, then restore
it. Check both views for the right callers and the gap in the broken view.
Try two projects with the same module name, and a test that imports an
implementation outside the review scope. The [layout tests](tests/test_layout.py)
show how to pass `projects`, `source_roots`, `test_roots`, `analysis`
and `judgement` to `open`.

Whenever you add evidence that affects a link or a lookup, check
`Layout::restore_links` and `View::refresh`. Change just that evidence
and compare the result with a fresh build. A fast refresh with an old
destination can look entirely plausible.

### 6. Handle methods and values

Start with a variable whose type is written in the source. Record the
annotation with `Facts::bind`. For assignments where you only know the
expression, the [type lookup code](crates/codalu-core/src/resolve/types.rs)
understands `=expression`. Use `?` when you can't tell. Keep both branches
of a conditional assignment, including an unknown branch. `Facts::guard`
records evidence from a narrowing test such as `instanceof`.

A method reference and a call can have different consequences. Someone
can pass `writer.save` to a scheduler that runs it later. Record the
reference at the point of selection. Give a lambda its own parameter
scope with `local_scope` so a parameter called `save` can't accidentally
resolve to the imported function. In a language like Rust, preserve the
difference between `id::pack()` and `id.pack()` with `Access::Path` and
`Access::Method`.

For a change to `Circle.draw`, check these results from `impact`.

| Source | Expected result |
| --- | --- |
| `c.draw()` with `c: Circle` | `reaches`. Review the function containing the call. |
| `s.draw()` with `s: Shape` and a `Shape.draw` declaration | `covered`. Check the agreement between `Circle.draw` and `Shape.draw` once. |
| `x.draw()` with an unknown receiver | `unknown`. Review the use and include the reason. |
| `q.draw()` with `q` known to use only an unrelated implementation | `ruled_out`. Keep the evidence for the exclusion. |

A **covered** call is possible at runtime. Calu can set it aside only
because there's a separate check on the implementation. Codalu calls
that check an *obligation*. Calu decides whether the behavior meets the
promise. A caller that explicitly narrows `Shape` to `Circle` can depend
on the specific implementation, so test it separately.

### 7. Find uses that establish an interface contract

Two classes having a method called `draw` tells us very little. Passing
a `Shape` to `render(d: Drawable)` tells us that a shape supplied there
has to work as a drawable. That includes a `Circle` that overrides `draw`.
The [transfer code](crates/codalu-core/src/resolve/transfers.rs) records
the place where the value entered the interface. Keep call arguments in
source order. For `Assign` and `Return` sites, argument zero is the
expected type. For `Store` it's the destination.

Check the review work as well as the answer. A call on a known interface
can stay `unknown` with `review: false` for an unrelated class. If the test
actually supplies a circle, require a witnessed obligation, a review task
at the uncertain input or an explicit gap. Otherwise the test can pass
while Calu hears nothing about a real use.

[The protocol tests](tests/test_protocol_evidence.py) include 300 uses
of one agreement. Change the implementation, change the declaration and
introduce the first use in separate tests. Each edit can introduce the
same conflict. Removing one use should preserve the obligation while
others remain. Removing the method should leave the reviewer a question
about the class. Also test what happens when a callback's contract leaves
its effects open. `selectors=True` asks for code that chose the callback.

### 8. Add implicit calls and library conventions

Look for small examples where the source never spells the name of the
method that runs. Decide which code a reviewer needs to see before adding
a rule. These examples led to different choices in the existing adapters.

| Example | Treatment in Codalu |
| --- | --- |
| Python `with pool() as client` | Record entry and exit. Use the entry result when looking up methods on `client`. See [Python scenarios](tests/test_python_projects.py). |
| Python `len(x)`, iteration and `copy.copy(x)` | Check the method against the [language convention](tests/test_conventions.py) once. Reserve this for contracts that really cover the behavior a caller relies on. |
| PyTorch `model(batch)` | A known `torch.nn.Module` subclass can reach `forward`. An override of `__call__` can change the route. Registration of a hook doesn't prove it runs on this batch. See [library tests](tests/test_python_ecosystem.py). |
| TypeScript `obj.value++` | A single expression can read a getter and invoke a setter. Test the two definitions separately in the [TypeScript scenarios](tests/test_ts_programs.py). |
| Rust `assert!(save())` | Keep `save` as a possible use. `stringify!(save())` has the same tokens without that call. The worker doesn't expand macros. [Serde attributes](crates/codalu-rust/src/attributes.rs) can name callbacks too. |

The first real runtime tests also found calls through generated Python
dataclass initializers and functions stored in dictionaries. For
`handlers[name]()`, a literal registration gives us a possible function.
The dictionary can change. Test the registration and the eventual call
separately, as in [the value tests](tests/test_python_values.py).

## Cross-language bindings

If a library exposes code to another language, find the public name a
client actually imports. This Rust class uses PyO3 to expose a Python
constructor.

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

Searching Python for `PyModel` or `create` misses `fit`. The
[PyO3 adapter](crates/codalu-rust/src/pyo3.rs) records the exported
name `Model`. The [cross-language lookup](crates/codalu-core/src/resolve/python_exports.rs)
also tries the alias `Train`. Both the class and the constructor should
lead to `fit`. The answer stays `unknown` because the source doesn't
tell us which extension Python loaded.

Look for common binding libraries used with the new language. A rule is
worth considering when several projects use the same convention and you
can read it from source. Include a public rename, an import alias and a
removed export in the tests. Try moving the implementation away from
the class declaration. Check [the PyO3 cases](tests/test_pyo3.py) for
examples of property reads, writes and unrelated names.

Configuration can supply another caller. A Hydra `_target_` can name a
class that no application file imports. Test a fully qualified name
alongside unrelated occurrences of its final word. See
[configuration tests](tests/test_config.py).

## Checking the integration

Run the smallest test for each feature first. When a caller is missing,
use `outline` to check its module and local name. Then inspect `Facts::uses`
for the spelling at the call site and follow the aliases. If the call is
there but points to the wrong method, look at the receiver types, the
order of the bases and the evidence in `bindings`.

Include cases where the same rule would give a wrong answer.

- Rename, move or delete a definition. Edit a nested body and check that
  its siblings stay unchanged. Test two edits arriving before review
  finishes by comparing the original files directly with the final ones.
- Shadow an imported function with a parameter. Pass a bound method
  through a wrapper. Try constructors through a class variable, default
  arguments, overloads, spreads and calls on generic types.
- Try a syntax error, then repair the file. Check gaps in **each** view.
  A comparison still reports the original gap after the repair.
  Keep two occurrences on the same line so a hit on one can't hide a
  miss on the other.
- Compare with a trusted runtime test outside the worker. Record the
  caller, location and target before giving Codalu any observations.
  Investigate every observed call it missed or ruled out. Use
  [the runtime tests](tests/test_runtime.py) as a starting point.

Document each module and callable, including private helpers and tests.
A reader should be able to work out the expected result and side effects
from the contract. Describe each argument, the return value and failures.
The [Rust contract test](crates/codalu-rust/tests/contracts.rs) checks
the `Args:` and `Returns:` sections. Python uses Google-style docstrings
and [its own check](tests/test_contracts.py).

Run the workspace checks and rebuild before testing through Python.
If you use `CARGO_TARGET_DIR`, point `CODALU` at the resulting binary.

```sh
cargo fmt --all --check
cargo clippy --locked --workspace --all-targets -- -D warnings
RUSTDOCFLAGS="-D warnings -D missing-docs" cargo doc --locked --workspace --no-deps --document-private-items
cargo test --locked --workspace
cargo build --locked --release
python3 -m unittest discover -s tests
```

Before proposing the adapter for use, try it on a real project. Extend
[the benchmark](tools/benchmark.py) to recognize its files and generate
a valid edit. Measure indexing, refresh and queries for both rare and
common names. Compare time and memory with [R42](REQUIREMENTS.md).
Check specific locations against an independent search. Counts alone
can look right when one unrelated hit replaces a real caller.

Describe the dialects you tested, known misses and unsupported cases in
[the README](README.md). If you added a worker option, check the
[request schema](crates/codalu-cli/src/protocol.rs), view identity,
[client](python/codalu.py) and tests together. Package scanning and
[optional type tools](python/codalu_tools.py) have their own file filters.
Only enable tools you've tested on the new dialect.
