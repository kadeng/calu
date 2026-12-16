# Fast code lookups for calu

Codalu finds callers. We're building it as part of Calu to speed up code
honesty checks, and you can use it on its own to review a change.

Suppose `save` used to write to disk and now sends the data to a server.
The docstring on `save` is up to date. What about the caller that still
promises “your data stays on this machine”? Nobody touched that file, so
you won't see it in the diff.

Ask `codalu impact` about `save`. It gives you the places worth reading,
the function or module responsible for each one, and the evidence behind
each answer. A reviewer still has to decide whether the promise holds.
Codalu can miss callers, so Calu still uses its existing reference search
for enforcement.

## Try it

From this directory, build with Rust 1.98.1 and Cargo. You can copy this directory
out of the Calu checkout. The binary needs no Python installation, database,
language server or model credentials.

```sh
cargo build --locked --release
export PATH="$PWD/target/release:$PATH"
codalu stats python
codalu impact python codalu.Worker.call
codalu query callees python '{"target":"codalu.Worker.scan_package"}'
```

The last two commands look at the optional Python client that ships here.
In the first answer, look for the calls in `codalu.Worker.scan_package`.
In the second you'll see the same relationship from the caller's side, with
the signatures and documentation codalu could find.

For a larger checkout, tell codalu where the sources are. This example assumes
packages live under `src/` and you want to review only uses in `tests/`.

```sh
codalu query stats . '{"analysis":["src","tests"],"source_roots":["src"],"judgement":["tests"]}'
```

Paths in those lists are relative to the checkout. Each can name a file or a
directory. By default codalu reads every supported file under the root, including
hidden and ignored files. It skips `.git` and doesn't follow symlinks. A local
virtual environment or `node_modules` can easily dwarf the rest of the project.

Use `/` between path components in JSON requests, including on Windows.
The checkout root itself is a native path. Relative `search_roots` at the
top level start at that checkout.

Linux memory figures in `parse-check` and the benchmark are optional. The
index doesn't use `/proc`. The Unix refresh optimization also works with
macOS file metadata. On other platforms the worker rereads the source bytes.
Indexing uses up to eight threads by default to limit memory use. Set
`RAYON_NUM_THREADS` to choose a different count.

## How we find callers

Start with a full-text search for `get`. If you changed `ParserConfig.get`,
you'd like to keep `config.get("encoding")` and explain away
`headers.get("Accept")`. Both look the same until you know what `config`
and `headers` refer to.

Codalu does the search in two steps.

1. **Find possible uses by spelling.** The worker indexes the names in
   source expressions so repeated queries don't have to grep the checkout.
   It searches both versions of an edit and follows aliases. For example,
   `from storage import save as publish` puts `publish()` on the list for
   `save`. It also looks for calls that don't spell the method name at all,
   such as `model(batch)` for a PyTorch `forward` method.
2. **Explain away unrelated uses.** If we can show that `headers` belongs
   to an unrelated class with its own `get`, the result says `ruled_out`
   and gives the reason. If we can't tell what `headers` is, the site
   stays `unknown` for review. You can inspect both answers.

The index doesn't return every line a raw grep would find. In valid source
it looks for uses, so a comment or a parameter annotation alone won't
produce a caller. If a file won't parse, Codalu searches the current text
for words and reports a coverage gap. It can't explain away a hit using
yesterday's parse. Files outside the supported formats need a separate
search.

A tricky case is a package that changes just one line in `__init__.py`.

```diff
-from .local import save
+from .remote import save
```

A client that imports `save` from the package still calls it the same way.
Compare the two versions with `changes` and you'll see both destinations
as candidates, even if neither function changed. Ask `impact` about both
to see which clients used the old one and which now use the new one.

Suppose `render(d: Drawable)` calls `d.draw()`. If we pass a `Shape`
to `render`, every kind of shape we can pass there must keep the promises
in `Drawable.draw`. If `Circle.draw` starts erasing the canvas, check that
promise once. Even if 300 callers pass a shape, one example is enough
to explain the conflict. We can fix the implementation or stop passing
incompatible shapes. A separate promise that every shape is drawable
would still need to hold.

What if there's another class with a method called `draw`? The name
alone doesn't commit that class to anything in `Drawable`. We can leave
`render` alone when that method changes. A change to `Drawable.draw`
itself is a reason to read `render` again.

## Language and library support

| Source | What to try |
| --- | --- |
| Python and `.pyi` stubs | Follow imports, re-exports, decorators and functions passed as values. For `sorted(items, key=score)`, check the function that chose `score`. A callable object can lead to its `__call__` method. |
| TypeScript and JavaScript, including TSX and JSX | Follow relative imports and barrel exports. Look for an object passed to a function expecting an interface. The object's method can owe the interface its contract even without an `implements` clause. |
| Rust | Look up a grouped `use`, a renamed import, an explicit trait implementation or a call through a trait object. A name in `assert!(save())` stays `unknown` because Codalu doesn't expand macros. |

Some calls depend on conventions a parser alone won't tell you about.

- **Python protocols.** For `len(x)`, iteration, context managers and
  `copy.copy(x)`, check the implementation's obligation to the corresponding
  Python convention. Codalu can report that obligation once instead of
  listing every loop or `with` statement.
- **PyTorch.** If `model` is a known `torch.nn.Module` subclass, a call
  like `model(batch)` can reach `forward`. An override of `__call__` can
  change the route. A call to `register_forward_hook` tells you which
  callback was registered. It doesn't tell you which hooks are still
  installed when a particular batch runs.
- **PyO3.** A Rust `#[pyclass(name = "Model")]` on `PyModel` means we
  should look for `native.Model()` when either the class or its `#[new]`
  constructor changes. Codalu also reads names on `#[pyfunction]` and
  `#[pymethods]`, follows Python import aliases and separates getter reads
  from setter writes. Look at `python_exports` in the Rust file's `outline`.
  These matches stay `unknown` because a name doesn't prove which extension
  Python loaded or what it registered.

### Rust traits, macros and attributes

A search for `fmt` won't find `println!("{key}")`. For an explicit
`impl Display for Key`, look under `bindings` for the obligation to
`std.fmt.Display.fmt`. A `Debug` implementation on the same type
gets a separate entry. The same rule applies to common operators,
iteration, copying, conversions and `Drop`. An explicit
`Future::poll` can do arbitrary work. Codalu reports its trait contract
and looks for code that awaits a value of that type.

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

A Hydra YAML entry such as the following can select a class without a
single Python import in the client.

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
be absolute. Source and test roots both serve as import roots. If you omit
`source_roots`, the whole project is included. Give each Rust crate its own
project so that its `crate` paths resolve locally.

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

The longest matching root owns a file. Two projects can't claim the same root.
For Python imports, codalu looks in the importing project first and then in
the projects listed in `depends_on`. If two of them supply an import, you'll
see a coverage gap. Use `outline` to check a file's project, module and root kind.

Top-level `analysis`, `exclude` and `judgement` paths stay relative to the checkout.
`analysis` limits which files codalu reads and `exclude` removes paths from that
set. `judgement` limits which callers it reports. Here, `common` still supplies
declarations. The same rules apply to overlays. To change them, open a new view.

## Reading an answer

Start with `coverage_gaps`. For example, a half-written file can leave codalu with
only word matches. You'll see a gap for that file even if there were no matches.
When you compare different snapshots, each gap carries the `view` that produced
it. You can tell whether a missing re-export was broken by the edit or repaired.
`limits` lists the assumptions that apply even when the scan went well.

| Answer | What to do with the site |
| --- | --- |
| `reaches` | Read the unit named by `owner` against the changed contract. |
| `covered` | Check the matching obligation before setting this caller aside. |
| `unknown` | Inspect the expression when `review` is true. The reason explains what Codalu couldn't establish. |
| `ruled_out` | Check the reason if you expected this caller to be affected. |

For example, if `Shape.draw` promises to draw without changing the canvas size,
check that `Circle.draw` still keeps that promise. That's an obligation. If the
change concerns something the promise leaves open, pass `"selectors": true` to
`impact` to find code that picked the implementation. The worker never makes
the judgement for you.

`review` tells you whether to look at the caller itself for this target.
`review_owners` counts distinct callers across the batch. The counts by
answer include every site, even those you can set aside. For example,
an unobserved implementation might reach `d.draw()` in a function that
accepts a `Drawable`. Codalu records `unknown` and `review: false` with the
declaration the function relies on. If a value of unknown type enters
the function, look for a `hand_over` site with `review: true` at the input.

### One finding for a broken agreement

For each obligation, `check` says what evidence Codalu found.
`conformance` means there's a declared relationship or language
convention. `compatibility` means the project actually uses a value
in that role. **Both bind.** If Codalu can't find the required method,
`implementation` names the class and `unresolved_member` names the method.
Check for a dynamically supplied implementation before drawing conclusions.

When a reviewer confirms a conflict, report it on the edit that broke
the agreement. That might be the first use, a new requirement or a change
to the implementation. The Python client's `conflict_unit(changes, obligation)`
suggests a unit for a single edit. If it returns `None`, keep one finding
on the agreement and check the edit history. File timestamps and the order
of results don't tell us which edit came last.

Codalu doesn't interpret prose. A docstring saying “Every Shape is a
Drawable” is a promise a reviewer should check. A test can make the
relationship visible to the index and check the behavior at the same time.

```python
def test_shape_preserves_drawing() -> None:
    shape: Shape = Circle()
    canvas = ["previous"]
    render(shape, canvas)
    assert canvas == ["previous", "circle"]
```

The annotation tells Codalu to check the whole `Shape` family. This test
executes only the `Circle` case. Add cases for the other shapes you rely on.

Names include the module. You can shorten a name to a unique suffix.
Use `codalu query outline python '{"path":"codalu.py"}'` to see local names.
Repeated definitions such as a getter and setter have suffixes like `#2`.
Offsets are half-open UTF-8 byte ranges in the decoded text.

## Comparing two versions

Run `codalu serve` to keep snapshots in memory. It accepts one JSON-RPC 2.0
request per line on stdin and writes replies to stdout. Run `codalu schema` for
the request schema. Here's a complete example using Python 3.11+ and the
standard-library client.

```sh
PYTHONPATH=python python3 - <<'PY'
from pathlib import Path
from codalu import Worker

with Worker() as worker:
    old = worker.call("open", root="python")["view"]
    source = Path("python/codalu.py").read_text()
    edited = source.replace("Send one request", "Send one synchronous request")
    new = worker.call("view", base=old, files={"codalu.py": edited})["view"]
    changes = worker.call("changes", old=old, new=new)
    print(changes["candidates"])
    result = worker.call("impact", old=old, new=new, targets=["codalu.Worker.call"])
    print(result["coverage_gaps"])
    for site in result["sites"]:
        print(site["view"][:8], site["owner"], site["answer"], site["reason"])
PY
```

The edit stays in memory. In `files`, a string replaces the whole file and
`null` removes it. Omit `files` to reread the checkout. Keep the last reviewed
view until you've accepted its replacement. If you receive two edits during a
review, compare that original view with the latest one. A re-export can change
a call's destination without changing a byte in the caller.

For example, changing `mylib/__init__.py` from `from .local import save` to
`from .remote import save` changes the binding of `mylib.save`. Look at
`changes.bindings` for the old and new destinations. Query both to find the
unchanged callers, including callers that imported `save` under another name.
If a destination is missing, keep the affected review open until you can
resolve it or review a wider scope.

| Request | Parameters and result |
| --- | --- |
| `open` | `root` and optional scopes. Returns a view ID and scan summary. |
| `view` | `base` and optional `files`. Returns another handle, possibly with the same ID. |
| `release` | `view`. Release once per successful open or view. Process exit frees all handles. |
| `changes` | `old`, `new`. Reports changed units, bindings and obligations. |
| `impact` | `view` or `new`, optional `old`, and `targets`. Each site says which view it came from. |
| `unit`, `callees` | `view`, `target`. Inspect a definition or the definitions it uses. |
| `outline`, `types` | `view`. Supply `path` for a file outline. The type hierarchy covers the view. |
| `bindings` | `view`, optional `target` or witness `path`. Lists obligations and their evidence. |
| `stats`, `lint` | `view`. Counts and timings, or annotation and lookup diagnostics. |

If the worker stops, discard its handles. Reopen the checkout and supply the old
contents as an overlay if you still have them. The Python client stops the
worker when a request exceeds `request_seconds` (60 by default). Use
`worker.call_or_gap(...)` if you want a failed request reported as a coverage
gap. Check for that gap before reading the result fields.

On Unix a disk refresh compares size, modification time, change time, device
and inode. Files modified within two seconds of the previous scan get hashed
again even if the timestamps match. To check every file's bytes, call
`worker.call("view", base=old, full_hash=True)`.

## Dependencies and tests

You can pass `search_roots` to `open` with directories containing Python packages
or stubs. The worker reads declarations without importing the packages. Run it
as an ordinary user who can read the files you intend to inspect.

The optional client has two more tools. `Worker.scan_package(directory, cache)`
writes a content-keyed list of attribute names to a cache you choose. Pass the
list back in `packages`, keyed by import name. `codalu.observations(root, view)`
records Python calls in the current thread during a test. Run
`codalu.compare_observations(worker, view, rows)` before passing the observations
to `impact`. Each pair contains the observation and the static answer that
explains it. A `convention` match means there's an obligation for an operation
like `len` for which the design deliberately skips individual sites.
`None` means the call is unexplained. Use `codalu.missing_edges` to see just
those calls. Check gaps separately. A test only tells you about calls it made.

`python/codalu_tools.py` has two optional experiments for Python.
`suggest_none_returns` tries a narrow set of return annotations in an overlay.
It checks that the edit parses and removes the expected lint messages, then
returns the proposed source for you to review. It never writes the file.

`probe_type` starts a local basedpyright language server on a temporary copy
of the Python sources you supply. It checks that the files match the view
before asking about one variable. To try the answer, pass a list of
`{view, path, start, receiver_type}` objects in `type_hints` to `impact`.
Hints apply only to unresolved receivers in that view. Use a trusted server.

```sh
cargo test --locked --workspace
python3 -m unittest discover -s tests
```

The scenario tests use temporary directories and fresh workers. The runtime
tests also execute small fixtures in Python and, when installed, Node.js and
Rust. They compare observed calls with static answers before passing any
trace data to the worker.

Build the release binary first or set `CODALU` to its path. Inside a Calu git
checkout, `python3 tools/check_history.py` also checks two historical edits
without executing the old code.

With Calu's development environment active, `python tools/check_trace.py`
traces the process identity tests and compares observed calls by owner and
line. Use `--expanded` for nine unit test files. You can pass `--root` to
select another trusted Calu checkout. The script runs those tests locally.
`python tools/compare_calu.py` compares three targets with Calu's word
search and prints timings and unmatched locations. Set `CODALU_TYPE_SERVER`
to the absolute path of `basedpyright-langserver` to include its success and
timeout cases in the client tests.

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
`impl` can live in a different file from its type. Codalu follows imports
to link them and keeps the method's ID in the file that defines it. Several
traits with the same method name can still be ambiguous. TypeScript resolution
uses the files in the view and doesn't read package metadata or tsconfig
paths. A name computed at runtime, an arbitrary wrapper or a callback
stored and invoked later can escape the search. Generic types, overloads
and assignments across branches can leave several possible answers.

The worker shares unchanged syntax with the base view and reuses lookup
tables for simple body edits. Changes to declarations, imports or the
places where values pass to an interface can still require a full rebuild.

## License

[MIT](LICENSE), copyright 2026 Kai Londenberg.
