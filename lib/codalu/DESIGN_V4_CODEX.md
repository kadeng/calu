# codalu: finding code that needs another honesty check

Draft for review, 15 December 2026. We've tried the parsers on real projects.
We haven't built the index yet. I've put the [six decisions that still need
review](#decisions-for-review) at the end.

Consider a change to `storage/__init__.py`.

```diff
-from .local import save
+from .remote import save
```

The local version writes to disk. The remote version sends the data to a
storage service and keeps no local copy. Both functions have been in the
project for months. Their docstrings are accurate. Here's the caller that
worries me.

```python
from storage import save as store

def backup(data: bytes) -> None:
    """Save a copy on this machine."""
    store(data)
```

We need to check `backup` again, even though nobody edited it. A search
for calls to `save` would miss `store(data)`. There's an earlier problem
too. If we only start a search when a function changes, we won't even
know to look.

Given two versions of a checkout, codalu can tell Calu that
`storage.save` now refers to a different function. Calu
reads the two contracts and decides whether the difference matters. If it
does, codalu finds `store(data)` and identifies `backup` as the function to
review.

Calu already has to decide whether a function does what its name and
documentation say. We leave that judgement with Calu, along with the review
history and the decision to let a command or commit proceed. See the
[code honesty explainer](../../CODE_HONESTY_EXPLAINER.md) for what a failed
review means to the user.

We'd rather send Calu an extra candidate than silently miss a caller. Once
we can account for the callers, the next concern is how long the search and
the reviews take. We'll measure both before adding more inference to codalu.

## Reviewing a batch of changes

A **view** fixes the contents of the files in one checkout and the settings
used to resolve names. Calu can ask for a view of the files on disk or start
with an existing view and supply replacements, additions and deletions. That
lets us check a proposed edit before writing it.

For the change above, the exchange looks like this.

```text
Calu                                           codalu
  |                                               |
  |--- changes(old, new) ------------------------>|
  |<-- storage.save changed binding --------------|
  |    old: storage.local.save                    |
  |    new: storage.remote.save                   |
  |                                               |
  | compare the two contracts                     |
  |                                               |
  |--- impact(old, new, targets) ---------------->|
  |<-- store(data) in backup, reaches ------------|
  |                                               |
  | review backup                                 |
```

`changes(old, new)` returns the units added, removed or edited. A **unit** is
a function, method, class or the top-level code of a module. Calu gets the
old and new signatures, documentation, decorators and base classes, plus the
code that runs when the module loads. We report a rename as a removal and
an addition.

We also report changes to what a name means (its **binding**). Besides
re-exports, there are two cases worth testing early.

* If `Report` switches its base from `LocalWriter` to `RemoteWriter`, calls
  to `report.write()` can run different code. There may never have been a
  definition of `write` in `Report`.
* If a parameter of `finish` changes from `Any` to `Closeable`, an existing
  call to `finish(pool)` can put a new requirement on `Pool.close`. The same
  applies to fields and return types. We report requirements that disappear
  as well.

Calu decides which contracts changed in meaning. Rewording a docstring often
leaves the contract alone. Adding a decorator can change it without touching
the docstring.

`impact(old, new, targets)` takes the whole batch of changed contracts.
We search **both views** and combine the candidates. We follow the names,
aliases and relationships in each view. Looking up the old spelling in the
new files would miss an alias that no longer resolves. The reply includes
uses of the targets. If a method changed, Calu also has to check it
against the declarations it implements. If the declaration changed,
Calu has to check the implementations against it.

Each query goes one level up (R41). If we fix `backup` by restoring local
storage, its callers need no further review. If we change its contract to
say that it saves a remote copy, Calu asks for the users of `backup`.

### Which version counts as old?

Use the version Calu relied on when it last reviewed the callers.
Suppose the agent makes another edit while the first is under review.

```text
    A ----------------> B ----------------> C
    last reviewed       review pending      current
    |                                       |
    +----------- compare A with C ----------+
```

Comparing B with C would lose any change introduced in B that survived in C.
Calu knows which version it reviewed and supplies the old contents of the
changed files. If it can't reconstruct the old view, it has to review a
wider scope. Before accepting a result Calu checks that the new view still
matches the checkout.

## What to do with a hit

We call the unit we're looking for the **target** and a place that might
use it a **site**. Suppose the target is `Circle.draw`, which overrides
`Shape.draw`.

| Answer | Example | What Calu does |
|---|---|---|
| `reaches` | `circle.draw()` calls the method whose contract changed. | Review the unit containing the call. |
| `covered` | `s.draw()` with `s: Shape` can run `Circle.draw`. The caller relies on `Shape.draw`. | Check that the override keeps the promise made by `Shape.draw`. |
| `unknown` | `x.draw()` with `x: Any` might call it. | Ask a model to look at the site. |
| `ruled_out` | `square.draw()` can only run an unrelated method. | Skip this site. Keep the reason. |

Each site has a kind, a source location, an owner and a reason for the
answer. The owner is the unit that executes the expression. For instance,
Python evaluates the default in a top-level `def report(dst=choose()): ...`
when the module loads. We return the module as owner and also name
`report`. The same rule applies to decorator expressions and class bodies
executed at import time. For configuration we give the file and key path.

### When one check covers many calls

If a hundred functions take a `Shape` and call `draw`, we'd like to check
`Circle.draw` against `Shape.draw` once. We call that check an **obligation**.
All hundred `covered` sites can refer to it. It would be wrong to label them
`ruled_out`. A trace might show the override running at every one of them.

codalu returns the implementation and the declaration it must satisfy, how
the obligation arose, the places that establish it (its **witnesses**) and
whether the declaration has documentation. Calu judges the pair once for
the contents under review. Until Calu answers, the check stays pending.

| Verdict from Calu | Consequence |
|---|---|
| `conforms` | The implementation meets the declaration's requirements and those requirements cover the change. We can leave the covered callers alone. |
| `violates` | Report a finding on the implementation. If a dependency or language convention sets the requirement, the code must change. |
| `open` | The implementation meets the requirements, but the declaration leaves the changed behaviour up to the implementation. Review the code that chose it. |

For example, a callback can promise to return an integer and say nothing
about writing files. Calu must still check the return value before giving
an `open` verdict.

### Who picked the callback?

```python
def report(rows: list[str]) -> list[str]:
    """Return the rows sorted by length."""
    return my_sort(rows, ByLength())
```

`my_sort` accepts a `Callable` and invokes it to compare rows. Now someone
changes `ByLength.__call__` to write a file as well. The author updates its
docstring to say so.

```text
    report                   my_sort                ByLength.__call__
    chooses ByLength() ----> calls cmp(a, b) -----> compares and writes a file
    ^                        |
    |                        +-- still does what my_sort promises
    +-- needs review
```

If we review only `my_sort`, the search stops there. Its contract hasn't
changed. The person calling `report` still has no reason to expect a file
write.

We call a place that chooses an implementation a **selector**. In this
example `ByLength()` in `report` is a site of kind `select` with the answer
`reaches`. The call to `cmp` in `my_sort` stays `covered`.

For an obligation on `C.m`, include the hand-overs that established it.
Also look for code that constructs a `C` or a subclass inheriting `m`,
and code that passes, returns or stores a name declared as `C`.

Calu asks for selectors after an `open` verdict. We include them in the
first reply if the declaration lacks documentation. That saves a round trip.
Calu still decides what the declaration promises.

### How an implementation acquires an obligation

**Inheritance.** Use the lookup order of the concrete class. The selected
method must satisfy each declaration of that member later in the order. Suppose
`X(Circle, Other)` gets `draw` from `Circle` and `Other` also declares
`draw`. Then `Circle.draw` has to satisfy `Other.draw` when used on `X`.
The definition of `X` is the witness. Bases can come from the project or a
dependency, including a protocol explicitly named as a base.

**Use as a protocol.** Suppose `finish` takes a `Closeable` and we call
`finish(pool)` with `pool: BasePool`. We call this a **hand-over**. It binds
`BasePool.close` and every overriding implementation in its subclasses
directly to `Closeable.close`.

```text
    Closeable.close          requires repeated calls to be harmless
       ^        ^
       |        +----------- SubPool.close
       +-------------------- BasePool.close
```

Checking `SubPool.close` against `BasePool.close` alone would miss the
requirement if the base method happens to be idempotent but never promises
it. Conversely, a class that just happens to have a `close` method acquires
no such obligation.

Look for hand-overs in arguments, assignments, fields, return values and
elements of standard containers. Keep an obligation while any witness
remains. If the value being passed has unknown type, record an unresolved
hand-over under the protocol. A search for `Pool.close` must still consider
`finish(x)` with `x: Any` even though neither name appears in the call.

**Language conventions.** Calu checks some special methods against the
language's usual contract. For example, we can check `__hash__` once instead
of finding every dictionary lookup. The list is below.

**Constructors.** A subclass can take different arguments from its base.
We don't bind their constructors by inheritance. For a call through
`factory: type[Shape]`, return `reaches` for the constructor of `Shape`
and `unknown` for subclass constructors. Handle `cls(...)` the same way.

## Lookup rules

The broad search finds candidates by name and by syntax. The second pass
tries to resolve each candidate and records why it kept or dropped it.
We include code in functions that nobody calls. We don't try to predict
which paths the program will take.

### Names

Follow lexical scope, imports, renames and re-exports. Include every name
visible in either view, including an alias assigned once at module or class
level such as `publish = save`.

| Resolution | Answer |
|---|---|
| The name resolves to the target. | `reaches` |
| It resolves unambiguously to a different definition, e.g. another import. | `ruled_out` |
| It has several possible bindings, an unresolved wildcard import or a runtime rebinding. | `unknown` |

Use this lookup for function calls, direct construction, decorators and
references. In `callback = save` or `key=by_length`, review the unit picking
the function. Apart from simple aliases, we don't follow the value through
the program.

Importing a module can run its top-level code. If that's the target, the
import is a site. For an imported function or class, use the import to find
the sites that use the name. Mentioning a class in a type annotation alone
doesn't count as a use.

### Member lookup

For a call such as `e.draw()`, `e` is the **receiver**. The same lookup
applies to reading, writing or deleting a member. Below, the target is
`C.m` and the declared type of the receiver is `T`. The language adapter
provides the following operations.

* `runs(K, m)` gives the definition selected by lookup on class `K`.
  A catch-all hook such as `__getattr__` or an index signature makes the
  class dynamic. It doesn't count as a declaration of `m`.
* `holds(T)` lists the project classes whose instances a value of type
  `T` could hold. For a class, include the class and its subclasses. For
  a protocol or interface, include explicit implementations and classes
  passed as that type. Keep track of unresolved hand-overs separately.
* `lacks(K, m)` means that no value of type `K` can dispatch `m`. This
  covers null, primitives without the member and final types without it.
  Otherwise we need to know the member sets, find no implementation in
  `holds(K)` and rule out dynamic lookup.

Apply the table to each member `K` of `T`. In the middle column, "possible"
means some class in `holds(K)` selects `C.m`. If we can't settle a condition,
keep the candidate as `unknown`.

| What we know about `K` | Can dispatch to `C.m`? | Answer |
|---|---|---|
| `Any`, missing type, unresolved type or unreadable dependency declaration | Undecided | `unknown` |
| `runs(K, m) = C.m` | Yes | `reaches` |
| `runs(K, m) = D.m`, a different definition | Possible | `covered` with the obligation that `C.m` conforms to `D.m` |
| `runs(K, m) = D.m`, a different definition | No | `ruled_out` |
| `K` has no declaration of `m` | Possible | `reaches` |
| `K` has no declaration of `m` and `lacks(K, m)` holds | No | `ruled_out` |
| `K` has no declaration of `m` and lookup is dynamic or incomplete | Undecided | `unknown` |

For a union, take the first answer present in this order and keep the
obligations from **all** members.

```text
    reaches  >  unknown  >  covered  >  ruled_out
```

For example, if `Square` can't dispatch to `Circle.draw`, neither can
`Square | None`. If the union includes `Any`, we still have work to do.
Use a type variable's bound when available and `unknown` otherwise.

Some details matter when implementing the table.

* A caller can know more than the parameter's declared type. Inside
  `if isinstance(s, Circle)`, treat `s.draw()` as `reaches` for
  `Circle.draw` even if `s: Shape`. Look for an assigned construction,
  `instanceof`, class patterns and casts too. If we can't interpret the
  check, return `unknown`.
* An unresolved hand-over means the list of protocol implementations may
  be incomplete. If `C` has the required member names, keep `unknown`
  where the list alone would have given `ruled_out`.
* In `A`, look up `super().m()` starting after `A` in its method resolution
  order. A subclass with multiple bases can put another implementation
  there. Return `unknown` for that other definition.
* A dependency base may lack a method that a project subclass adds.
  If `MyModel(Base)` adds `export`, a call to `x.export()` with `x: Base`
  can reach `MyModel.export`. Reading the declaration of `Base` matters here.

### How much Python typing to implement

We want to see how far we get with the following rules on Calu's own code.
We take the union of assignments to a local without doing a full analysis
of control flow. An unknown assignment adds an unknown alternative. For
`self.attr` we collect assignments across the methods of the class.

| Expression or binding | Source of the type |
|---|---|
| Parameter, variable, field or return | Its annotation |
| `self`, `cls` | The enclosing class |
| `a = Circle()`, `b = a` | The construction or the other name |
| `self.scene.active().draw()` | Resolve each field and declared return type in turn |
| Property access, `await`, `with f() as x` | The property, awaited result or context manager's entry result |
| `except E as e`, iteration, subscripting, tuple unpacking | The exception type, element type of a standard container or declared tuple components |

Decorators can replace a function. Keep its declared return type only if
the adapter recognizes a signature-preserving decorator, the decorator's
declaration shows it returns what it was given, or project settings say it
preserves the signature. Otherwise use `unknown`.

If a value of unknown type acquires a type through an annotation or cast,
we call that annotation a **claim**. Use the declared type and attach the
claim's location to every answer that depends on it. Calu judges a claim
when it's written and decides whether it can rely on one it hasn't judged.

Initially we leave substitution of type arguments in project generics,
contextual types of callback parameters and computed TypeScript types to
the optional type tool. If those are needed and unavailable, return
`unknown`.

### Syntax that needs its own lookup

| Target | Where to look |
|---|---|
| `__call__` | Calls through a value, such as `cmp(a, b)` |
| `__enter__`, `__exit__` and their async equivalents | `with` and `async with` |
| Attribute hooks, `__await__`, constructors | The corresponding attribute operations, `await` and construction expressions |
| Getter, setter, deleter | Reads, assignments and deletions respectively. Keep separate identities even if all three share a name. |

Each adapter maps these forms to their operands. Use the receiver rules
on the operand. For overloads, group the signatures and the body. Exclude
a call by argument count only if no signature accepts it. Skip this
shortcut for `*args`, `**kwargs` and spreads.

Calu checks the usual conventions for equality, hashing, ordering, text
representations, truth, length, copying, destruction, item access,
iteration, membership and arithmetic (R44). Return the obligation by
convention without enumerating sites for these methods.

### Names in strings and configuration

Treat a qualified project name like `shapes.Circle.draw` or
`shapes.cli:main` as `reaches`, including in `mock.patch` and configuration
files. A short name in a lookup such as `getattr(x, "draw")` or a recognized
registry key gives `unknown`. Ignore words in ordinary strings, comments
and documentation.

For Hydra and OmegaConf, a `_target_` identifies the unit being called or
constructed. Return the file and key path, the target, sibling keys used as
argument names and any interpolation we couldn't resolve.

## Calls through dependencies

We can find `pool.close()` by looking up `close`. That won't find
`contextlib.closing(pool)`. We care about the line in the project that
passes the pool to `closing`. There's no point asking Calu to review the
standard library.

For the first Python version, read the declarations we need from source
and stubs under the search roots Calu supplies. Read a dependency type
when the project inherits from it, declares a receiver of that type or
passes a value as that type. We need its members, bases, signatures and
documentation. For a dependency function receiving a project object, read
the parameter types to find protocol requirements. Don't start an
interpreter or run a build. If we need a declaration and can't read it,
return `unknown` and report the missing declaration.

Keep a small table of known calls. An entry identifies the dependency
function, applicable versions, the receiver or argument position, and
the member it calls. Projects can add entries in their settings.

| Dependency call | Member to look up |
|---|---|
| `contextlib.closing(pool)` | `pool.close` |
| `thread.start()` on a `threading.Thread` | `thread.run` |
| `model(x)` through `torch.nn.Module.__call__` | `model.forward` |

Apply the usual receiver rules. For example, if `model: Model` and
`Model` defines `forward`, the last row gives `reaches` for
`Model.forward`. An absent entry tells us nothing about what the
dependency does.

### What the package scan and traces add later

In stage 4 we'll scan each installed package for the attribute names used
in its own code. Store those sets separately. Including the names used by
all transitive dependencies would make nearly every large package look
like it calls `close`.

The only exclusion proposed for the scan is the case where the name
occurs in **no** installed package. This assumes the call would leave a
literal name in the scanned code. Native calls and computed names may
leave no such trace. A known call or a positive observation always wins.

During tests we can also record calls back into project code. A trace
adds evidence for a call. It can never establish that a call won't
happen. An event loop can invoke a callback after the registering function
has returned, and a stack trace on one side of an RPC won't tell us who
called on the other side.

Calu persists the scan results under the package's file contents and
scanner version. Two installations with the same version string can
contain different files. Keep test observations with the project that
produced them. A model's decision that a particular call doesn't use a
method applies to that call alone.

## Index and process

Run codalu as a separate Rust process under the session user. It serves
that user's checkouts. It reads files and returns results over a pipe.
Calu handles any writes. The parser choices are Ruff's parser for Python,
oxc for JavaScript and TypeScript, and a YAML parser that preserves source
positions. The owner chose MIT for codalu (R45).

### What we keep in memory

| Lifetime | Data |
|---|---|
| File contents | Definitions, source spans, contract parts, scopes, imports, aliases, assignments, type expressions, sites with compact descriptions of receivers and arguments, and words for the text search |
| View | Word to files, qualified name to definition, type to direct subtypes, module to importers, member name to declaring types |
| Batch | Resolved imports, `runs`, `holds`, receiver types and hand-over witnesses |

Key file facts by content hash, language, parser mode and extractor version.
Discard the parse tree and source text after extraction. Views share
unchanged parts of their tables. Two worktrees can share facts for an
identical file, but each resolves imports in its own checkout.

For now, find hand-overs during the batch. For `Pool.close`, start with
protocols declaring `close`. Find the parameters, fields and returns
declared with those protocols, then look at the calls and assignments
supplying values. This is the lookup I'd time separately on TypeScript.
We'll add a dedicated index if the measurements justify maintaining one.
If a search runs out of time, return the partial results and say which
part we didn't finish.

### Refreshing a checkout

Calu tells us which files we may read for name resolution and which
files need review. An excluded file can still supply an import. We don't
infer either list from `.gitignore`. Searches for project uses stay inside
the checkout.

Refresh once per batch. List the files and compare size, modification
time, change time and inode with the previous view. Hash files that
differ and any modified within two seconds of the last scan. The extra
reads cover equal-size rewrites within one clock tick. Calu can request
a full content comparison, for example before accepting a commit.
The view ID is a hash of paths, content hashes and resolution settings.

### If a file won't parse

Suppose an agent adds the only call to `circle.draw()` in a TypeScript
file and leaves a parenthesis open. The parser may give us no tree.
The last good tree would tell us that the call isn't there.

Search the current text for the query words. Return the hits as
`unknown`, owned by the file. Other files that need this file to resolve
a name also get `unknown` for those lookups. Keep the previous outline
only for display. Report the parse failure even if the text search finds
nothing.

## Client interface

Use JSON-RPC 2.0 over standard input and output, one message per line.
Generate the schema from the Rust message types.

| Request | Result |
|---|---|
| `open`, `view`, `release` | Open a checkout with scope and search roots, create a view from disk or by changing another view, release it |
| `changes(old, new)` | Changed units and contract parts, changed bindings, obligations added or removed |
| `impact(old, new, targets)` | Sites and obligations one level up, with selectors on request or for undocumented declarations |
| `unit`, `outline`, `types` | One unit's contract and location, a file's units, project types and their hierarchy |
| `bindings` | Obligations for a unit or established by a file |
| `callees` | Definitions used inside a unit and their contracts |
| `lint`, `stats` | Diagnostics, counts by answer and cause, timings and limits in force |

Identify a unit within a view by path, qualified name, kind and a
discriminator for overloads and accessors. Give locations as a path
relative to the checkout, a content hash and a byte range.

### How to read an empty reply

Every query reply identifies the view or views and reports any gaps and
applicable limits. The client needs to distinguish the following cases.

| Result | Example | What the client knows |
|---|---|---|
| `unknown` site | `x.draw()` with no type for `x` | We found the place. Someone still has to decide if it matters. |
| Gap | A file failed to parse, a required declaration was missing or the search exceeded its budget. | We may have missed sites. The reply names the affected paths or relationship and the cause. |
| Limit | A third-party library uses a callback mechanism we don't handle yet. | Even a successful search doesn't cover this case. |

An empty site list with a gap is incomplete. A lost view, cancellation
or timeout is an error. If the process doesn't reply, the client records
a gap for the whole request.

The known limits are computed names, generated members, `eval`, macros
without expansion, callers outside the checkout and incorrect claims Calu
accepted. Keep text matches in macros for model review (R29). Until
stage 4, we can also miss a dependency calling a method on an argument
when there's neither a known table entry nor a declared protocol.
`stats` lists all limits in force.

## Where a type checker would help

The first Python version works without a language server. Once we know
what causes most of the expensive `unknown` answers, try asking a type
tool about those expressions. Use its answer only if it read the same
contents as the view. Apply the same lookup rules we use for declared
types. A late or missing answer leaves the candidate at `unknown`.
We never use a language server's reference list to decide which sites
to consider.

The linter can use the same reason we give for an `unknown` result.
For example, if `load_scene().draw()` is ambiguous because `load_scene`
lacks a return type, point at the declaration of `load_scene`. Suggest
an annotation only where the member name occurs in the project. Report
unchecked claims and values from dynamic lookups as well.

Function inputs and outputs require annotations under the lint rules.
Use an existing checker for that rule where the project already runs one.
For suggested fixes, check a view containing the proposed edit and let
the user decide whether to apply it. codalu never edits the files.

## How we'll test it

Start with real changes from Calu's history. For each change, write down
which units should get another review before running the prototype.
Include obligations, acceptable exclusions and expected gaps. Otherwise
we can get an excellent `unknown` rate simply by missing the hard cases.

Use small projects for cases that are awkward to reproduce in the main
repository. Each test needs at least two versions of the files.

| Change or setup | Expected result |
|---|---|
| `upload_key` changes as in the honesty explainer. | Find `sync` even if nobody calls it. |
| An override first keeps and then breaks the base contract. | One obligation covers base callers. The violation belongs to the override. |
| `ByLength.__call__` starts writing a file. | Find `report` even though `my_sort` stays honest. |
| A subclass overrides a method required by a protocol. Remove one of two hand-overs. | The subclass still has to meet the protocol. |
| A value of type `Any` goes to a protocol parameter. | Keep unresolved work even if the call names no concrete class. |
| Try `Square \| None`, a guard narrowing `Shape` to `Circle`, and a dependency base missing the member. | Exclude the unrelated union, retain the concrete branch and find the subclass method. |
| Switch a re-export, a base class or a parameter type. | Report the binding change and find users in unchanged files. |
| Change a getter, a call in a module-level default or a Hydra target's constructor. | Find the read, the module or the configuration entry respectively. |
| Break the file containing the only new use, then simulate a worker failure. | Report the gap in each case. |
| Make edits A to B to C before B's review finishes. | Compare A with C. |

Run each case from a fresh build, after an incremental update, with
replacement contents supplied by Calu and after restarting the worker.
Expect the same answers. Add a case for each bug we find. Test adapters
for hangs and crashes. If extraction panics on a file, handle the file
as unparsed.

For an independent check, trace calls between project units during a
real test run. Compare against codalu **before** feeding it any results
from that run. For each in-scope call, expect `reaches`, `covered` with
its obligation, `unknown` or a gap that accounts for the call. Fail on a
missing site or `ruled_out`. We still need the hand-written cases for
code the tests never run.

### Measurements

Use the [R42 targets](DESIGN.md#26-qualities-and-records). For a project
the size of Calu that's under a second and 100 MB to build the index,
under 10 ms to update a file and under 20 ms for a typical query. Time
refresh, extraction, resolution and transport separately.

For each changed contract, count the units Calu has to review, obligations,
gaps and `unknown` sites by cause. We're aiming for fewer than 10% of text
hits left unresolved on well-annotated code. Compare the actual review
work with the broad search on the same changes.

The [parser timings](DESIGN.md#57-what-the-parser-tests-showed-2026-12-15)
cover parsing alone. We still need numbers for the index, particularly
for common names and calls through protocols.

### Implementation order

| Stage | Work | What we want to learn |
|---|---|---|
| 0 | Label the cases above. Prototype name lookup and the simpler Python type rules. | Which rules save reviews, and which uses do we miss? |
| 1 | Run the Python path alongside the broad search in `track` mode. Include both views, obligations, selectors, configuration, dependency declarations, known calls and gaps. Try one TypeScript structural interface in the corpus. | Can the reply describe the work for both languages? Does Calu make fewer judgements? |
| 2 | Compare on real sessions. Try a type tool on the expensive cases. Expose lint diagnostics. | Where does the tool pay for itself? Which cases are ready for enforcement? |
| 3 | Add TypeScript. Measure structural hand-overs, callbacks, accessors and partially edited files. | Do hand-overs need their own index? |
| 4 | Add the package scan, persistent store, traces as input and optional lint fixes. Order them by measured need. | Which gaps remain in calls through dependencies? |
| 5 | Evaluate native tools for Rust, then Kotlin. | How much inference do the adapters need to do themselves? |

Only switch enforcement over for a scope once the cases and the trace
comparison show no unexplained misses there.

## Decisions for review

I'd like agreement on the following points from [V3 §13](DESIGN_V3.md#13-for-the-owner-to-confirm).

1. **Selectors.** Add the `open` verdict and review the place that chose
   the implementation. This covers the `ByLength` example.
2. **Schedule.** Keep the package scan, tracing, persistence and lint
   fixes in scope. Build the Python review path first.
3. **Type checker.** Keep it optional. Measure the unresolved cases
   before deciding when to start one.
4. **`callees`.** Expose the contracts used by an edited unit. This adds
   a query in the opposite direction to the caller search in R1.
5. **Constructors.** Allow a subclass constructor to differ from its
   base. Handle calls through class values separately.
6. **Views.** Have Calu supply the last reviewed contents, the scope and
   the search roots. The worker can't infer review history from disk.

## Background for reviewers

[DESIGN.md §2](DESIGN.md#2-requirements-stated-by-the-owner) remains the
record of the owner's requirements. [V3](DESIGN_V3.md) explains the
choices between the [Neon](NEON_DESIGN_V2.md) and [Codex](CODEX_DESIGN_V2.md)
proposals. The original reviews are in [DESIGN_REVIEW.md](DESIGN_REVIEW.md)
and [CODEX_REVIEW.md](CODEX_REVIEW.md).

This draft uses V3's four answers per site and its view hash. We can
hold off on a separate content manifest, a fixed limit on the number
of callers, per-unit fingerprints of assumptions and a separate query
for unchecked claims. The linter already reports the claims.

I've incorporated the three recommendations in [the Codex review of
V3](DESIGN_V3.md#15-review-verdict). Search both views, check conformance
even for an open role, and include applicable limits in query replies.
