# Adding a programming language to Codalu

Codalu finds the unchanged code that may need another review after an edit so
Calu can check whether each unit still does what its name and documentation
promise (you can also run Codalu on its own as a caller-lookup tool).

This guide is for an engineer adding a new language adapter to the Rust worker.
You'll need to know how the target language resolves names and calls, though
you don't need Calu installed or a database set up to work through the
examples. All paths and commands below start from `lib/codalu`.

Suppose your project contains a library in a language Codalu doesn't index yet.
Someone edits `save` so it uploads a copy to a server, while a caller in
another file still promises to keep data local — and imports `save` under the
alias `publish`. Without a language **adapter**, Codalu skips those files
entirely, and a plain text search for `save` misses `publish` altogether. Once
you add an adapter, the worker can parse those files, extract definitions and
aliases, and follow calls across them.

If you only need another file extension or dialect of a language we already
support, start with its existing adapter: update the file selection and dialect
cache hooks below, then run its caller tests against the new extension.

## Code map

The worker treats a set of files as an immutable snapshot called a **view**. An
unsaved overlay can replace a file in a view without touching disk, letting us
keep both the old and new views so we can compare callers before and after an
edit.

```text
one file                              whole checkout

source bytes  ->  adapter  ->  Facts  ->  link imports  ->  View
                              ^                            |
                         syntax only              definitions and callers
```

There's no Rust trait to implement. Each language crate exposes a small set of
functions — mainly `extract`, which returns a [`Facts`](crates/codalu-core/src/lib.rs)
struct for one file. The worker owns file discovery and calls the adapter, and
the shared resolver builds and queries the resulting view.

| File | Responsibility |
| --- | --- |
| [`Cargo.toml`](Cargo.toml) and [`crates/codalu-cli/Cargo.toml`](crates/codalu-cli/Cargo.toml) | Register the adapter crate and its dependencies. |
| [`crates/codalu-cli/src/main.rs`](crates/codalu-cli/src/main.rs) | `parse-check` calls the adapter's `check` function to survey syntax support. |
| [`crates/codalu-cli/src/service.rs`](crates/codalu-cli/src/service.rs) | `supported`, `dialect`, `module`, and `parse` pick which files to index and call `extract`; `Snapshot::read` assembles each view. |
| [`crates/codalu-core/src/lib.rs`](crates/codalu-core/src/lib.rs) | `Unit` describes a definition, `Site` describes one use, and `Facts` holds both along with imports and type evidence. `Language` gets a variant; decide there whether types belong to a contract only by naming it (`is_nominal`) and which languages run together (`same_runtime`). |
| [`crates/codalu-core/src/resolve/scoping.rs`](crates/codalu-core/src/resolve/scoping.rs) and the two other `scoping.rs` | Lookup rules for languages with packages, overloads, implicit receivers and extension functions. An adapter switches them on by filling `Facts::scoping`. |
| [`crates/codalu-cli/src/service/layout.rs`](crates/codalu-cli/src/service/layout.rs) | `Layout` assigns files to projects and source roots so language linkers can resolve imports against them. |
| [`crates/codalu-core/src/resolve.rs`](crates/codalu-core/src/resolve.rs) | `View::build` and `refresh` link the files; `changes` finds affected definitions, `impact` finds their users, and `callees` follows calls in reverse. |

A **unit** is a declaration Calu can review on its own — a function, method,
class, or a module's top-level code. A **site** is one source location that
might use a unit, tied to an owning unit. If `run` calls `publish` twice, we
keep both locations so a reviewer can inspect them, while flagging `run` for
review once.

## An example from the TypeScript adapter

The [re-export test](tests/test_typescript_projects.py) uses four files: both
`local.ts` and `remote.ts` export `save`, while two other files re-export and
alias it:

```typescript
// facade.ts
export { save as send } from "./local.js"

// app.ts
import { send as publish } from "./facade.js"
export function run() { publish() }
```

Swapping `"./local.js"` to `"./remote.js"` in `facade.ts` touches neither
implementation nor `app.ts`, yet `run` now calls a completely different
function:

```text
old    app.run  ->  publish()  ->  facade.send  ->  local.save
new    app.run  ->  publish()  ->  facade.send  ->  remote.save
```

You can run just this test — the test harness uses Python's standard library to
drive a real worker against a temporary project:

```sh
cargo build --locked --release
export CODALU="$PWD/target/release/codalu"
export PATH="$PWD/target/release:$PATH"
python3 -m unittest discover -s tests -p test_typescript_projects.py -k test_reexports
```

Here's how that lookup moves through the codebase:

1. [`extract`](crates/codalu-typescript/src/extract.rs) parses `app.ts` with
   Oxc and records `run`, the call spelled `publish`, and the import that
   introduced it. Syntax alone can't tell which file supplies `"./facade.js"`.
2. [`link_modules`](crates/codalu-typescript/src/modules.rs) feeds an in-memory
   filesystem of the view's paths (and retained `tsconfig.json` files) to the
   Oxc resolver, mapping `"./facade.js"` to `facade.ts`. Because the link lives
   on the per-view `File` rather than `Facts`, the new view reuses `app.ts`'s
   parsed syntax unchanged.
3. [The shared alias resolver](crates/codalu-core/src/resolve/exports.rs)
   follows `publish` through `send` to the active `save`, and prefixes the
   file-local `run` with its module name to get `app.run`.
4. `changes` returns **both** `local.save` and `remote.save` in `candidates`.
   Querying `impact` on both reports `app.run` reaching `local.save` in the old
   view and `remote.save` in the new one.

If your target language doesn't have re-exports, test an import swap or
base-class change instead — anything where editing one file changes the
behavior of an untouched caller in another.

## Choosing an existing adapter to follow

All six existing adapters emit the same `Unit` and `Site` shapes, just
extracted from different language rules:

**Python** is a good model for languages with runtime binding.
[The Python crate](crates/codalu-python/src/lib.rs) decodes source encodings
before [the Ruff visitor](crates/codalu-python/src/extract.rs) walks the AST.
In `def send(client=connect()): ...`, `connect()` runs when Python defines
`send` (so at module top level it belongs to the module unit), whereas calls in
the body belong to `send`. The visitor therefore tracks the lookup scope
separately from the review owner.

**TypeScript and JavaScript** show custom module linking and structural
interfaces. Oxc distinguishes type names from value names, and in
`items.forEach(x => x.close())` the arrow parameter gets its own lookup scope
while the enclosing function stays the review owner (a named function assigned
to a `const` can still be its own unit). The linker resolves relative paths,
barrel exports, and `tsconfig.json` `paths`/`baseUrl` inside the isolated
snapshot filesystem, leaving `package.json` exports and `node_modules` outside
the index.

**Rust** is the model to read when a type and its methods can live in different
files. [The syn visitor](crates/codalu-rust/src/lib.rs) records structs,
traits, and `impl` blocks separately;
[Rust module linking](crates/codalu-cli/src/service/rust.rs) resolves crate
roots and `#[path]`; and
[`link_impls`](crates/codalu-core/src/resolve/exports.rs) resolves each
`impl`'s receiver and trait in the `impl` block's module while keeping the
method ID anchored to the file holding its body. Explicit trait implementations
also give us contract evidence directly, where Python and TypeScript often rely
on annotations or structural matching.

**Kotlin** is the model for languages in which a bare name has many possible owners, such as
Java, C#, Scala or Swift. In `save(x)`, `save` can be a method of the class around it, a method it
inherits, a function in another file of the same package, or a member of the object that a
surrounding function literal works on. [The Kotlin crate](crates/codalu-kotlin/src/lib.rs) records
uses as written and fills [`Facts::scoping`](crates/codalu-core/src/lib.rs) with what the rules need:
the package, companion objects, delegates, and where each function literal is passed. The shared
rules in `scoping.rs` do the rest. If your language fits, you write an extractor and a small table
of library functions, and leave the core alone. If it nearly fits, extend these rules rather than
adding a second set.

**Java** shows what that saves. [Its crate](crates/codalu-java/src/lib.rs) has about 2,300 lines, and
Kotlin's rules answer for it. We needed three additions, each a field of `Scoping` or a small module: variables
and functions have separate names (`separate_names`), a lambda can stand for an interface with one method
(`function_type`), and overloads differ by the types of their parameters
([`overloads.rs`](crates/codalu-core/src/resolve/overloads.rs)).

**C#** shows what it costs when a language nearly fits. [Its crate](crates/codalu-csharp/src/lib.rs) has
about 3,500 lines, and the shared rules grew by 1,500. A class can have parts in several files (`View::parts`), its
name counts together with the number of its type parameters (`Declared::arity`), a method overrides only with a word
for it, and extension methods come from classes. Text that a preprocessor switches off needs care too: the grammar takes
everything after `#else` for one token, so [`branches.rs`](crates/codalu-csharp/src/branches.rs) blanks out the
directives and reads all branches. Java and C# share the small frame around tree-sitter in
[`codalu-tree`](crates/codalu-tree/src/lib.rs); use it for the next grammar.

**C, C++ and CUDA** are the example of doing little.
[The crate](crates/codalu-cfamily/src/lib.rs) lists the functions and classes, and then records every
word outside comments and strings as a possible use, as `rg -w` would find it. The rules in
[`by_name.rs`](crates/codalu-core/src/resolve/by_name.rs) answer only what the names alone settle, and
a language server decides the rest. That's about 1,500 lines in all, against 6,000 for Kotlin. Take this
way if the language has a good server and its lookup rules are hard. The price is that without the
server most common names stay `unknown`.

## Implementing an adapter

### 1. Pick a small project and a parser

Start with two functions in one file where one calls the other, and write down
the expected module name, unit IDs, and call line. Then move the callee into a
second file and import it so you can test parsing and linking independently.

Try your candidate parser on both fixtures, a real-world file, and a
half-edited broken file. Check which grammar versions it supports, how it
reports errors, and whether you can recover UTF-8 byte ranges in the original
text. Remember that the worker must index a checkout without running project
code, invoking a build system, or loading plugins.

We use Rust parsers and ship Codalu under the MIT license, so check the
parser's license and its transitive dependencies too. Check the time it takes as well as the
result: feed it a few hundred nested brackets of every kind. The Kotlin parser needs twice as
long for each further level of a function type, so 20 levels hang it, and 8,000 parentheses
overflow the stack, which ends the whole worker. If yours has such limits, refuse the file before
parsing it, as [`syntax.rs`](crates/codalu-kotlin/src/syntax.rs) does, and report a gap. See
[REQUIREMENTS.md](REQUIREMENTS.md) R18, R19, R30, and R45 for parser and
optional compiler/language-server constraints.

### 2. Add the crate and run the parser survey

Use [`codalu-python/Cargo.toml`](crates/codalu-python/Cargo.toml) as a template
for `crates/codalu-<language>/Cargo.toml`, add the crate to `members` and
`workspace.dependencies` in the workspace `Cargo.toml`, pin the parser version,
and add the adapter to `codalu-cli`'s dependencies. Keep parser types internal
to your adapter crate so grammar upgrades stay isolated to one crate.

Start by implementing `check`, which parses one file and returns syntax
problems plus a definition count or list. Its signature can fit the language:
Rust's `check` takes `&str`, while TypeScript's also takes `&Path` because the
filename selects the Oxc dialect.

In [`main.rs`](crates/codalu-cli/src/main.rs), wire the new language into
`Language`, `USAGE`, `parse_options`, `language_of`, `parse`, and the language
array in `parse_check`. Run `cargo build --release` to update `Cargo.lock`,
then survey a real source tree with your new language name:

```sh
report=$(mktemp)
codalu parse-check --only typescript --jsonl "$report" path/to/sources
printf 'Parse report in %s\n' "$report"
```

Inspect the summary counts and the JSONL rows. Keep in mind that exit code 0
only means the survey completed — it still exits 0 when zero files matched or
when files had syntax errors. Also note that `parse-check` honors `.gitignore`
by default, whereas the worker index uses the explicit scopes you pass in
`open`. The worker removes a byte order mark before it calls your adapter; `parse-check`
doesn't.

### 3. Let the worker open a source file

Expose an `extract` function returning `codalu_core::Facts` (for example,
TypeScript's [`extract`](crates/codalu-typescript/src/extract.rs) has signature
`pub fn extract(text: &str, path: &Path) -> Facts`). Always parse the supplied
buffer rather than reading from disk — an editor overlay may hold unsaved text
for a path that doesn't even exist on disk yet.

In [`service.rs`](crates/codalu-cli/src/service.rs), update four functions:

| Function | Decision |
| --- | --- |
| `supported` | Which file extensions should the worker open? |
| `dialect` | Can two files with identical bytes share parsed `Facts`? (For example, `.d.ts` and `.ts` need distinct cache keys.) |
| `module` | What module name does a path get relative to its source root? |
| `parse` | Which decoder and extractor handle these bytes? Add your branch before the TypeScript `else` fallback. |

A module name has to be unique per file, or two private functions of one name share an ID. If
several files share a package, add the file: Kotlin's `Store.kt` in `package shop` is
`shop.StoreKt`. The linker then lets the files of a package see each other.

Think about who else can call this code. Scala can call Java and Kotlin, and Codalu doesn't read Scala. A
file like that would be a silent miss, so `Snapshot::read` reports each one as a gap
(`unread_caller_of`), and Calu searches it by word.

When decoding or parsing fails, return `Facts::broken(text, reason)` with the
best decoded text from the current buffer and an error message. That records a
coverage gap and falls back to raw word hits on the **current** text — we never
reuse an older successful parse to rule out sites, because it could miss the
call just added.

Sanity-check the wiring with `codalu stats path/to/project` and
`codalu query outline path/to/project '{"path":"app.ts"}'` (using a
checkout-relative path), checking the assigned module name and `coverage_gaps`
before debugging your visitor.

### 4. Record the first definition and call

For `export function run() { publish() }`, the visitor needs to record the
function `run` and the call `publish`; the worker prepends the module name
later.

1. Start with `Facts::new(text)`, which creates unit `0` for the module's
   top-level code.
2. When entering a declaration, call `facts.define(unit, text)` with its
   file-local name, kind, byte range, and signature (preserving docs,
   parameters, return type, decorators, and bases where the language has them)
   and save the returned unit index. Repeated names get suffixes like `#2`, and
   marked overloads fold into the same unit.
3. At the call, call
   `facts.site(owner, start, end, SiteKind::Call, "publish", vec![])`, where
   `owner` is `run`'s index and the final vector holds call arguments. Always
   use `facts.site(...)` instead of pushing directly onto `facts.sites` so the
   name is also registered in `Facts::uses` for reverse lookup.
   Use the kind that fits, because the rules depend on it: `Call` runs the name, `Reference` passes
   a function or class on without calling it, `Read` and `Write` reach a property's getter and
   setter, and `Receiver` is a bare name before a dot (`store` in `store.save()`). A constructor is
   a unit named `constructor`, whatever the language calls it.
4. Visit nested declarations inside their parents, restoring the previous owner
   and scope on exit, and finish with `facts.finish(text)` so each unit gets an
   own-text hash isolated from edits inside its children.

All spans are half-open UTF-8 byte ranges in the decoded buffer (fitting in
`u32`). If your parser reports line/column or UTF-16 offsets, add a test with
`"é"` before the call on the same line and verify the exact sliced bytes.

At this point your first scenario test should pass. Adapt this template in
`tests/test_<language>_projects.py` with your step-1 fixture:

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

[`Scenario.compare`](tests/scenario.py) verifies that an in-memory overlay, a
disk refresh, a cold build, and a worker restart all return identical results
(ignoring timings), while your assertion checks that the agreed answer is
actually the right one.

### 5. Connect the files

Move `save` into a second file and import it as `publish`. Record the imported
spelling and its raw destination with `Facts::alias` (which automatically keeps
alternatives when multiple branches bind the same name), and record simple
value aliases like `publish = save` with `Facts::alias_value`.

If resolving the destination depends on which other files exist in the view
(like TypeScript's extensionless imports or `tsconfig.json` paths), add a
linking pass in `Snapshot::read` before `View::build` / `View::refresh`,
storing resolved destinations in `File.links` and external module re-exports in
`File.module_exports`. Keep those view-specific links off `Facts` so two views
can share the same `Facts` with different link targets.

Add tests for the re-export swap, for breaking and restoring an export (verify
both the callers and the coverage gap in the broken view), for two projects
sharing a module name, and for a test importing an implementation outside
judgement scope. See [tests/test_layout.py](tests/test_layout.py) for passing
`projects`, `source_roots`, `test_roots`, `analysis`, and `judgement` to
`open`.

`File` is built in two places in `service.rs`, for a parsed and for a reused file. A new field has to
be set in both, compared in `View::refresh`, and carried over in `Layout::restore_links`. The table
of aliases is shared by all languages, so don't register a name there that another language could
use, such as a function without a package.

Whenever you add new evidence that can change link or lookup results, check
`Layout::restore_links` and `View::refresh` too: edit only that piece of
evidence and verify that a fast refresh matches a cold build (a stale link
carried across an incremental refresh can look deceptively plausible).

### 6. Handle methods and values

Start with explicit type annotations and record them with `Facts::bind`. For
assignments where you only have the initializer expression,
[types.rs](crates/codalu-core/src/resolve/types.rs) resolves deferred
expressions prefixed with `=`; use `?` when the type is unknown, and keep every
branch of a conditional assignment (including unknown branches). Record
narrowing checks such as `instanceof` with `Facts::guard`.

Keep method references distinct from calls — passing `writer.save` to a
scheduler can still execute it later, so record the reference where it's
selected. Give lambdas and arrow functions their own lookup scope via
`Facts::local_scope` so a parameter named `save` can't accidentally resolve to
an imported function. Its label ends up in the name of every unit inside, so take
it from what the code says about the function (the call it is passed to, the title
of a test) and never from its position: a label that changes when other code is
added makes unchanged units count as new. If your language separates type/module paths from method
calls (like Rust's `id::pack()` vs. `id.pack()`), mark sites with
`Access::Path` and `Access::Method`.

For a change to `Circle.draw`, verify all four `impact` answers:

| Source | Expected result |
| --- | --- |
| `c.draw()` with `c: Circle` | `reaches`. Review the function containing the call. |
| `s.draw()` with `s: Shape` and a `Shape.draw` declaration | `covered`. Check the agreement between `Circle.draw` and `Shape.draw` once. |
| `x.draw()` with an unknown receiver | `unknown`. Review the use and include the reason. |
| `q.draw()` with `q` known to use only an unrelated implementation | `ruled_out`. Keep the evidence for the exclusion. |

The reason of a `covered` answer is the ID of the declaration, because the reply uses it to find
the obligation.

A `covered` call can still execute at runtime — Calu only skips reviewing the
call site because there's a separate **obligation** checking the implementation
against the declaration. Because a caller that explicitly narrows `Shape` to
`Circle` relies on `Circle`-specific behavior, test that narrowed calls upgrade
from `covered` to `reaches`.

### 7. Find uses that establish an interface contract

Two classes both having a `draw` method doesn't by itself prove they share a
contract. Passing a `Shape` to `render(d: Drawable)` does establish that any
`Shape` (including `Circle`) arriving there must work as a `Drawable`.
[transfers.rs](crates/codalu-core/src/resolve/transfers.rs) records those
direct typed hand-overs, while
[protocols.rs](crates/codalu-core/src/resolve/protocols.rs) matches concrete
classes structurally against named protocols (by required method names and
relaxed `CallShape` signatures) so Calu can ask its LLM oracle once per
`(class, protocol)` pair. Keep call arguments in source order; for `Assign` and
`Return` sites, put the expected type in `args[0]`.

Check both the answers and the review work. Every `unknown` site carries
`review: true` so nothing is silently dropped; for a named protocol, an
unjudged structural match produces `covered` plus a pending `protocol_match`,
while an oracle-excluded (`excluded_bindings`) or non-matching class produces
`ruled_out`. Make sure your tests assert that a real `Circle` passed into a
`Drawable` produces a witnessed obligation, a `review: true` site, or a
coverage gap — otherwise a test can pass while Calu misses a real use.

[tests/test_protocol_evidence.py](tests/test_protocol_evidence.py) exercises
300 uses of a single agreement. Test changing the implementation, changing the
declaration, and adding the first hand-over separately, and verify that
removing one of several witnesses keeps the obligation alive while removing a
required method reports both `protocol_unmatches` and an `unresolved_member`
obligation. Also test open contracts where `selectors=True` surfaces the code
that chose the callback.

### 8. Add implicit calls and library conventions

Look for syntax forms where the source never spells out the method that runs,
and decide what a reviewer actually needs to see before adding a rule. Existing
adapters handle these cases in different ways:

| Example | Treatment in Codalu |
| --- | --- |
| Python `with pool() as client` | Record `__enter__` and `__exit__`, and use the `__enter__` return type when resolving methods on `client`. See [tests/test_python_projects.py](tests/test_python_projects.py). |
| Python `len(x)`, iteration, and `copy.copy(x)` | Emit a single [language convention](tests/test_conventions.py) obligation instead of listing every site; reserve this for operations whose universal contract covers what callers rely on. |
| PyTorch `model(batch)` | A known `torch.nn.Module` subclass reaches `forward` unless `__call__` is overridden; `register_forward_hook` records hook registration without claiming which hooks run on a specific batch. See [tests/test_python_ecosystem.py](tests/test_python_ecosystem.py). |
| TypeScript `obj.value++` | One expression can invoke both a getter and a setter; test each unit separately in [tests/test_ts_programs.py](tests/test_ts_programs.py). |
| Rust `assert!(save())` | Keep `save` as a possible `macro` use (while ignoring `stringify!(save())`), since the worker doesn't expand macros. [Serde attributes](crates/codalu-rust/src/attributes.rs) also record callback paths. |

Runtime trace tests often uncover less obvious dispatch paths too — such as
generated Python dataclass initializers and functions stored in dispatch tables
(`handlers[name]()`). For literal callback tables, record the registration and
the indexed call separately, as in [tests/test_python_values.py](tests/test_python_values.py).

## Cross-language bindings

When a library exposes definitions to another language, index the public name
clients actually import. For instance, this Rust class exposes a Python
constructor under a different name via PyO3:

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

Searching Python for `PyModel` or `create` misses `fit`. Instead, the
[PyO3 adapter](crates/codalu-rust/src/pyo3.rs) records the exported name
`Model`, and [cross-language lookup](crates/codalu-core/src/resolve/python_exports.rs)
follows the alias `Train` so both the class and its constructor surface `fit`
(as `unknown`, since source alone can't prove which native extension Python
loaded).

If your new language has a widely used FFI or binding convention readable from
source, test public renames, import aliases, removed exports, and split
class/implementation files (see [tests/test_pyo3.py](tests/test_pyo3.py) for
property reads, writes, and unrelated-name cases). Configuration files like
Hydra `_target_` entries can also call project code without any source import;
test fully qualified names alongside unrelated short names as in
[tests/test_config.py](tests/test_config.py).

## Letting a type checker decide the rest

Your adapter will leave places open. In `const seen = load(); seen.get("a")`, nothing in the
file says what `seen` is, so a change of `Database.get` makes it `unknown`. With a common name
that adds up: `Id.new` had 327 such places in our own Rust code. A reviewer or a model has to
read each of them, though a compiler knows the answer.

So Codalu can ask one. It sends a language server the position of the called name and gets back
where that name is defined. **The server says what a name stands for; Codalu decides what
follows from it.** Keep it that way: a server knows nothing about contracts or reviews, and its
"references" leave out calls that go through an interface.

```text
unknown site  ─►  Question  ─►  LanguageServer  ─►  Answer  ─►  Dialect::meaning  ─►  View::settle
                  (path,        hover,              (text,      (Origin: a unit,      reaches,
                   name)        typeDefinition,      places)     a library member,    covered,
                                definition                       a plain value …)     ruled_out,
                                                                                      or unknown
```

**First count, then build.** Open a real project, pick 300 units at random, and count the `unknown`
sites and their causes. If most of them come from an import or a path your adapter could resolve,
fix the adapter: that helps everyone, with or without the program. Kotlin has no type checker here:
its adapter leaves 3 places per unit open, against 8 in Rust and 21 in TypeScript without one, and
no program met the conditions below.

**Check that the program is usable.** We need all of these:

| Question | Why |
| --- | --- |
| Can it answer without running the project's build? | Codalu must not run project code. `rust-analyzer` has settings for it. The Kotlin server runs Gradle unless you describe the project to it. |
| May we ship it, and does it keep working? | Calu installs a fixed version, because we read the text it writes. JetBrains' Kotlin server stops working about a month after each build. |
| Does it count columns in UTF-8? | `LanguageServer` insists on `positionEncoding: utf-8`. |
| How long until the first correct answer, and how much memory does it take? | A round has 5 s. A program that needs longer is started by `open` (`Kind::starts_early`) and says when it's ready (`Dialect::announces_ready`). |
| What does it say for a name it can't resolve? | Some answer with an empty list, some print the unknown name as if it were a type. |

**Then add four things.**

1. A `Dialect` in [`type_oracle/`](crates/codalu-cli/src/type_oracle/mod.rs): how to start the program, its
   settings, and `meaning`, which turns one answer into `Origin`s. `Sources::find` gives you the
   declaration at a place, for project and library files. Return `None` whenever a part is
   uncertain. A program that is no language server implements `TypeOracle` directly.
2. An entry in `Kind`, and a field in `TypeOracles` in [`protocol.rs`](crates/codalu-cli/src/protocol.rs). Raise
   `PROTOCOL_VERSION`.
3. The rules in [`View::settle`](crates/codalu-core/src/resolve/impact/settle.rs). Write down for your language when
   a value can have a type it doesn't name. Python has protocols, TypeScript accepts any object whose
   members fit, and in Rust a trait's method runs whatever implements it. These cases stay open.
4. In Calu, a setting and the program's place in `src/calu/codalu/oracle.py`, and a pinned download
   in `scripts/get-type-checkers.sh`. Calu passes paths and knows nothing about the language.

**Test the answers, and what they must not do.** Follow
[`test_typescript_oracle.py`](tests/test_typescript_oracle.py) or [`test_rust_oracle.py`](tests/test_rust_oracle.py): one small
project with every kind of use, each named by a text on its line, and a table with the expected
answers. A wrong `ruled_out` is the only expensive mistake, so put in the cases that could cause
one: a union with the class in it, an intersection, an object the class fits, an implementation in
another package, a class below a library class.

Then check a few hundred units of two real projects, one of them not ours, against the server's
own list of references for each unit. No place on that list may be `ruled_out` unless you can say why.
If the language has a compiler with an interface for programs, let it write down what each call means, and compare
all of them. For Java and C# that took a program of less than 100 lines each, and it found mistakes in large projects that no
scenario of ours had shown.

This found wrong rules that all small tests had passed:

- For a call on `A | B`, the TypeScript server names one of the two definitions, so we ruled out the
  other class.
- In a Rust workspace Codalu may not know that a trait lives in another package. The implementation then
  looked like an unrelated method.
- A class in a C++ source file can't be named anywhere else, so we ruled out all other files for its
  methods. But a library runs them through the base class.

Read what the server does when it doesn't know. `clangd` gives a definition for every name: where it
doesn't understand one, it picks a name that is written alike. Only a hover shows the difference.

## Checking the integration

Debug with the smallest test for each feature first. When a caller goes
missing, inspect the file's module and local names with `outline`, check
`Facts::uses` for the call spelling, and trace its aliases. When a call resolves
to the wrong method, check receiver types, base order, and `bindings`.

Make sure your test suite covers failure modes where a naive rule gives the
wrong answer:

- Rename, move, or delete a definition; edit a nested body and check that
  siblings stay untouched; simulate stacked edits by comparing the original
  snapshot directly against the final one.
- Shadow an imported function with a parameter, pass a bound method through a
  wrapper, and test constructors through class variables, default arguments,
  overloads, spreads, and generic receivers.
- Break a file with a syntax error, then repair it, verifying that `impact`
  still surfaces the old view's coverage gap after the repair. Put two
  occurrences on the same line so a hit on one can't hide a miss on the other.
- Ask the language's own compiler, if it can say where each name leads, and compare every use in a
  few real projects, some of them not yours. This found most of the mistakes in the Kotlin adapter,
  after its own tests had passed. Place each difference: a miss, a wrong exclusion, or two rules
  that both make sense.
- Make a thousand random edits to a real project and compare each refreshed view with a cold one.
- Compare against a trusted runtime trace collected outside the worker (record
  caller, location, and target before sending anything to Codalu) and
  investigate every missed or `ruled_out` call; see
  [tests/test_runtime.py](tests/test_runtime.py).

Document every module and callable, including private helpers and tests, so a
reader can tell what it does, what it returns, and what side effects or
failures to expect from its contract alone.
[crates/codalu-rust/tests/contracts.rs](crates/codalu-rust/tests/contracts.rs)
enforces Rust `Args:`/`Returns:` sections, and
[tests/test_contracts.py](tests/test_contracts.py) enforces Google-style Python
docstrings.

Run the full workspace checks and rebuild the release binary before running the
Python tests (if you use `CARGO_TARGET_DIR`, set `CODALU` to the built binary):

```sh
cargo fmt --all --check
cargo clippy --locked --workspace --all-targets -- -D warnings
RUSTDOCFLAGS="-D warnings -D missing-docs" cargo doc --locked --workspace --no-deps --document-private-items
cargo test --locked --workspace
cargo build --locked --release
python3 -m unittest discover -s tests
```

Before proposing the adapter for real use, benchmark it on a real project:
extend [tools/benchmark.py](tools/benchmark.py) to recognize its extensions and
generate a valid edit, measure cold index, refresh, and query times (for both
rare and common names) plus memory against [R42](REQUIREMENTS.md), and spot-check
specific locations against an independent search (counts alone can hide a miss
balanced by an unrelated hit).

Finally, document the tested dialects, known misses, and limits in
[README.md](README.md). If you added a worker option, update
[protocol.rs](crates/codalu-cli/src/protocol.rs), view identity hashing in
`service.rs`, [python/codalu.py](python/codalu.py), and the tests together.
Also check features that maintain their own language file filters — currently
on-demand dependency loading in
[dependencies.rs](crates/codalu-cli/src/service/dependencies.rs) (Python only)
and the implicit duck-typing scan in
[duck_types.rs](crates/codalu-core/src/resolve/duck_types.rs) (Python and
TypeScript only) — and only enable them for dialects you've tested.
