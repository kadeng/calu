# Fast code lookups for Calu

Codalu is a standalone, language-extensible indexing core for codebases in
general. It currently supports Python, TypeScript, JavaScript, Rust, Kotlin, Java, and C, C++ and CUDA,
along with cross-language bindings (such as PyO3) and configuration files (YAML,
JSON, and XML — including Hydra `_target_` references) that can refer to
functions, classes, or methods in the codebase and therefore must be taken into
account. Its main job is answering **"what calls this?"** (`impact`) — finding
every unchanged caller, alias, re-export, or config reference that could rely
on a changed function, method, or class. Alongside caller lookup, it also
provides:

- **Signature and documentation lookup** (`callees`, `unit`, `outline`) so a
  reviewer checking a function immediately sees the exact signatures and
  docstrings of the definitions it depends on.
- **Protocol and class candidate matching** (`bindings`, `protocol_matches`,
  `protocol_unmatches`) for structural / duck-typed interfaces and decoupling
  detection when a class stops matching a protocol.
- **Implicit duck-typing scan** (`duck_types`) to find untyped or `Any`
  receivers (like `obj.close()`, `obj.flush()`), rank high-fan-out unannotated
  factories, and suggest matching existing `Protocol`s or concrete classes where
  formalizing a type annotation would help.
- **Change-surface diffing** (`changes`) across two immutable views so the
  caller knows which definitions, obligations, and bindings actually changed.

**Why build an index instead of grepping?** In theory, an LLM armed with
full-text search (`grep`/`ripgrep`) could answer all of these questions without
an index. In practice, doing that on every edit is too slow and token-expensive
for near-realtime code honesty checking. Codalu keeps an in-memory index in a
single Rust binary so cold opens finish in fractions of a second (around 0.4 s
on Calu, ~3 s on a 1,500-file / 35,000-unit polyglot Python + Rust repo),
incremental single-file edits take ~1–11 ms, and `impact` / `callees` queries
typically answer in milliseconds. Codalu stays a config-driven core; the host
application (Calu) supplies project layout, excluded worktrees or ignored
directories, and cached protocol verdicts.

We're building Codalu as part of Calu, which supervises Claude Code sessions.
One of Calu's checks is **code honesty**: can you tell from a function's name
and documentation what it does? Suppose `backup()` calls `storage.save()` and
promises that your data stays on this machine. Someone changes `save()` to send
a copy to a server and updates its docstring. The diff looks fine in isolation,
but the promise in `backup()` is now false. To catch this in near-realtime,
Calu asks Codalu for the callers of `save()` (including `backup()`), inspects
their callees' promises, and checks any affected protocol or inheritance
obligations.

You can use Codalu on its own without Calu. While we continue measuring edge
cases on live checkouts, Calu keeps its existing reference search for
enforcement.

## Prerequisites and building

- **To build and run the `codalu` binary:** Rust 1.98 or later and Cargo
  (`rustc --version`, `cargo --version`). The compiled binary is standalone and
  needs no Python, database, language server, or model account.
- **Optional (Python wrapper & test suite):** Python 3.11+ (`python3`) if you
  use [`python/codalu.py`](python/codalu.py) or run the scenario test suite
  (`observations()` uses CPython's `code.co_positions()`, added in 3.11).

You can build directly from the `lib/codalu` directory (or copy this directory
out of the Calu checkout):

```sh
cargo build --locked --release
export PATH="$PWD/target/release:$PATH"
```

To install `codalu` into `~/.cargo/bin` instead:

```sh
cargo install --path crates/codalu-cli --locked
```

## Your first lookup

Run your first query against the bundled example project:

```sh
codalu impact examples/backup storage.save
```

The [example project](examples/backup/app.py) has two files:
[`storage.py`](examples/backup/storage.py) defines `save`, and `app.py` imports
it under an alias:

```python
from storage import save as persist
```

Codalu reads the files without executing them. In the `sites` array of the JSON
reply, you'll see two uses of `storage.save`:

| Location | Owner | Kind | Explanation |
| --- | --- | --- | --- |
| `app.py` line 5 | `app` | `import` | The module aliases `save` to `persist`; a behavior change could make that alias misleading. |
| `app.py` line 18 | `app.backup` | `call` | `backup` calls `persist(destination, data)` — the caller we wanted. |

You can follow the same call in reverse: if you're reviewing `backup`, run
`callees` to inspect `save`'s signature and docstring directly.

```sh
codalu query callees examples/backup '{"target":"app.backup"}'
```

## Searching your own project

Run `codalu impact ROOT TARGET` with the project directory and a definition's
qualified name (including its module, or a shorter suffix when it's unique). If
you're unsure of the exact name, inspect a file with `outline`:

```sh
codalu query outline examples/backup '{"path":"storage.py"}'
codalu stats examples/backup
```

By default, Codalu reads every supported file under the root — including hidden
and gitignored files — skipping only `.git` and symlinks. Because a virtual
environment, `node_modules`, `target/`, or a hidden worktree folder (such as
`.worktrees/`) can dwarf or duplicate your active checkout, pass `analysis` and
`exclude` to keep the index scoped to the active tree (Calu supplies these
paths automatically when embedded). For example, if your code lives in `src/`
and tests in `tests/`, you can resolve against both while reporting callers
only in `tests/`:

```sh
codalu query impact . '{"analysis":["src","tests"],"source_roots":["src"],"judgement":["tests"],"targets":["storage.save"]}'
```

Here `src/storage.py` defines `storage.save`: Codalu indexes both directories
for evidence (`analysis`), treats `src` as an import root (`source_roots`), and
restricts reported callers to `tests` (`judgement`). Omit `judgement` to see
callers in application code too, use `exclude` to drop subtrees from analysis,
and pass the same settings to `outline` when looking up a name.

## Reading an impact report

Check `coverage_gaps` first: an unreadable file, a syntax error, or a lookup
that hit its work budget can leave a search incomplete. If you expected a
caller and got an empty list, check the configured scope and `limits` as well
(files in unsupported languages need a separate search).

A **site** is one place where code might use the target, and its `owner` is the
function, method, or module a reviewer reads (several sites can share an owner).
Each site carries an `answer` and a `reason` explaining how Codalu reached it:

| Answer | Meaning |
| --- | --- |
| `reaches` | The code refers to the target. Check the owner's promises against the change. |
| `covered` | The call can reach the target through another declaration, such as a base method. Check the implementation against that declaration. |
| `unknown` | Codalu couldn't establish where the call goes. Check `review` and the reason. |
| `ruled_out` | Codalu found evidence that this use refers to something else. Inspect the reason if you expected a match. |

`review: true` flags an owner for inspection, and `review_owners` counts
distinct owners flagged across the query (obligations, described below, are
tracked separately). The `counts` map covers every site, including `covered`
and `ruled_out` ones.

A site in code of another programming language than the target's has
`foreign: true`. Codalu matches members by name in every language it reads, so
`items.is_empty()` in a Rust file is an `unknown` site of a Python method
`is_empty`. Code in one language uses code in another only through a binding
layer, and `bound` says whether Codalu models one for this target: today a Rust
item exported to Python with PyO3, used from a Python file. The flags don't
change an answer. A client that does not want mere word matches across
languages can leave out the sites that are `foreign` and not `bound`; whether
that is right is the client's call, because bindings Codalu does not model
exist (wasm-bindgen, ctypes). JavaScript and TypeScript count as one language,
and a configuration file as none.

Source locations include the checkout-relative path, a one-based line number,
and the file's content hash. `column` counts UTF-8 bytes from zero on that
line, while `start` and `end` are half-open UTF-8 byte offsets from the start
of the decoded file. Definitions that share a name in one scope — such as a
property getter and setter, or conditional definitions — get suffixes like
`#2`.

## Finding possible calls and explaining away matches

A full-text search for `get` turns up both `config.get("encoding")` and
`headers.get("Accept")`. When `ParserConfig.get` changes, we want to rule out
`headers.get(...)` as soon as we know `headers` is a dictionary with its own
`get`.

To avoid re-reading every file on each query, Codalu indexes expression names
up front, follows aliases like `persist`, and tracks syntax forms that invoke a
method without spelling its name. It then uses imports, assignments, and type
declarations to rule out unrelated matches. When receiver type evidence is
missing, a call like `x.get(key)` stays `unknown`.

In files that parse cleanly, mentions in comments or type annotations alone
don't count as call sites. When a file has syntax errors, Codalu falls back to
word hits in the **current** text and records a coverage gap — it never uses
the last successful parse to rule out sites, because that older tree could miss
the call you just added.

### Calls through a base class or interface

Suppose `render(d: Drawable)` calls `d.draw()`, relying on the promises in
`Drawable.draw`. If the project passes a `Shape` to `render`, every `Shape`
subclass that can arrive there must keep those promises too. We call the check
of `Circle.draw` against `Drawable.draw` an **obligation**, and each place that
establishes the relationship a **witness**.

If `Circle.draw` starts erasing a canvas it promised to preserve, even 300 uses
of shapes as drawables boil down to one broken agreement. You report that
conflict once on the edit that broke it, citing a witness use, and resolve it
either by fixing the implementation or by stopping the code from passing
incompatible shapes (assuming no independent promise requires every shape to be
drawable). Codalu reports the structural evidence; the reviewer decides whether
the agreement still holds.

- `check: "conformance"` means Codalu found an explicit relationship
  (inheritance, an inline `# codalu: implements Proto` or `// codalu: implements Proto`
  comment, caller-supplied `declared_bindings`, or a language convention).
  `check: "compatibility"` means code directly passes a value into that role.
  `check: "potential"` means a class structurally matches a named `Protocol`
  (method names and relaxed call signatures, plus attributes for read-only
  `@property` requirements) and hasn't been confirmed or excluded yet.
- Pass `declared_bindings` and `excluded_bindings` (`[{"provider": ..., "protocol": ...}]`)
  to `open` or `view` to supply cached oracle verdicts. Pending matches appear
  in `protocol_matches` on `bindings`, `impact`, and `changes`; if an edit
  breaks a previously matching class, `changes` reports it in
  `protocol_unmatches`.
- If a required method disappears on a bound class, `implementation` names the
  class and `unresolved_member` names the missing method (check whether the
  method is supplied dynamically before concluding it's gone).
- If the declaration leaves the changed behavior open — for instance, a sort
  function that calls whatever comparator it's given — pass `"selectors": true`
  to `impact` to find the code that chose that implementation.

Every `unknown` site carries `review: true` so nothing gets silently dropped; a
caller with many `unknown` sites can bulk-prefilter them with a few lines of
context before running full honesty reviews.

Because Codalu doesn't interpret prose, a docstring promising that every `Shape`
works as a `Drawable` still needs a human or LLM reviewer. Writing a typed test
also makes the relationship visible to Codalu:

```python
def test_shape_preserves_drawing() -> None:
    shape: Shape = Circle()
    canvas = ["previous"]
    render(shape, canvas)
    assert canvas == ["previous", "circle"]
```

Annotating `shape: Shape` gives Codalu a witness for the whole `Shape` family
even though the test only executes `Circle`, so add test cases for any other
shapes you rely on.

## Language and library support

Codalu's indexing core is language-agnostic and extended through language
adapters (see [Adding a language](#adding-a-language)). The current adapters,
cross-language bindings, and config scanners cover:

| Source | Examples of supported lookups |
| --- | --- |
| Python and `.pyi` stubs | Imports, re-exports, decorators and functions passed as values. For `sorted(items, key=score)`, Codalu finds the code that chose `score`. |
| TypeScript and JavaScript, including TSX and JSX | Relative imports, `tsconfig.json` `paths`/`baseUrl`, barrel exports, interfaces, structural `type` aliases, property signatures, accessors, and inline `// codalu: implements` annotations. A class can supply an interface without an `implements` clause. |
| C# | Namespaces and `global using`, `partial` classes, extension methods, constructors with `new(...)`, properties, indexers, operators, lambdas and LINQ, overloads by argument types, and every branch of `#if`. See [below](#c). |
| C, C++ and CUDA | Every whole word outside comments and strings, prototypes and definitions as one function, and `clangd` for what a name means. See [below](#c-c-and-cuda). |
| Java | Packages, imports and static imports, inheritance, constructors, records, enums, lambdas and streams, overloads by argument types, and calls between Java and Kotlin. See [below](#java). |
| Kotlin and `.kts` scripts | Packages and imports, implicit receivers, extension functions, properties with accessors, operators, delegation, and calls through interfaces. See [below](#kotlin-packages-receivers-and-overloads). |
| Rust | Grouped and renamed imports, explicit and reference/smart-pointer/blanket trait implementations, multi-trait UFCS (`<X as Trait>::method`), and calls through trait objects. A call inside `assert!(save())` stays `unknown` because Codalu doesn't expand macros. |

### Type checkers

Codalu infers few types itself. With `type_oracles` in an `impact` request it asks a type checker
what the name at each `unknown` site stands for, and applies its own rules to the answer:

```json
{"python": {"kind": "ty", "program": "/opt/ty", "source_roots": ["src"], "environment": ".venv"},
 "typescript": {"kind": "typescript", "program": "/opt/typescript/lib/tsc"},
 "rust": {"kind": "rust_analyzer", "program": "/opt/rust-analyzer", "environment": "/opt/rust"},
 "cpp": {"kind": "clangd", "program": "/usr/bin/clangd", "flags": ["-DWITH_TLS"]}}
```

`typescript` needs version 7 or later of the compiler and answers for JavaScript too. `environment` is
the directory with the installed packages for Python, and the toolchain's directory for Rust.
Codalu starts a program in the checkout and keeps it running. Give the same parameter to `open`
as well: `rust-analyzer` needs 10 to 30 s to read a project, and `open` starts it without waiting.
Until it's ready, `impact` answers as if it weren't there and says so.

A site that was settled has `"type_oracle": true`. `type_oracle` of the reply says how many sites were
asked about and settled, how long that took, and any problem. The programs run no code of the project
and write nothing into it. Without `Cargo.lock`, `rust-analyzer` knows no downloaded packages, because
Codalu doesn't let `cargo` create that file.

Known limits:

- **TypeScript:** a value of type `any` or `unknown`, and a function in a variable or property, stay
  `unknown`. So does a member of a library type if an object of the changed class would fit it.
- **Rust:** without `source_roots` or `projects` Codalu doesn't know which file `crate::` starts from
  in a package below the checkout's root. The type checker settles the calls all the same, but a call
  of a function that is imported under another name is reported at the import, not at the call.
- **Rust:** a call through a trait of another package stays `unknown` for its implementations. Packages
  and dependencies that are added later aren't known until the program starts again.

### Python and native extensions

Callable classes (`__call__`) follow the Operation model: querying `C.__call__`
reports the places that select `C` (construction, typed hand-overs, class
references, `@C` callable decorators, and metaclasses) together with calls on
receivers typed as `C`, a subclass, or a bound named `Protocol` — without scanning
every unrelated untyped function call in the repo. A `with` statement can invoke
`__enter__` and `__exit__`, and importing a lazy export from a package with
module-level `__getattr__` (PEP 562) reaches that hook. For operations such as
`len(x)`, iteration and `copy.copy(x)`, look in `bindings` for the obligation to
the Python convention. These checks don't list every use individually.

**PyTorch.** If `model` is a known `torch.nn.Module` subclass, `model(batch)`
can reach `forward`, unless an override of `__call__` changes the route. A call
to `register_forward_hook` records which callback was registered, though it
can't tell you which hooks are still installed when a particular batch runs.

**PyO3.** A Rust `#[pyclass(name = "Model")]` on `PyModel` gives Python clients
a different name to call, such as `native.Model()`. Codalu looks for that
exported name in Python and Hydra/YAML `_target_` configs when the class, its
`#[new]` constructor, or its `__call__` operation changes — even when
`#[pyclass]` and `#[pymethods]` live in different Rust modules. It also reads
names on `#[pyfunction]` and `#[pymethods]`, follows Python import aliases, and
separates getter reads from setter writes. Inspect `python_exports` in the Rust
file's `outline` to see what Codalu extracted; matches stay `unknown` because
source alone can't prove which extension Python loaded or registered.

### Rust traits, macros, and attributes

A text search for `fmt` won't find `println!("{key}")`. For an explicit
`impl Display for Key`, look under `bindings` for the obligation to
`std.fmt.Display.fmt` (`Debug` on the same type gets its own entry). The same
convention rule covers common operators, iteration, copying, and `Drop`. For
`Default`, `From`, `TryFrom`, `FromStr`, and `Future::poll` — which construct
or convert values or can do arbitrary work — Codalu reports the standard-library
obligation **and** still looks up explicit callers such as `Config::default()`,
`Page::from(n)`, `Config::from_str(s)`, and `job.await`.

`impact` also catches four things that are specific to Rust:

- **Serde callbacks:** A field marked `#[serde(deserialize_with = "decimal_text")]`
  can call `decimal_text`, so Codalu reports a `macro` site owned by the
  enclosing struct or enum. It recognizes Serde's `default`, `serialize_with`,
  `deserialize_with`, `skip_serializing_if`, and `with` paths.
- **Explicit `#[path]` modules:** A literal `#[path = "../helpers.rs"] mod support;`
  redirects `support::read()` to `helpers.rs` as long as that file is in the
  indexed roots (otherwise Codalu records a coverage gap).
- **Patterns:** `Status::Done(n)` in a `match`, a `let` or a parameter is a use of `Status`. A bare name
  such as `Active` after `use Status::*` counts only if it starts with a capital letter, because
  it could be a new variable.
- **File includes:** `include_bytes!("parser.rs")` can depend on every byte of
  the file, producing an `include` site marked `unknown`. Codalu recognizes
  literal paths in `include!`, `include_str!`, and `include_bytes!`; a computed
  `include!` path records a gap because the generated source could hide callers.

### Kotlin packages, receivers and overloads

Codalu reads `.kt` and `.kts` files. A unit is named after its package, its file
and its place in the file, because two files of one package can each have a
private `save`: `save` in `Store.kt` with `package shop.store` is
`shop.store.StoreKt.save`. A name in a script ends in `Kts` instead of `Kt`. When
two files would get the same module name, as in a multiplatform project, the
directory is added: `app.PlatformKt@jvm.platform`. Constructors and `init`
blocks are units named `constructor`, and a setter is `count#2` beside its getter
`count`.

| What the code does | How Codalu answers |
| --- | --- |
| `save("a")` | Codalu looks in the scopes around the call, then at the members of the objects around it (the class, a companion object, the receiver of an extension function or of a function literal), then at explicit imports, the package, and star imports. |
| `shape.draw()` | The type comes from a declaration, from `val shape = Circle()`, from the result of a function, or from an `is` check. A call on an interface is `covered` for its implementations, and `bindings` lists the obligation. |
| `money.format()` | A member comes before an extension function. An extension function counts only if it is visible at the call and extends the type. |
| `items.forEach { it.run() }` | `it`, named parameters and `this` get their types from the called function: from its declaration if it is in the project, and from a table for the common functions of the standard library. |
| `a + b`, `2.0 * v`, `a[0]`, `x in xs`, `val (a, b) = p`, `val x by Cached()`, `price(3)` | The use reaches the operator function (`plus`, `get`, `contains`, `component1`, `getValue`, `invoke`). |
| `settings.limit = 3` | The use reaches the setter. A read reaches the getter, and so does `(val max = limit) = settings`. |
| `class Logged(s: Store) : Store by s` | Every implementation of `Store` can run behind `Logged`, so none is ruled out. |

Codalu doesn't run Gradle or the Kotlin compiler, and it doesn't read libraries.
These are the limits:

- **Scala and Groovy files aren't read.** Each one in a
  project with Kotlin or Java code is a coverage gap, because it can call that code; Calu
  searches such files by word. A class whose base class is a Scala class
  of the project keeps its calls `unknown` where the base could matter.
- **Overloads are told apart by number and names of the arguments, not by their
  types.** `print(1)` reaches both `print(Int)` and `print(String)`.
- **Smart casts don't follow the flow.** An `is` check adds a type for the whole
  function, so a call can be reported for one class too many.
- **Arithmetic with two kinds of numbers can have the type of each.** `(1 * 2.5).show()` reaches
  `Int.show` and `Double.show`, and `(char + 1).show()` reaches `Char.show` and `Int.show`.
- **An extension operator of the project hides the library's.** With
  `operator fun Double.times(v: Vec)` in sight, the result of `d * 2` counts as a `Vec` and not as
  a `Double`, so `(d * 2).show()` is ruled out for `Double.show`.
- **Library functions outside the table have an unknown result.** Calls on it are
  `unknown`, and so are calls in a literal that such a function takes.
- **Library code that calls an override gives no row:** `equals`, `hashCode`,
  `toString`, `compareTo` and the iterator functions show up under `bindings` as
  `convention.<name>`. `==` and `for` over such a class aren't listed as uses.
- **A type that is only written in a signature isn't a use.** `impact` for a class
  lists where it is built, imported or named as a value.
- **`expect` and `actual`:** a call reaches the `expect` declaration and each
  `actual` one, whatever platform the caller is compiled for.
- **Generated code is known only for data classes and enums** (`copy`,
  `componentN`). Code from compiler plugins and annotation processors is not.
- **Gaps are reported** for a `contract { }` that narrows a type, for a context
  receiver without a name, for a syntax error, and for a file that nests deeper than the parser can take
  (500 brackets, or 8 function types or annotations inside each other).

### Java

Java follows the same rules as Kotlin above, and the two languages see each other's classes. A unit is
named after its package, its file and its place in it: `save` of the class `Store` in `Store.java` with
`package shop` is `shop.StoreJava.Store.save`. Constructors and instance initializers are units named
`constructor`. The header of a record is one too, and stands for the accessors it makes.

| What the code does | How Codalu answers |
| --- | --- |
| `save("a")` | The nearest class around the call that has a `save`, its own or inherited, whatever the arguments are. After those come static imports. A variable called `save` is never meant. |
| `print(1)` with `print(int)`, `print(long)` and `print(String)` | Only `print(int)` is reached. Codalu compares the types of the arguments as a compiler does, if it knows them for certain. If not, each overload that takes as many arguments is reached. |
| `shape.draw()` | `covered` for each class that implements `Shape`. A private or static method of the same name in a subclass is another method. |
| `stores.stream().filter(s -> s.save())` | `s` gets its type from the list, through a table of common library methods. A lambda for an interface of the project gets it from that interface's method. |
| `new Circle()` in a class without a written constructor, or `class Disc extends Circle` | The constructor of `Circle` is reached from `Disc` too, although nobody writes the call. |
| `try (var door = open())` | `door.close()` is a use. |

Between Java and Kotlin, `getTitle()` and `title` are the same thing, in both directions. Java reaches the functions of
`Store.kt` through `StoreKt`, and those of a companion object through the class or `Companion`.

These are the limits:

- **Generated code isn't seen**, such as the getters that Lombok writes. A call of one has an unknown result.
- **The result of a generic method is known only by its bound.** In `T find()` with `T extends Shape`, it's a `Shape`.
  Without a bound, calls on it are `unknown`.
- **`equals`, `hashCode` and `toString` have no rows.** They're listed under `bindings` as
  `convention.<name>`.
- **Record patterns don't count as uses of the accessors**, only of the record.
- **`@JvmName` isn't read**, so Java calls of a Kotlin function with another name there are missed.
- **A private method of a base class still takes a bare call.** With an import such as `import static tools.Tools.save`,
  `save("a")` in a subclass means the imported method, because the private one isn't inherited. Codalu rules the imported
  one out.
- **Syntax that is new in Java 25** (`import module`, code before `super()`) makes a file a coverage gap.

### C#

C# uses the same rules as Kotlin and Java, with a namespace as the package. `Save` of the class `Store` in
`Store.cs` with `namespace Shop` is `Shop.StoreCs.Store.Save`. A constructor is a unit named `constructor`,
also one in the header of a class or record. A property is a unit if it has code or another class can supply
it, and a setter with code is one of its own. An indexer is called `Item`, an operator `op_Addition` and so on.

| What the code does | How Codalu answers |
| --- | --- |
| `shape.Draw()` | `covered` for each class that implements `IShape`, and for each `override`. A method with `new`, or without either word, is another method. |
| `Clock.Now()` | The class in the nearest namespace: the one around the call, then those around that, then the opened ones. A `global using` opens a namespace for every file. |
| `rule.Check()` for a `Rule<int>` | Only the method of `Rule<T>`. `Rule` and `Rule<T, TValue>` are other classes, and methods can differ in their type parameters too. |
| `store.Load()` for a `partial class` | The files of the class share their members, base classes and uses. |
| `money.Show()` | A method of `Money` first, then the extension methods in the namespaces the file opens. `Formats.Show(money)` reaches them too. |
| `Print(1)`, `Print(time, brief: true)` | One overload, if the types of the arguments are known for certain. Names and default values count, `int?` is another type than `int`, and a private overload is none for other classes. |
| `Point point = new(1)`, `Take(new(1))` | The constructor of the class that the place asks for. |
| `Run(store.Save)`, `store.Changed += Later` | The method is a use, although nothing calls it there. |
| `foreach`, `using`, `a + b`, `store[1]` | `GetEnumerator`, `Dispose`, `op_Addition` and `Item` are used. |
| `#if DEBUG` … `#else` … `#endif` | All branches are read, because the build decides which one counts. If a branch cuts through a declaration, the words of the others are `unknown` uses. |

Codalu doesn't run `dotnet` and doesn't read assemblies. These are the limits:

- **Project files aren't read.** A name that only `<Using Include="..." />` in a `.csproj` file opens stays
  `unknown`. In a checkout with several projects, a `global using` counts for all of them.
- **Visual Basic, F#, Razor and `.cshtml` files aren't read.** Each one in a project with C# code is a coverage gap.
- **`dynamic`, reflection and source generators aren't seen.**
- **Conversions, `ToString`, `Equals`, `GetHashCode` and finalizers have no rows.** Nothing in the source shows where
  a conversion runs. They're listed under `bindings` as `convention.<name>`.
- **The type of a generic result is mostly unknown.** After `store.Kept()` with `T Kept<T>(this T value)`, calls are
  `unknown`.

### C, C++ and CUDA

What a name means here depends on macros, headers and compiler flags. Codalu doesn't try to
work that out. It does what you'd do by hand: it searches for the name as a whole word, leaves out
comments and strings, and asks `clangd` what each hit refers to.

A unit is a function, a method, a prototype, a class, or a macro with parameters. It's named after its
file and its place in it: `Store::get` in `src/store.cpp` is `src.store_cpp.shop.Store.get`.

| Use of `save` | Without `clangd` | With it |
| --- | --- | --- |
| a call, and only one function of the project has that name | `reaches` | |
| the prototype, for its definition, and the other way round | `reaches` | |
| another file, for a `static` function, something in an unnamed namespace, or a class of a source file nobody includes | `ruled_out` | |
| a member, a qualified name, or one of several functions | `unknown` | `reaches` or `ruled_out` |
| a call of a virtual method that the target may override | `unknown` | `unknown` |
| a call through a function pointer, or one that depends on a template parameter | `unknown` | `unknown` |

`callees` lists all declarations of what is called, so a reviewer gets the documentation from the header.

Without a `compile_commands.json` in the project or in `build`, Codalu guesses a command for each file: the
language from the ending, the include directories from the `#include` lines and the files they
fit. `flags` in the setup adds to that. If the CUDA SDK isn't in `/usr/local/cuda`, the header
[`cuda.h`](crates/codalu-cli/src/type_oracle/cuda.h) stands in for it.

These are the limits:

- **Overloads with the same number of parameters count as one function.**
- **Destructors and operators have no uses**, because their uses don't spell the name. `impact` reports only
  their other declarations.
- **A macro isn't expanded.** The names in its text are uses that belong to the macro.
- **Macros that replace syntax**, such as `BEGIN_NAMESPACE`, can hide where a function starts or ends. Its
  uses are still found, but may be listed for the wrong function.
- **Files with other endings**, such as `.impl`, aren't read.
- **`.c` and `.h` files may use C++ keywords as names.** `new(1)` there is a use of a function `new`. In a
  C++ header a word such as `class` is therefore listed as well, if the project has a C function of that name.
- **An `#include` that names a macro isn't followed.** A `static` function of a source file that is only
  included that way is ruled out there.
- **`clangd` has 5 s for a lookup.** In ThunderKittens, a CUDA library of templates, that settles about
  a quarter of the open places. In a plain C++ project it settles nearly all.

### Configuration files

Hydra can select a Python class from YAML even when no Python file imports
`ParserConfig` directly:

```yaml
parser:
  _target_: com.codalu.ParserConfig
  encoding: utf-8
```

The answer includes `parser._target_` and the argument name `encoding`, and
flags unresolved interpolations (without running Hydra or composing OmegaConf
files).

In YAML, JSON, and XML, a qualified name like `com.codalu.ParserConfig.get`
matches a project definition in any key or value, even outside `_target_`, while
a bare `get` in an ordinary field is ignored. By default `config_names` is
`"lookups"`, so a short name in an explicit lookup slot such as `_target_: get`
still counts as a candidate; set `"config_names": "qualified"` in `open` to
skip those short names too (Python's `getattr(obj, "get")` still counts in
either mode).

An absolute source path or a path relative to the checkout or config directory
produces an `unknown` `source_path` site because a file path alone doesn't say
which function is used. Codalu only matches paths against files already in the
index and never follows a config path to read files outside it.

## Comparing two versions

A caller can change behavior without a single edit to its own file. Suppose
`mylib/__init__.py` swaps one line:

```diff
-from .local import save
+from .remote import save
```

Clients still import `mylib.save`. The new index tells you which calls now reach
the remote implementation, while the old index tells you which ones used to
reach the local one. That's why the worker keeps immutable snapshots called
**views**: compare two views with `changes`, inspect `bindings` for both
destinations, and query `impact` on both to see which callers relied on each.

For repeated queries, run `codalu serve` — it accepts one JSON-RPC 2.0 request
per line on stdin and writes replies to stdout. The optional Python client
manages this subprocess for you using only the standard library (Python 3.11+).

In this example, we delete `storage.py` in memory without touching disk and
check which callers used to reach `save`:

```sh
PYTHONPATH=python python3 - <<'PY'
from codalu import Worker

with Worker() as worker:
    old = worker.call("open", root="examples/backup")["view"]
    new = worker.call("view", base=old, files={"storage.py": None})["view"]
    changes = worker.call("changes", old=old, new=new)
    print(changes["candidates"])
    result = worker.call("impact", old=old, new=new, targets=["storage.save"])
    print(result["coverage_gaps"])
    for site in result["sites"]:
        version = "before" if site["view"] == old else "after"
        print(version, site["owner"], site["kind"], site["answer"])
PY
```

`changes["candidates"]` includes `storage.save`. Before the deletion, both the
import and the call reach it; afterwards, `app.py` still refers to `save` but
the definition is gone, so both sites come back as `unknown` (while the file on
disk stays untouched).

In `files`, a string replaces a file's contents in memory and `null` removes it;
omit `files` to refresh from disk. If another edit arrives while you're still
reviewing, compare the latest view against the **last one you finished
reviewing** so you don't drop changes from the earlier edit.

When a reviewer confirms a broken agreement, the Python helper
`conflict_unit(changes, obligation)` identifies the single changed unit to flag
for a single edit (the new use, the declaration, or the implementation). If it
returns `None` — because two snapshots can't order multiple edits inside one
batch — keep one finding on the agreement and inspect the edit history.

### Worker requests

Run `codalu schema` for the full JSON Schema of all requests. When a comparison
spans two views, every site and coverage gap carries the ID of the view it came
from.

`codalu protocol-version` prints the protocol's version as one integer (now
`2`). The number is raised with every change to the requests, the replies or
their meaning, so compare it before you rely on a reply's shape.

Every coverage gap has a `path`: the checkout-relative file the gap is about, a
name below `@deps/` for a dependency declaration outside the checkout, or
`null` for a gap about no single file (an ambiguous configured binding, a lost
worker).

| Request | Parameters and result |
| --- | --- |
| `open` | `root` and optional scopes or `declared_bindings`/`excluded_bindings`. Returns a view ID and scan summary. |
| `view` | `base` and optional `files` or updated `declared_bindings`/`excluded_bindings`. Returns another handle, possibly with the same ID. |
| `release` | `view`. Release once per successful `open` or `view`. Process exit frees all handles. |
| `changes` | `old`, `new`. Reports changed units, bindings, obligations, `protocol_matches`, and `protocol_unmatches`. |
| `impact` | `view` or `new`, optional `old`, and `targets`. Each site says which view it came from; includes relevant `protocol_matches`. `confined` maps a target to the function around it if the target is a local function that never leaves it: nothing inside uses its name for more than a call. For a function in a callback that is the callback's scope. Such a target has no users elsewhere, so coverage gaps in other files don't concern it. Optional `type_oracles` names type checkers to ask about the `unknown` sites ([Type checkers](#type-checkers)). A site it settled has `"type_oracle": true`, and `type_oracle` of the reply says how many were asked about and settled, how long it took, and any problem. |
| `unit`, `callees` | `view`, `target`. Inspect a definition or the definitions it uses. |
| `outline`, `types` | `view`. Supply `path` for a file outline; `types` returns the type hierarchy across the view. |
| `parse` | `path`, `text`. The units of a text that belongs to no view, such as a file as it will be after an edit: name, kind, lines, signature, documentation, and the names its own code binds (`binds`: imports, constants, attributes, parameters). `imports` lists those that an import alone binds; `changes` has a row for each of them that means something else in the later view. `outline` has the same fields. `gaps` holds syntax errors. Reads no file and needs no `open`. |
| `bindings` | `view`, optional `target` or witness `path`. Lists obligations, witnesses, and pending `protocol_matches`. |
| `duck_types` | `view`, optional `path`, `include_external` (default `true`), `min_members` (default `1`). Grouped untyped/`Any` receiver profiles, matching protocols/classes, and fan-out-ranked origins. |
| `stats`, `lint` | `view`. Counts and timings, or annotation and lookup diagnostics. |

If the worker stops or crashes, discard its handles, reopen the checkout, and
supply any old contents as an overlay if you still need them. The Python client
kills the worker if a request exceeds `request_seconds` (60 by default). Use
`worker.call_or_gap(...)` to turn a failed request into a coverage gap instead
of raising, and check `coverage_gaps` before trusting the rest of the reply.

### Refreshing a checkout

On Unix, a disk refresh compares each file's size, modification time, change
time, device, and inode. Files modified within two seconds of the previous scan
are re-hashed even when their timestamps match (so a same-size rewrite in the
same timestamp window can't slip past). Pass `full_hash=True` to
`worker.call("view", base=old, full_hash=True)` to re-hash every file's bytes;
non-Unix platforms always reread bytes. The worker uses up to eight indexing
threads unless you set `RAYON_NUM_THREADS`. Memory figures in `parse-check` and
`tools/benchmark.py` are optional and currently Linux-only.

## Scanning for implicit duck typing

In Python and TypeScript, code often relies on implicit duck typing — calling
`obj.flush()` and `obj.close()` on an unannotated parameter, an `Any`/`object`
value, or the return value of an unannotated factory — without naming a
`Protocol` or concrete type. That hides the expected contract from readers and
leaves those call sites `unknown` during honesty checks.

Use `duck_types` to scan Python (`.py`, `.pyi`) and TypeScript (`.ts`, `.tsx`,
`.mts`, `.cts`) files in judgement scope for these unformalized contracts. Plain
JavaScript (which has no type-annotation syntax) and Rust (which is statically
typed) are skipped.

```sh
codalu duck_types .
codalu query duck_types . '{"analysis":["src","tests"],"source_roots":["src"],"judgement":["src"],"min_members":2}'
```

The JSON reply contains two ranked lists:

- **`profiles`** — one entry per `(owner, receiver)` showing the observed
  `called_methods` (with call arities), `read_attributes`, `written_attributes`,
  upstream `origins`, and any `matching_protocols` or `matching_classes`
  (capped at 10, with `matching_class_count` for the total) already in the
  project that satisfy all observed members. External/stdlib methods like
  `obj.close()` are included by default (`"include_external": false` restricts
  the scan to project-defined member names).
- **`origins`** — upstream unannotated parameters, attributes, and factories
  ranked by how many profiles and sites depend on them, so an LLM or developer
  can formalize the highest-leverage boundaries first.

Codalu stays read-only and never edits source files; an LLM or developer decides
whether to reuse an existing `Protocol`, introduce a new one, or add a concrete
annotation.

## Projects in one checkout

Suppose two services both import `store` from their own `src/store.py`. Give
each service a name in the `open` request so that `orders::store.save` and
`billing::store.save` remain distinct. An editor or Calu can supply these paths
from its project settings. The worker doesn't load an editor or run a build.

```json
{
  "root": "/work/shop",
  "projects": [
    {
      "name": "orders",
      "root": "services/orders",
      "source_roots": ["src"],
      "test_roots": ["tests"],
      "search_roots": [".venv/lib/python3.12/site-packages"],
      "depends_on": ["common"]
    },
    {"name": "billing", "root": "services/billing", "source_roots": ["src"]},
    {"name": "common", "root": "shared", "source_roots": ["src"]}
  ],
  "exclude": ["services/orders/src/generated"],
  "judgement": ["services/orders", "services/billing"]
}
```

Each project root is relative to the checkout, while `source_roots`,
`test_roots`, and `search_roots` are relative to that project (dependency paths
in `search_roots` can also be absolute). Always use `/` in relative paths, even
on Windows; only the checkout `root` itself is a native path. Both source and
test roots act as import roots, and omitting `source_roots` includes the whole
project directory. Give each Rust crate its own project so its `crate::` paths
resolve locally.

The longest matching root owns each file, and no two projects can claim the
same root. For Python imports, Codalu checks the importing project first and
then the projects listed in `depends_on`, recording a coverage gap if two
dependencies supply the same import. Use `outline` to inspect a file's assigned
project, module, and `root_kind`.

### Rust workspaces

For a Rust workspace, list the crates each project imports in `depends_on`: if
`cli` depends on `file-io`, a call to `file_io::read()` in `cli` reaches
`file-io::crate.read` (Codalu converts hyphens to underscores when matching
crate imports, or you can name the project after the crate's import name if it
differs from the directory). When a crate has both `lib.rs` and `main.rs`, the
library keeps the `crate` prefix and the binary uses `binary`; integration
tests like `tests/check.rs` under `test_roots` use `tests.check`. Check for
`#[path]` attributes in tests before narrowing `source_roots` to `["src"]` —
some tests pull in helpers from `examples/`, so omitting `source_roots` while
keeping `test_roots: ["tests"]` keeps those files indexed.

In a Python extension project, set `judgement` to your Python source and test
roots if you only care about Python callers — that keeps unrelated Rust calls
to methods like `new` out of the report.

## Optional Python tools

### Installed packages

You can pass `search_roots` to `open` with directories containing Python packages
or stubs (for example `.venv/lib/python3.14/site-packages`). The worker loads
declarations on demand — reading only the modules and re-exported bases, aliases,
or signatures referenced by project files — without importing any code or flooding
missing-dependency gaps for the Python standard library. Run it as an ordinary
user who can read the files you intend to inspect.

### Checking against a test run

`codalu.observations(root, view)` traces Python calls in the current thread
during a test — including import-time calls — while filtering out PEP 649
compiler-generated `__annotate__` frames (explicit `def __annotate__` functions
written in source are still kept). Pass the recorded rows to
`codalu.compare_observations(worker, view, rows)` to compare them against
independent static `impact` answers:

- Each yielded `(observation, match)` pair maps a runtime call to the static
  answer (`reaches`, `covered`, `unknown`, or `convention`) that accounts for
  it.
- `convention` means the call is covered by a language-convention obligation
  (such as `len`) where Codalu deliberately omits individual sites.
- `None` means the call is unexplained — including whenever static analysis
  ruled out the observed position.

Use `codalu.missing_edges` to filter directly to unexplained calls, and check
`coverage_gaps` separately.

## Running the tests

Build the release binary first or set `CODALU` to its path:

```sh
cargo build --locked --release
cargo test --locked --workspace
python3 -m unittest discover -s tests
```

The scenario tests run fresh workers against temporary directories. The runtime
tests also execute small fixtures in Python (and, when installed, Node.js and
Rust) and compare observed calls against static answers without feeding any
trace data to the worker.

Additional evaluation scripts in `tools/` (run from `lib/codalu` inside a Calu
checkout):

- `python3 tools/check_history.py` replays two historical Calu edits in
  temporary directories without executing the old code.
- `python tools/check_trace.py` (with Calu's dev environment active) traces the
  process-identity tests and checks observed calls by owner and line; pass
  `--expanded` to run 21 unit test suites, or `--root` to point at another
  trusted Calu checkout (runs pytest locally).
- `python tools/compare_calu.py` compares three targets against Calu's word
  search and prints timings and unmatched locations.
- `python tools/compare_history.py --start 6b385ef3 --count 36` replays 36
  historical Python edits in temporary directories to compare caller counts and
  log word hits for inspection, without running archived code or making model
  calls.

To inspect the Rust and Python API contracts (including private helpers), build
the local docs:

```sh
cargo doc --workspace --no-deps --document-private-items
python3 -m pydoc ./python/codalu.py
```

Open `target/doc/codalu/index.html` for the worker or
`target/doc/codalu_core/index.html` for name resolution; each language adapter
also builds its own crate docs.

## Adding a language

[Adding a language to Codalu](ADDING_A_LANGUAGE.md) walks through a re-export
edit from parser to caller lookup, compares the Python, TypeScript, Rust, Kotlin, Java, and C#
adapters, and shows how to test a new one. This checkout also ships the
`codalu-add-language` skill for Codex, Claude, and Antigravity.

## Current limits

Codalu doesn't run Cargo, expand Rust macros, or evaluate `cfg` attributes, so
glob imports, custom build targets, path overrides on inline modules, and files
compiled under multiple module names need extra care. A Rust `impl` can live in
a different file from its type: Codalu follows imports to link them (including
cross-file PyO3 `#[pyclass]`/`#[pymethods]` constructors) and disambiguates
multi-trait calls written with UFCS (`<X as Trait>::method`), while unqualified
calls to two traits with the same method name stay conservatively `unknown`.
TypeScript resolution reads `tsconfig.json` `paths` and `baseUrl` from the
view, but doesn't read `package.json` exports or `node_modules`. Names computed
at runtime, arbitrary wrappers, and callbacks stored and invoked later can
escape lookup, and generic types, overloads, and multi-branch assignments can
leave multiple candidate answers. See [the work plan](TODO.md) for current
status and benchmark results.

The worker shares unchanged syntax with the base view and reuses lookup tables
for function-body edits (recomputing transfer evidence only for the edited
files, even when local variables or site indices shift). Changes to
declarations, imports, or externally visible module/class bindings trigger a
full rebuild.

## License

[MIT](LICENSE), copyright 2026 Kai Londenberg.

The Kotlin adapter links the crates `ktrs-lexer`, `ktrs-parser` and `ktrs-syntax`.
They contain code from the Kotlin compiler under the Apache License 2.0, and the
published crates have no license files. The [license](licenses/ktrs/LICENSE-APACHE)
and the [notice](licenses/ktrs/NOTICE) of ktrs are therefore copied here. Pass both
on with the program.
