# Fast code lookups for calu

Codalu is a fast, standalone indexing core for Python, TypeScript, JavaScript,
and Rust. Its primary job is answering **"what calls this?"** (`impact`) —
finding every unchanged caller, alias, re-export, or config reference that could
rely on a changed function, method, or class. Alongside caller lookup, it also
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

**Why speed is a primary motivator.** In theory, an LLM armed with full-text
search (`grep`/`ripgrep`) could answer all of these questions without an index.
In practice, doing that on every edit is far too slow and token-expensive for
near-realtime code honesty checking. Codalu keeps an in-memory index in a single
Rust binary so cold opens finish in fractions of a second (around 0.4 s on Calu,
~3 s on a 1,500-file / 35,000-unit polyglot Python + Rust repo), incremental
single-file edits take ~1–11 ms, and `impact` / `callees` queries typically
answer in milliseconds. Codalu stays a fast, config-driven core; the host
application (Calu) supplies project layout, excluded worktrees or ignored
directories, and cached protocol verdicts.

We're building Codalu as part of Calu, a tool that supervises Claude Code.
One of Calu's checks is **code honesty**: can you tell from a function's name
and documentation what it does? Suppose `backup()` calls `storage.save()` and
promises that your data stays on this machine. Someone changes `save()` to send
a copy to a server and updates its docstring. The diff looks fine, but the
promise in `backup()` is now false. To catch this in near-realtime, Calu asks
Codalu for the callers of `save()` (including `backup()`), inspects their
callees' promises, and checks any affected protocol or inheritance obligations.

You can use Codalu independently of Calu. While we continue measuring edge
cases on live checkouts, Calu keeps its existing reference search for
enforcement.

## Prerequisites and building

- **To build and run the `codalu` binary:** Rust 1.98 or later and Cargo
  (`rustc --version`, `cargo --version`). The compiled binary is standalone and
  needs no Python, database, language server, or model account.
- **Optional (Python wrapper & test suite):** Python 3.10+ (`python3`) if you
  use [`python/codalu.py`](python/codalu.py) or run the scenario test suite.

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

The [example project](examples/backup/app.py) has two files.
[`storage.py`](examples/backup/storage.py) defines `save`. In `app.py`,
the import gives it another name.

```python
from storage import save as persist
```

The command reads the files without running them. Look at `sites` in
the JSON output. You'll find two uses of `storage.save`.

| Location | Owner | Kind | Explanation |
| --- | --- | --- | --- |
| `app.py` line 5 | `app` | `import` | The module gives `save` the name `persist`. A change could make the alias misleading. |
| `app.py` line 18 | `app.backup` | `call` | The function calls `persist(destination, data)`. This is the caller we wanted. |

You can follow the same call in the other direction. If you're reviewing
`backup`, use `callees` to see the signature and documentation of `save`.

```sh
codalu query callees examples/backup '{"target":"app.backup"}'
```

## Searching your own project

Run `codalu impact ROOT TARGET` with the directory you want to search
and the name of a definition. Names include the module. A shorter suffix
works when it's unique. If you're unsure of the name, inspect the file
with `outline`.

```sh
codalu query outline examples/backup '{"path":"storage.py"}'
codalu stats examples/backup
```

By default Codalu reads every supported file under the root, including
hidden and ignored files. It skips `.git` and doesn't follow symlinks.
A virtual environment, `node_modules`, `target/`, or a hidden subfolder holding
additional git worktrees (such as `.worktrees/`) can easily dwarf or duplicate
the active checkout. Pass `analysis` and `exclude` so Codalu indexes only the
active tree (when embedded in Calu, Calu supplies these paths automatically).
For a checkout with code in `src/` and tests in `tests/`, you can limit
the search to those directories.

```sh
codalu query impact . '{"analysis":["src","tests"],"source_roots":["src"],"judgement":["tests"],"targets":["storage.save"]}'
```

In this example `src/storage.py` supplies the definition `storage.save`.
We read both directories for evidence (`analysis`), use `src` as an
import root (`source_roots`) and report uses only in `tests` (`judgement`).
Omit `judgement` to see callers in the application too. `exclude` removes
paths from the analysis. Use the same settings for `outline` when looking
up a name.

## Reading an impact report

Check `coverage_gaps` first. An unreadable file, a syntax error or a
lookup that exhausted its work budget can leave a search incomplete. If
you expected a caller and see an empty list, check the scope and the
`limits` too. Files in unsupported languages need a separate search.

A **site** is one place the code might use the target. Its `owner` is
usually the function, method or module a reviewer would read. Several
sites can belong to the same owner. The `reason` explains the answer at
each site.

| Answer | Meaning |
| --- | --- |
| `reaches` | The code refers to the target. Check the owner's promises against the change. |
| `covered` | The call can reach the target through another declaration, such as a base method. Check the implementation against that declaration. |
| `unknown` | Codalu couldn't establish where the call goes. Check `review` and the reason. |
| `ruled_out` | Codalu found evidence that this use refers to something else. Inspect the reason if you expected a match. |

`review: true` asks you to read the owner. `review_owners` counts distinct
owners across the query. Obligations, described below, are separate checks.
The answer counts include every site, including those you can set aside.

Source locations include the path, a one-based line number and the file’s
content hash. `column` counts UTF-8 bytes from zero on that line. `start`
and `end` count bytes from the start of the decoded UTF-8 text, with `end`
just past the use.
Definitions that share a name, such as a getter and setter, can have
suffixes like `#2`.

## Finding possible calls and explaining away matches

A full-text search for `get` finds both `config.get("encoding")` and
`headers.get("Accept")`. If we changed `ParserConfig.get`, we'd like
to explain away the second match as soon as we know `headers` is a
dictionary with its own `get`.

Codalu indexes names in source expressions so it can start with a broad
search without reading every file again for each query. It follows aliases
like `persist` and looks for language constructs that can call a method
without spelling its name. Then it uses imports, assignments and type
declarations to explain away matches. When the receiver type is missing,
a call like `x.get(key)` usually stays `unknown`.

In source that parses, a mention in a comment or a type annotation alone
won't count as a call. For a broken file, Codalu falls back to word hits
in the **current** text and reports a gap. The last successful parse could
be missing the call you just added.

### Calls through a base class or interface

Suppose `render(d: Drawable)` calls `d.draw()`. The author of `render`
can rely on the promises in `Drawable.draw`. If the project passes a
`Shape` to `render`, each kind of shape that can arrive there must keep
those promises. We call the check of `Circle.draw` against `Drawable.draw`
an **obligation**. Each place that establishes the relationship is a
**witness**.

If `Circle.draw` starts erasing a drawing it promised to preserve, even
300 uses of shapes as drawables give us just one agreement to check.
Report the conflict once on the edit that broke it. Cite a use that shows
the problem. We can fix the implementation or stop passing incompatible
shapes. An independent promise that every shape is drawable still holds.

The worker reports the evidence. The reviewer decides whether the
agreement holds.

- `check: "conformance"` means Codalu found a declared relationship (inheritance,
  an inline `# codalu: implements Proto` comment, caller-supplied `declared_bindings`,
  or a language convention). `check: "compatibility"` means code directly passes a
  value into that role. `check: "potential"` means a class structurally matches a
  named `Protocol` (method names and relaxed call signatures, plus attributes for
  read-only `@property` requirements) and hasn't been confirmed or excluded yet.
- Pass `declared_bindings` and `excluded_bindings` (`[{"provider": ..., "protocol": ...}]`)
  to `open` or `view` to supply cached oracle verdicts. Pending matches appear in
  `protocol_matches` on `bindings`, `impact`, and `changes`; if an edit breaks a
  previously matching class, `changes` reports it in `protocol_unmatches`.
- If a required method disappears, `implementation` can name the class
  and `unresolved_member` the method. Check for a dynamically supplied
  implementation before drawing a conclusion.
- If the declaration leaves the changed behavior open, pass
  `"selectors": true` to `impact` to find the code that chose this
  implementation. For example, a sort function can call any comparator
  it was given. The caller chose the one that logs every comparison.

Every `unknown` site carries `review: true` so nothing gets silently dropped.
A caller with many `unknown` sites can bulk-prefilter them with a few lines of
context before running full honesty reviews.

Codalu doesn't interpret prose. If a docstring promises that every
`Shape` works as a `Drawable`, a reviewer should check that promise.
A test can also make the relationship visible to Codalu.

```python
def test_shape_preserves_drawing() -> None:
    shape: Shape = Circle()
    canvas = ["previous"]
    render(shape, canvas)
    assert canvas == ["previous", "circle"]
```

The `Shape` annotation gives Codalu a reason to check the whole family.
The test itself exercises only `Circle`. Add cases for the other shapes
you rely on.

## Language and library support

| Source | Examples of supported lookups |
| --- | --- |
| Python and `.pyi` stubs | Imports, re-exports, decorators and functions passed as values. For `sorted(items, key=score)`, Codalu finds the code that chose `score`. |
| TypeScript and JavaScript, including TSX and JSX | Relative imports, `tsconfig.json` `paths`/`baseUrl`, barrel exports, interfaces, structural `type` aliases, property signatures, accessors, and inline `// codalu: implements` annotations. A class can supply an interface without an `implements` clause. |
| Rust | Grouped and renamed imports, explicit and reference/smart-pointer/blanket trait implementations, multi-trait UFCS (`<X as Trait>::method`), and calls through trait objects. A call inside `assert!(save())` stays `unknown` because Codalu doesn't expand macros. |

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

**PyTorch.** If `model` is a known `torch.nn.Module` subclass,
`model(batch)` can reach `forward`. An override of `__call__` can change
the route. A call to `register_forward_hook` tells you which callback
was registered. It doesn't tell you which hooks are still installed when
a particular batch runs.

**PyO3.** A Rust `#[pyclass(name = "Model")]` on `PyModel` gives
Python clients a name to call, such as `native.Model()`. Codalu looks
for that name in Python and Hydra/YAML `_target_` configs when the class,
its `#[new]` constructor, or its `__call__` operation changes — even
when `#[pyclass]` and `#[pymethods]` live in different Rust modules. It
also reads names on `#[pyfunction]` and `#[pymethods]`, follows Python
import aliases and separates getter reads from setter writes. Inspect
`python_exports` in the Rust file's `outline`. Matches stay `unknown`
because a name doesn't prove which extension Python loaded or what it
registered.

### Rust traits, macros and attributes

A text search for `fmt` won't find `println!("{key}")`. For an explicit
`impl Display for Key`, look under `bindings` for the obligation to
`std.fmt.Display.fmt`. A `Debug` implementation on the same type
gets a separate entry. The same rule applies to common operators,
iteration, copying, and `Drop`. For `Default`, `From`, `TryFrom`, `FromStr`,
and `Future::poll` (which construct or convert values or can do arbitrary work),
Codalu reports the standard-library obligation **and** still looks up explicit
callers such as `Config::default()`, `Page::from(n)`, `Config::from_str(s)`,
and `job.await`.

Look for these cases in `impact`.

- A field marked `#[serde(deserialize_with = "decimal_text")]` can call
  `decimal_text`. Codalu reports a possible macro use owned by the
  enclosing struct or enum. It also recognizes Serde's `default`,
  `serialize_with`, `skip_serializing_if` and `with` paths.
- A literal `#[path = "../helpers.rs"] mod support;` can redirect
  `support::read()` to a file named `helpers.rs`. The file needs to be
  in the indexed roots. A missing file gives a coverage gap.
- `include_bytes!("parser.rs")` can depend on every byte of the file.
  The site is an `include`, marked `unknown`. Codalu recognizes literal
  paths in `include!`, `include_str!` and `include_bytes!`. A computed
  `include!` path gives a gap because the generated source could contain
  more callers.

### Configuration files

Hydra can select a Python class from a YAML file. In this example, the
application may never import `ParserConfig` directly.

```yaml
parser:
  _target_: com.codalu.ParserConfig
  encoding: utf-8
```

The answer includes `parser._target_` and the argument name `encoding`.
Codalu flags unresolved interpolations. It doesn't run Hydra or compose
OmegaConf configurations.

In YAML, JSON and XML, `com.codalu.ParserConfig.get` can match a project
definition in an ordinary key or value, even outside `_target_`. A bare
`get` in an ordinary field is ignored. By default, `config_names` is
`"lookups"`, so a short name in an explicit lookup slot such as
`_target_: get` is still a candidate. Set `"config_names": "qualified"`
in `open` to skip those short names too. Python's `getattr(obj, "get")`
still counts in either mode.

An absolute source path or a path relative to the checkout or config
directory gives a `source_path` site. Its answer is `unknown`. A path can
identify a file without saying which function it uses. Codalu compares
paths with files already in the index and never follows a config path
to read another file.

## Comparing two versions

A caller can change meaning without a single edit to its file. Suppose
`mylib/__init__.py` changes one line.

```diff
-from .local import save
+from .remote import save
```

The client still imports `mylib.save`. The new index tells you which
calls reach the remote implementation. To see which calls used to reach
the local one, you also need the old index. The worker keeps immutable snapshots called
**views**. Compare two views with `changes` and look in `bindings` for
both destinations. Ask `impact` about both to see which callers relied on
each one.

For repeated queries, run `codalu serve`. It accepts one JSON-RPC 2.0
request per line on stdin and writes replies to stdout. The optional
Python client starts this process for you. Here's a complete example
using Python 3.11 or later and the standard library.

We'll delete `storage.py` from the example project in memory and look
for calls that used to reach `save`.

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

The candidates include `storage.save`. Before the deletion, the import
and the call both reach it. Afterwards, `app.py` still refers to `save`,
but the worker can no longer find the definition. Both sites come back
as `unknown`. The actual file is still on disk.

In `files`, a string replaces a file's contents and `null` removes it.
Omit `files` to refresh from disk. If another edit arrives while you're
reviewing, compare the latest view with the **last one you finished
reviewing**. Otherwise you can lose a change from the first edit.

When a reviewer confirms a broken agreement, the Python helper
`conflict_unit(changes, obligation)` suggests one unit to flag for a single
edit. That might be the new use, the declaration or the implementation.
If it returns `None`, keep one finding on the agreement and check the edit
history. Two snapshots can't tell you which edit in a batch came last.

### Worker requests

Run `codalu schema` for the request schema. When a comparison spans
two views, each site and coverage gap carries the ID of its view.

| Request | Parameters and result |
| --- | --- |
| `open` | `root` and optional scopes or `declared_bindings`/`excluded_bindings`. Returns a view ID and scan summary. |
| `view` | `base` and optional `files` or updated `declared_bindings`/`excluded_bindings`. Returns another handle, possibly with the same ID. |
| `release` | `view`. Release once per successful open or view. Process exit frees all handles. |
| `changes` | `old`, `new`. Reports changed units, bindings, obligations, `protocol_matches`, and `protocol_unmatches`. |
| `impact` | `view` or `new`, optional `old`, and `targets`. Each site says which view it came from; includes relevant `protocol_matches`. |
| `unit`, `callees` | `view`, `target`. Inspect a definition or the definitions it uses. |
| `outline`, `types` | `view`. Supply `path` for a file outline. The type hierarchy covers the view. |
| `bindings` | `view`, optional `target` or witness `path`. Lists obligations, witnesses, and pending `protocol_matches`. |
| `duck_types` | `view`, optional `path`, `include_external` (default `true`), `min_members` (default `1`). Grouped untyped/`Any` receiver profiles, matching protocols/classes, and fan-out-ranked origins. |
| `stats`, `lint` | `view`. Counts and timings, or annotation and lookup diagnostics. |

## Scanning for implicit duck typing

In Python and TypeScript, code often relies on implicit duck typing — calling
`obj.flush()` and `obj.close()` on an unannotated parameter, an `Any`/`object`
value, or the return value of an unannotated factory — without naming a
`Protocol` or concrete type. That hides the expected contract from readers and
leaves those call sites `unknown` during honesty checks.

Use `duck_types` to scan Python (`.py`, `.pyi`) and TypeScript (`.ts`, `.tsx`,
`.mts`, `.cts`) files in judgement scope for these unformalized contracts. Plain
JavaScript (no type-annotation syntax) and statically typed nominal languages
(Rust, Kotlin, Java) are skipped.

```sh
codalu duck_types .
codalu query duck_types . '{"analysis":["src","tests"],"source_roots":["src"],"judgement":["src"],"min_members":2}'
```

The JSON reply contains two ranked lists:

- **`profiles`** — one entry per `(owner, receiver)` showing the observed
  `called_methods` (with call arities), `read_attributes`, `written_attributes`,
  upstream `origins`, and any `matching_protocols` or `matching_classes` already
  in the project that satisfy all observed members. External/stdlib methods like
  `obj.close()` are included by default (`"include_external": false` restricts
  the scan to project-defined member names).
- **`origins`** — upstream unannotated parameters, attributes, and factories
  ranked by how many profiles and sites depend on them, so an LLM or developer
  can formalize the highest-leverage boundaries first.

Codalu stays read-only and never edits source files; an LLM or developer decides
whether to reuse an existing `Protocol`, introduce a new one, or add a concrete
annotation.

If the worker stops, discard its handles. Reopen the checkout and supply the old
contents as an overlay if you still have them. The Python client stops the
worker when a request exceeds `request_seconds` (60 by default). Use
`worker.call_or_gap(...)` if you want a failed request reported as a coverage
gap. Check for that gap before reading the result fields.

### Refreshing a checkout

On Unix a disk refresh compares size, modification time, change time, device
and inode. Files modified within two seconds of the previous scan get hashed
again even if the timestamps match. To check every file's bytes, call
`worker.call("view", base=old, full_hash=True)`. Other platforms
reread the bytes. The worker uses up to eight indexing threads unless
you set `RAYON_NUM_THREADS`. Memory figures in `parse-check` and the
benchmark are optional and currently available on Linux.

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

Each project root is relative to the checkout. Inside a project, source, test
and dependency paths are relative to that project. Dependency paths can also
be absolute. Use `/` in relative paths, including on Windows. The checkout
root itself is a native path. Source and test roots both serve as import
roots. If you omit `source_roots`, the whole project is included. Give each Rust crate its own
project so that its `crate` paths resolve locally.

The longest matching root owns a file. Two projects can't claim the same root.
For Python imports, Codalu looks in the importing project first and then in
the projects listed in `depends_on`. If two of them supply an import, you'll
see a coverage gap. Use `outline` to check a file's project, module and root kind.

### Rust workspaces

For a Rust workspace, pass the crates each project imports in `depends_on`.
If project `cli` depends on `file-io`, a call to `file_io::read()` in
`cli` can reach `file-io::crate.read`. Use the crate's import name as
its project name if it differs from the directory. Codalu changes hyphens
to underscores when matching a Rust import. When both `lib.rs` and
`main.rs` are present, the library keeps the `crate` prefix and the binary
uses `binary`. A Rust file `tests/check.rs` under a declared test root
uses `tests.check`. Check `#[path]` in tests before limiting the source
roots to `src`. Some tests compile helpers from `examples`. You can omit
`source_roots` to include those files and keep `test_roots: ["tests"]`.

In a Python extension project, set `judgement` to
your Python source and test roots if you just want the Python callers.
That saves you from reading unrelated Rust calls to methods named `new`.

## Optional Python tools

### Installed packages

You can pass `search_roots` to `open` with directories containing Python packages
or stubs (for example `.venv/lib/python3.14/site-packages`). The worker loads
declarations on demand — reading only the modules and re-exported bases, aliases,
or signatures referenced by project files — without importing any code or flooding
missing-dependency gaps for the Python standard library. Run it as an ordinary
user who can read the files you intend to inspect.

### Checking against a test run

`codalu.observations(root, view)` records Python calls in the current
thread during a test, including calls made as a module loads, and filters out
PEP 649 compiler-generated `__annotate__` frames while keeping any explicit
`def __annotate__` written in source. Run `codalu.compare_observations(worker, view, rows)`
to compare those observations against independent static `impact` answers. Each
pair contains the observation and the static answer that explains it. A `convention`
match means there's an obligation for an operation like `len` for which the design
deliberately skips individual sites. `None` means the call is unexplained. An
exclusion at the observed position always fails the check. Use `codalu.missing_edges`
to see the unexplained calls, and check coverage gaps separately.

## Running the tests

Build the release binary first or set `CODALU` to its path.

```sh
cargo build --locked --release
cargo test --locked --workspace
python3 -m unittest discover -s tests
```

The scenario tests use temporary directories and fresh workers. The runtime
tests also execute small fixtures in Python and, when installed, Node.js and
Rust. They compare observed calls with static answers before passing any
trace data to the worker.

In a Calu checkout, `python3 tools/check_history.py` checks two historical
edits without executing the old code.

With Calu's development environment active, `python tools/check_trace.py`
traces the process identity tests and compares observed calls by owner and
line. Use `--expanded` for twenty-one unit test suites. You can pass `--root` to
select another trusted Calu checkout. The script runs those tests locally.
`python tools/compare_calu.py` compares three targets with Calu's word
search and prints timings and unmatched locations. For a larger sample,
`python tools/compare_history.py --start 6b385ef3 --count 36` replays 36
changes to Calu's Python code in temporary directories. It compares caller
counts and records the word hits you should inspect. It doesn't run the
archived code or make model requests.

For the API contracts, including private helpers, build the local docs.

```sh
cargo doc --workspace --no-deps --document-private-items
python3 -m pydoc ./python/codalu.py
```

Open `target/doc/codalu/index.html` for the worker or
`target/doc/codalu_core/index.html` for name resolution. Each language
adapter has its own crate documentation.

## Adding a language

[Adding a language to Codalu](ADDING_A_LANGUAGE.md) follows a re-export edit
from the parser through caller lookup. It compares the Python, TypeScript and
Rust adapters and shows how to test a new one. This checkout also has the
`codalu-add-language` skill for Codex, Claude and Antigravity.

## Current limits

Codalu doesn't run Cargo, expand Rust macros or evaluate `cfg`. Glob
imports, custom build targets, path overrides on inline modules and files
compiled under more than one module name need particular care. A Rust
`impl` can live in a different file from its type; Codalu follows imports
to link them (including cross-file PyO3 `#[pyclass]`/`#[pymethods]`
constructors) and disambiguates multi-trait calls written with UFCS
(`<X as Trait>::method`), while unqualified calls to two traits with the
same method name stay conservatively `unknown`. TypeScript resolution reads
`tsconfig.json` `paths` and `baseUrl` from the view, but does not read
`package.json` exports or `node_modules`. A name computed at runtime, an
arbitrary wrapper or a callback stored and invoked later can escape the
search. Generic types, overloads and assignments across branches can leave
several possible answers. See [the work plan](TODO.md) for current status
and benchmark results.

The worker shares unchanged syntax with the base view and reuses lookup tables
for function-body edits (recomputing transfer evidence only for the edited files,
even when local variables or site indices change). Changes to declarations,
imports, or externally visible module/class bindings trigger a full rebuild.

## License

[MIT](LICENSE), copyright 2026 Kai Londenberg.
