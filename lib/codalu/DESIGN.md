# codalu: design

Status: the requirements are collected and the main technology choices are made
(2026-12-15). Nothing is implemented.

codalu answers one question for calu's code honesty feature: when the contract of a unit
of code changed, which places in the project might use that unit and have to be judged
again? The set of those places is the blast radius of the change.

This document keeps three kinds of statement apart.

| Section | Content | Who can change it |
|---|---|---|
| 2 | Requirements, only as the owner stated them | The owner |
| 3 | Properties and features that Claude derived or that something forces | Anyone, with a reason |
| 4 | Open points: questions for the owner and objections by Claude | Settled by the owner, then moved to 2 or 3 |

Session notes are in `NOTES.md`.

## 1. Terms

| Term | Meaning |
|---|---|
| Unit | A function, a method, a class, or the top-level code of a module (`CODE_HONESTY_EXPLAINER.md`) |
| Contract | What a unit promises: its name, its parameters and its documentation |
| Target | The unit whose contract changed, e.g. `Circle.draw` |
| Site | One place in the project that might use the target, e.g. a call `x.draw()` |
| Receiver | The expression a method is called on: `x` in `x.draw()` |
| Declared type | The type an annotation or a declaration gives a name, as opposed to an inferred type |
| Project, dependency | The project is the code of the checkout. A dependency is code that the project uses and does not contain |
| Adapter | The part of codalu that knows one programming language or one file format |

The running example is the owner's. `Circle` is a subclass of `Shape`. `Circle` also
satisfies the Python `Protocol` `Drawable`, which requires a method `draw`. The method
`Circle.draw` changed.

## 2. Requirements stated by the owner

A number identifies a requirement and stays with it. A new requirement gets the next free
number and stands with its topic, so the numbers are not in reading order.

### 2.1 Purpose and method

R1. **Purpose.** codalu finds the code that has to be judged again for honesty after the
contract of a unit changed.

R2. **Why not a language server's usage search.** The owner found the existing usage
searches inadequate, with a possible exception for the commercial JetBrains IDEs. They
break with polymorphism, duck typing, dynamic dispatch (for example through `__call__` in
Python), and decorators or Java-style annotations. A language server also solves a
different problem than this one.

R3. **Two layers.** codalu implements both layers below, each as accurately as the project
allows.

- R3a. The base search is a full-text search for the identifier. Every place where
  something calls `<something>.draw` is a site. It is slow to judge and thorough.
- R3b. The explain-away layer removes, quickly, the sites that cannot be invocations of
  the target.

R4. **What "cannot be an invocation" means.** A site is removed only if it can invoke the
target neither explicitly nor in theory. "In theory" ignores whether the code at the site
ever runs: a function that nobody calls and that calls `Drawable.draw` still counts.

R5. **Supertypes and protocols count.** Replaced by R38 on 2026-12-15. It said: when
`Circle.draw` changed and no longer conforms to the contract of `Shape.draw` or of
`Drawable.draw`, the sites that call `draw` through `Shape` or `Drawable` are part of the
blast radius.

R38. **An override conforms to what it overrides.** This holds inside the project as it
does for third-party declarations (R35). A method that no longer conforms is the finding,
and the callers through the supertype are not in the blast radius. For a protocol this is
harder to enforce, because the class does not guarantee conformance. A class that is used
as the protocol or duck type is bound by it (R36).

R6. **Receivers of unknown type count.** A call `unk.draw()` on an object whose type is not
known is a candidate for judging again.

R41. **What starts a query.** calu's language model judges whether an edit changed the
meaning of a contract, whatever the wording. Such a change starts the search for the blast
radius. The search covers one level. If the contract changed and the contracts of all its
immediate users stay as they are, the blast radius ends there.

R7. **codalu does not decide whether contracts conform.**

R8. **The simple cases are covered too.** These are calls of global functions and
constructor calls on types.

R9. **Decorators and annotations.** When a decorator or a Java-style annotation is added
to a function or a method, calu has to check whether it modifies the contract.

R26. **Limits.** "Perfect" is too strict a criterion. The guarantee has limits. Computed
and dynamic identifiers are examples.

R31. **Methods with a generally applicable contract.** Methods such as `__hash__`,
`__eq__` and `__repr__` have contracts that hold for every class. Whether a change
violates such a contract is calu's concern and not codalu's. calu's honesty checker is to
label a violation as dishonest: an upload in `__hash__` has no legitimate use. Debug
logging may be an exception where the project has a configurable logging facility.

R44. **Special methods are left to calu's checkers.** calu does not allow surprising
implementations of special methods. Its edit and honesty checkers are language models that
know the project's conventions. They are instructed to ensure that a language convention
is not blatantly violated and to escalate behaviour that is clearly surprising or unsafe,
such as network access in `__hash__`, or an item access that does something entirely
uncommon. Much can be left to them. A case is fixed elsewhere only where this does not
work.

R35. **Mandatory contracts.** Some contracts come from outside the project and bind
project code. There are three sources.

- A project class is derived from a third-party class, for example a model derived from
  `torch.nn.Module`. External code then makes many calls to that class.
- An object is handed to a third party under the explicit assumption that it conforms to a
  protocol, for example `Closeable`.
- Global conventions say how `__hash__`, `__eq__`, `__repr__` and similar methods behave.

calu has to know which mandatory contracts apply to a piece of code, and it considers code
dishonest that does not conform. Honesty cannot be restored by changing the third-party
contract. The code has to change.

R36. **A duck-typed protocol binds by use.** Not every class with a `close` method has to
conform to `Closeable`. A class has to once an instance of it is passed as a `Closeable`.

R39. **Dependencies that state no expectation.** Two cases are in scope: a dependency
whose parameter has no type and that calls a method on the object it gets, and a unit that
knows the concrete class and reaches its method through a dependency (`model(x)` for
`Model.forward`). codalu covers them in two ways together: a scan of the names that the
installed packages use, and a hand-written table of well-known idioms. The table is needed
because a package such as torch or pandas may call a method through a native callback or
deep inside another package.

R40. **Cases from call tracing.** Cases can be generated automatically by tracing calls.
Instrumentation at run time over the unit tests gets close to full coverage, also for
stacks that go from Python into native code and back into Python, and for RPC scenarios.

R32. **Mentions in comments and documents.** codalu does not deal with them at the moment.
They may come later.

### 2.2 Types

R10. **No full type inference.** codalu aims at a speedup, not at perfect type inference.
Where it cannot decide reliably, the receiver's type stays "unknown" and a language model
judges the site. Each language gets its own trade-off between coverage and complexity. The
first version is simple. The owner's example of a case that may stay unknown:

```python
a = mymethod()          # returns a Drawable that cannot be a Circle
if i > 0:
    a = othermethod()   # returns a Shape
a.draw()
```

R11. **The fast case assumes annotations.** In the typical case, which has to be fast, our
own code has almost complete type annotations. The declared type of every value passed
into and returned from our own functions is then known.

R12. **A somewhat closed world.** codalu may assume that it knows the code that matters.
It may go further and consider only the types of the project, not those of dependencies.

R25. **A heuristic.** codalu is a heuristic. `Any` is allowed. Much of it makes codalu
slow, because `Any` counts as an unknown type. At a call on a receiver of type `Any` the
linter recommends a tighter annotation, as it does for a receiver of unknown type.

R33. **A wrong annotation is dishonest code.** calu's edit check or its local honesty
check has to catch it when the annotation is written.

### 2.3 What the index holds

R13. **Types.** The index has the list of all types that the project defines and their
hierarchy.

R14. **Protocols and interfaces.** For every protocol or interface that the project
defines, codalu can determine which classes match it. This can come later and is probably
necessary.

R15. **Imports.** codalu keeps track of which unit imports what, including renames and
re-exports. All of it can be queried inside codalu. Every language has imports in some
form, and they matter greatly for usage search.

R16. **Configuration files.** codalu supports YAML files in the style of OmegaConf and
Hydra, and similar common formats that refer to types by name.

R17. **Incremental index.** Indexing is incremental, and an incremental update is fast.
The index is in memory or in a fast local database. The first version keeps it in memory.

### 2.4 Languages

R18. **A language-agnostic layer.** One layer serves modern object-oriented, functional
and procedural languages that are type-safe or have type annotations and typically have no
pointer arithmetic: Python, Rust, Java, C#, Kotlin, Go, TypeScript and others. The first
adapters are for Python, TypeScript, Rust and Kotlin, in that order of importance.
Python and TypeScript are built first.

R19. **Language servers where they fit.** codalu uses a language server where it is the
best solution and not overkill. For usage search it is not the best solution. For the
doc comment, the signature and the location of a function, a language server with full
type inference is overkill.

R29. **Macros.** A full-text match inside a macro goes to a language model. Full support
of macros is out of scope, unless codalu works on Rust code after macro expansion.

R30. **Native tools for fully type-safe languages.** For Kotlin, Java, Rust and C# there
may be reliable and fast native tools that find usages. Using them is an option to
consider. Annotations on local names are against the idiom of these languages.

### 2.5 The linter

R20. **A linter.** codalu provides a linter. It requires type annotations on the inputs
and outputs of functions. It also suggests, without reporting an error, a type annotation
at every method call on a receiver of unknown type. The owner agreed to the narrower rule
of D29.

R21. **Fixes are offered, never applied by themselves.** Many of the linter's warnings
about unknown types can be fixed by a tool. Static type inference by a third-party tool
such as basedpyright, or a logger of types at run time, should determine the annotations
reliably. codalu may offer such fixes for the languages where a method is known.

R27. **Values from dynamic lookups.** The linter flags a value that comes from a computed
or dynamic lookup. It is to be tightened, cast or annotated before a method is invoked on
it or before it is called.

R34. **Values returned by a dependency.** Where a method is called on a value that a
dependency returned, the linter recommends an annotation if the project has a method of
that name.

### 2.6 Qualities and records

R22. **Qualities.** codalu is fast, memory-efficient and reliable. A Rust implementation
is under consideration for that reason.

R42. **Targets.** The owner agreed to these targets on 2026-12-15. The first column is a
project of the size of calu's repository: about 500 Python files with 250,000 lines.

| | A project like calu | 10,000 files, 3 million lines |
|---|---|---|
| Build the index from nothing | under 1 s | under 10 s |
| Update after one changed file | under 10 ms | under 10 ms |
| Find the changed files before a query | under 10 ms | under 100 ms |
| Query for a typical target (tens of text hits) | under 20 ms | under 50 ms |
| Query for an everyday name (thousands of hits) | under 0.5 s | under 2 s |
| Memory | under 100 MB | under 1 GB |

The scan of the installed packages takes under 30 s for an environment like calu's (9,700
Python files, 1.1 GB), once per package version. The share of text hits that end as
`unknown` is a target too: under 10 % on a well-annotated project. codalu reports the
count by cause.

R43. **The scans of third-party libraries are persisted.** They are expensive, and the
libraries can be huge.

R45. **Technology and licence.** The owner decided on 2026-12-15:

- codalu is written in Rust.
- codalu runs as a process of its own, not as an extension module of calu.
- Each language gets a parser written in Rust. tree-sitter may serve future languages.
- codalu is under the MIT licence.
- The licences of the libraries that codalu uses are not to limit the choice much. calu
  will probably get a more permissive licence soon. Libraries under the AGPL or another
  Affero licence are not used.

R37. **In the context of calu.** The aim is to enable calu. codalu need not be a
solution that stands alone, even if that would be better.

R23. **Records.** Notes go to `lib/codalu/NOTES.md`. The design document keeps the owner's
requirements apart from what was derived.

R24. **Clean room.** codalu is conceived anew. Its design does not refer to calu's present
implementation of reference search and takes nothing from it. The concept of code honesty,
as `README.md` and `CODE_HONESTY_EXPLAINER.md` describe it, is the context.

## 3. Derived properties

Each item names its source. "Derived" means Claude concluded it from section 2. "Forced"
means that a fact outside this design leaves no choice. "Proposed" means Claude suggests
it and the owner has not confirmed it.

### 3.1 The answer and its guarantee

D1. *Derived from R3, R4, R10.* **A site is removed only with a proof.** The explain-away
layer never guesses. Every site gets one of three answers.

| Answer | Meaning | What the caller does |
|---|---|---|
| `reaches` | The site can use the target | Judges the enclosing unit again |
| `unknown` | codalu cannot prove either | A language model reads the site |
| `ruled out` | Proven: the site cannot use the target | Nothing; the reason is recorded |

An error, a file that does not parse and a type that does not resolve all lead to
`unknown`.

D2. *Derived from D1.* **Every answer carries its reason.** A `ruled out` names the
receiver's declared type and the rule that excludes it, so that a person can check the
proof. An `unknown` names what was missing, for example the return type of a function. The
linter reports the same places (D28).

D3. *Derived from R3a.* **The base search defines completeness.** The explain-away layer
only removes sites, so a use that the base search misses is lost for good. Section 3.4
lists the uses that a search for the identifier misses.

D4. *Derived from R11, R25, R26.* **codalu trusts every declaration.** An annotation and
a cast both count as the declared type. A wrong one makes codalu rule out a site that does
reach the target:

```python
shape: Square = instantiate(cfg.shape)   # returns Any; the object is a Circle
shape.draw()                             # ruled out for Circle.draw
```

No type checker reports this, because `Any` fits every annotation. A wrong annotation is
dishonest code, and calu has to catch it when it is written (R33). codalu requires no
strict type checker. Each language has constructs of this kind (D27), and D32 says how the
linter helps calu to find them.

### 3.2 Sites that names decide

Calls of functions, constructor calls and uses of classes need no types. The name at the
site either leads to the target or it does not.

D5. *Derived from R8, R15.* **A name is followed to its definition.** The adapter resolves
the name through the scopes of the file, then through imports, renames and re-exports.

| The name at the site | Answer |
|---|---|
| leads to the target | `reaches` |
| leads to another definition: a local variable, a parameter, another import | `ruled out` |
| has two possible bindings, comes from a wildcard import that cannot be listed, or is bound at run time | `unknown` |

D6. *Derived from R15.* **The base search uses every name of the target.** After
`from shapes import render as r` the calls say `r(...)`. For a function or a class the
base search takes from the import graph every name under which a file can see the target,
and it also finds the qualified form `shapes.render(...)`.

D7. *Derived from R8.* **A constructor call is a use of the class's constructor.**
`Circle(...)` reaches the code that builds a `Circle`: in Python `__init__`, `__new__` and
the constructor that `@dataclass` generates. Two forms have no class name at the site. In
`cls(...)` and in `factory(...)` with `factory: type[Shape]` the callee is a value, and
its declared type decides (D9). A struct literal in Rust, `new` in TypeScript and
`super(...)` in a subclass are constructor sites of their languages.

D8. *Derived.* **A site has a kind.** The caller needs to know how a site uses the target,
because the question to the model differs.

| Kind | Example |
|---|---|
| call | `shape.draw()`, `render(scene)` |
| construct | `Circle(2.0)` |
| reference | `callback = shape.draw`: the unit that takes the reference is judged, codalu does not follow the value |
| override | `RoundButton.draw` overrides the target and has to conform to it |
| decorate | `@retry` above a function, for the target `retry` |
| import | `from shapes import Circle`, also a re-export |
| type use | `def scale(c: Circle)` |
| name in text | `_target_: shapes.Circle` in a YAML file, `"shapes.Circle.draw"` in a string (D16) |
| hand-over | `contextlib.closing(pool)`: the object goes to a dependency that may call the target (D34) |

A hit in a comment, a doc comment or a document is not a site at the moment (R32).

### 3.3 Sites that the receiver's type decides

D9. *Derived from R4, R6, R38.* **The rule.** Let the site be `e.m(...)`, let `T` be the
declared type of `e`, and let the target be `C.m`.

- `runs(K, m)` is the definition that a call of `m` on an instance of `K` runs, by the
  lookup order of the language. For the declared type `T` it is the declaration that the
  author of the site read.
- `holds(T)` is the set of project classes whose instances a value declared as `T` can be:
  `T` and its subclasses. The rule below does not need it. Bindings (section 3.9) and D34
  do.

```
reaches    ⇔  runs(T, m) = C.m        for a union: for one of its members
ruled out  ⇔  T is known and runs(T, m) is another definition, for every member
unknown    otherwise
```

For the target `Circle.draw`:

| `T` | Answer |
|---|---|
| `Circle` | `reaches` |
| A subclass of `Circle` that inherits `draw` | `reaches` |
| `RoundButton`, a subclass of `Circle` that overrides `draw` | `ruled out` as a call. `RoundButton.draw` is in the blast radius as an override (D39), and a `super().draw()` inside it is a call that reaches |
| `Shape` | `ruled out`: the site sees `Shape.draw`, and `Circle.draw` has to conform to it (R38) |
| `Drawable` | `ruled out` in the same way; `Circle.draw` is bound once a `Circle` is used as a `Drawable` (R36) |
| A dependency type | `ruled out`: the site sees a declaration of the dependency |
| `Circle \| Text` | `reaches`, through the member `Circle` |
| `Square`, a sibling with its own `draw` | `ruled out` |
| `Any`, missing, or not resolved | `unknown` |

The adapter supplies `runs` and `holds`. The rule itself is the same for every language.

D10. *Derived from R12, R38.* **The closed world and its edge.** codalu knows every class
of the project. It needs that to list the methods that override a target and to find
bindings. Classes that code outside the project derives from ours are not seen. A
dependency type is opaque at first: codalu knows its name and nothing else. Under D9 that
is enough to rule out a receiver that is declared with it. For bindings codalu reads more
from a dependency, as P2 describes. The adapter has a small table of the language's own
standard types, for the element types of containers (D19) and for special forms (D15).

D11. *Derived from R14, R36.* **A protocol is matched by member names.** A class matches
a protocol or interface if it has every required member name, whatever the signatures are.
The list of the classes that match a protocol (R14) uses this check. It can come later:
a class that only matches is not bound (R36), and D9 does not need the match.

D12. *Derived.* **A query names the unit before and after the change.** A renamed or
removed method still has callers under the old name. They are in the blast radius, so the
base search looks for the old name too. The same holds for the places that hand an object
over as a protocol (D35): after the change the object lacks a member that the protocol
requires.

D13. Merged into D9 and D39 on 2026-12-15. It proposed that codalu reports through which
declaration a site sees the target, so that the caller can drop the sites of a contract
that still holds. With R38 those sites are ruled out by the rule itself.

D14. *Derived.* **Overloads are told apart by the number of arguments only.** Kotlin,
Java, C# and TypeScript allow several functions with one name. A site whose argument count
fits no parameter list of the target is `ruled out`. Every finer distinction needs the
types of the arguments and is `unknown` at first.

### 3.4 Uses that a search for the identifier misses

D15. *Derived from R2, R31, R44.* **Special methods have no identifier at the site.** They
fall into two groups.

- The class decides what the method does: `__call__`, `__enter__` and `__exit__`,
  attribute hooks such as `__getattr__`, `__await__`, and constructors (D7). If the target
  is `__call__`, every call whose callee is a value is a site: `x(...)`. Each adapter has
  a table from these methods to the forms that invoke them. The base search matches the
  form, and D9 decides by the type of the operand.
- A convention says what the method does: equality, hashing, ordering, the text forms,
  truth value, length, copying and destruction, and also item access, iteration, `in` and
  the arithmetic operators. codalu reports no sites for them and says in its answer that
  the target is bound by convention (D35). calu's checkers judge these methods (R44).

A method moves from the second group to the first only where practice shows that the
checkers do not suffice.

D16. *Derived from R16.* **A unit can be named in text.** A Hydra file names a class as
`_target_: shapes.Circle`. A string in the code can do the same: `mock.patch(
"shapes.Circle.draw")`, an entry point `shapes.cli:main`, a dotted path in a settings
module. codalu handles all of them with one mechanism and adds format adapters on top.

- In files that are not code and in string literals, a text that spells the full qualified
  name of a project unit is a site of the kind "name in text" with the answer `reaches`.
- The bare identifier in such a place is a site with the answer `unknown`. A registry that
  maps `type: Circle` to a class by a short name cannot be resolved from the text.
- The adapter for Hydra and OmegaConf knows that `_target_` constructs or calls the unit
  and that the sibling keys are its arguments. It reports the keys, so that a renamed
  parameter is visible.

D17. *Derived from R26, R27.* **A computed name is outside the guarantee.**
`getattr(obj, name)` with a name that is not a literal can reach any method. codalu does
not report it as a site. The value it returns has an unknown type, so the linter flags a
call on it (R27). An annotation of that value as a callable does not tell codalu which
method it is. That stays within the limits of R26.

D34. *Proposed by Claude and agreed by the owner (R39).* **A dependency that calls a
method on an object it was given.** `contextlib.closing(pool)` calls `pool.close()`. The name
`close` is not at the site, so the base search misses it. Section 3.9 covers the case
where the dependency declares what it expects. This item remains for the two cases of D38:
the dependency declares nothing, or the unit at the hand-over knows the concrete class. It
finds such uses without a trace through the dependency's code.

1. The site is the hand-over in the project's code: the place where an object of the
   project is passed to a dependency. The unit around it is judged again. Code inside the
   dependency is never a site.
2. A dependency can call a method only by a name that is written in its code. codalu scans
   each installed package once per version and keeps the set of attribute names that its
   code uses. If no dependency uses the name of the target, the target has no hand-over
   site. Most method names of a project are its own, so this step settles most targets
   with one lookup. A package counts as using a name if its own code uses it or a package
   that it depends on does, because a dependency can pass the object on.
3. For a name that dependencies do use, such as `close`, codalu takes the calls into the
   packages that use it. A call is a hand-over site if the declared type of an argument
   can hold the target's class, by the rule of D9. `list[ConnectionPool]` and
   `type[ConnectionPool]` count, and so does an argument of unknown type (R6). The answer
   is `unknown`.
4. Whether `contextlib.closing` calls `close` on its argument is a fact about one version
   of a dependency and not about the site. codalu reports the dependency function and its
   version with the site. The caller judges each pair of function and method name once and
   remembers the answer. Where a dependency declares the parameter as a protocol, the
   member names of the protocol give the answer without a model (level 3 of P2).

5. The adapter ships a table of well-known idioms: `torch.nn.Module.__call__` runs
   `forward`, `threading.Thread.start` runs `run`. An entry names a function or method of
   a dependency and the methods that it calls on its receiver or on an argument. It
   answers step 4 without a model. It also makes a site where the scan sees nothing:
   native code and callbacks (R39).

The remembered judgements of step 4 and the entries of step 5 are facts of the same form.
Claude proposes that codalu holds them in one table, that the shipped entries come with
the adapter, and that calu stores the judged ones and hands them to codalu. This is a
matter for the technology discussion.

Two limits remain (R26). A dependency that computes the name, as `http.server` does with
`"do_" + command`, is not found. Native code is covered only as far as the table lists it.

D40. *Derived from R40.* **Traces of test runs add facts.** With the instrumentation on, a
test run records each entry into a project method whose caller is not project code. For
such an entry the trace walks up the stack to the nearest frame of the project. Native
frames in between do not stop the walk. A record has three parts: the place where the call
left the project, the dependency function that was called there, and the project method
that was reached.

- A trace only adds. It proves that a dependency function reaches a method. It never
  proves that one does not, because a test run takes some paths and not others. A traced
  fact turns an `unknown` site into `reaches`, or it adds a site that the scan did not
  see. It rules nothing out. A missing or wrong trace therefore costs judgements and hides
  no site.
- The fact outlives the place. The place in the project is stale after the next edit. The
  fact "`Module.__call__` runs `forward` on its receiver" is about one version of torch
  and stays valid. codalu keeps the fact in the table of D34, which then has three
  sources: shipped, traced and judged.
- The instrumentation needs no run of its own. It rides on the test runs that happen
  anyway. Tracing runs code of the project, so the rules for running project code apply.
- The same instrumentation serves two more purposes. It sees which method a computed name
  reached, as in `getattr(obj, name)()`, and so brings observed cases back from outside
  the guarantee (R26, D17). It also sees the classes of the values at the places where the
  linter misses a type. That is the logger at run time of R21, with the weaknesses that
  D31 lists.

Four limits remain. A path that no test runs is not seen. A test that replaces the
dependency by a mock shows nothing of the dependency. A call that arrives on a thread
which native code started has no project frame above it; the trace then records only that
code outside the project called the method. An RPC between two processes is not connected,
unless the test runs both ends in one process.

### 3.5 Where declared types come from

D18. *Derived from R10.* **codalu computes an upper bound and ignores control flow.** The
type of a local name is the union of the types of all its assignments in the function. If
one of them is unknown, the name is unknown. In the example of R10, `a` gets
`Drawable | Shape`, and the member `Shape` reaches the target. Narrowing by `isinstance`
would only rule out more sites and can come later.

D19. *Derived from R10, R11.* **The first version reads these sources.** D27 and D33
cover what follows for each language.

1. The annotation of a parameter, a field or a variable.
2. `self` and `cls`.
3. A constructor call: `x = Circle()`.
4. The declared return type of a project function or method. This includes chains:
   `self.scene.active().draw()` is resolved step by step through declared fields and
   declared return types.
5. The element type of a standard container, from the adapter's table: a loop over
   `shapes: list[Shape]` gives `Shape`.

Type arguments of the project's own generic classes are substituted later, not in the
first version. Until then `box.get().draw()` with `box: Box[Circle]` gets the bound of the
type variable, or `unknown` without a bound.

D20. *Derived from R12.* **The result of a call into a dependency is `unknown`.** It
cannot be assumed to be a dependency type, because a dependency can return a project
object that it was given: `copy.deepcopy(circle)`, `sorted(shapes)[0]`. The table of
standard types covers the commonest of these. The rest is `unknown` until an annotation
says otherwise.

D21. *Derived from R9.* **Decorators and annotations have three roles.**

- They belong to what codalu reports as the contract of a unit, next to its signature and
  its doc comment. A decorator that is added, removed or changed is then a change that
  calu judges (R9).
- A decorated unit is a site of its decorator, of the kind decorate. When the contract of
  `retry` changes, every unit under `@retry` is in the blast radius.
- A decorator can replace the function. Calls of a decorated function keep its declared
  return type only if the decorator is known to keep the signature: it is in the adapter's
  table, or its own declaration says so. Otherwise the result is `unknown`.

D22. *Proposed, from R19.* **A type oracle between the explain-away layer and the model.**
For a site that is `unknown` only because a type is missing, codalu can ask a tool with
full type inference for the type of that one expression. This is the task where such a
tool is the best solution: a single question, asked only for the sites that codalu could
not settle. It is the same question that produces a fix for the linter (D30). The fix
writes the answer into the code once; the oracle asks it at every query. For Rust and
Kotlin, D33 is the wider alternative.

### 3.6 The index

D23. *Derived from R17, R22.* **The stored state is a set of facts per file.** The facts
of a file depend on its text alone: its definitions, its imports, its sites and the
bindings of its local names. A changed file replaces only its own facts. A few tables
across files are updated from the difference between the old and the new facts: name to
files, type to direct subtypes, qualified name to definition.

D24. *Derived from R17, R22.* **Everything across files is computed per query.** Where an
import leads, which classes a type holds and which type a receiver has are computed for
the sites of one query, from the facts. codalu never analyses the whole program in one
pass. This is the difference to a type checker, and it is what keeps an update cheap.

D25. *Derived from R13, R14, R15, R19.* **These questions can be asked of the index.**

| Question | Source |
|---|---|
| The units of a file with their locations | definitions |
| The signature, doc comment, decorators and location of a unit | definitions (R19) |
| All types of the project; the supertypes and subtypes of a type | R13 |
| The members of a type and the definition that `runs(K, m)` picks | D9 |
| The classes that match a protocol or interface | R14, D11 |
| What a name in a file refers to, through renames and re-exports | R15 |
| Which units import or re-export a unit, and under which names | R15 |
| The sites of a name, a syntactic form or a qualified name in text | D3, D15, D16 |
| The calls into a dependency package, and the attribute names a package uses | D34 |
| The bindings of a unit, and the bindings that a file establishes | D37 |
| The blast radius of a changed unit | R1 |

D41. *Derived from R43.* **What is persisted, and under which key.** The index of the
project stays in memory (R17). codalu persists what it reads from dependencies:

- the set of attribute names that the code of a package uses (D34),
- the declarations it read for bindings: member names of types and parameter types of
  functions (D36),
- the traced facts about a package (D40).

The key is the package's name and version. A package that is installed from a local
directory has no version that says what its files contain, so its key includes the state
of its files. One store serves every project and every checkout of a machine, because the
same version of a package gives the same result. Everything in the store can be computed
again; a missing or damaged entry leads to a new scan. A wrong entry can hide a site, so
the store has to be at a place that an agent under supervision cannot write. Where that is
belongs to the technology discussion.

D26. *Derived from R22.* **A query never answers from stale facts.** An agent, a shell
command and a person all change files. codalu does not rely on being told. Before a query
it finds the files whose content changed and updates their facts.

Three smaller properties:

- *Stated in R41.* One query covers one step of the call chain. calu judges the unit of
  each site and asks again only for a unit whose own contract changed.
- *Forced by the honesty concept.* A query stays inside one checkout
  (`CODE_HONESTY_EXPLAINER.md`: a check never looks beyond its checkout).
- *Derived from R41.* codalu judges no contract. It gives the parts of a unit's contract
  for a given content of a file: signature, doc comment, decorators and base classes
  (D25). calu compares them or hands them to its model.

### 3.7 The language-agnostic layer and the adapters

D27. *Derived from R18.* **The core owns the data and the rules; an adapter supplies the
language as code.** The core has the facts, the tables, the name resolution of D5, the
rule of D9 and the answers. An adapter supplies:

- the parser and the extraction of facts from a file,
- the scopes and the module system: how an import is resolved to a file,
- the syntax of type expressions,
- `holds` and `runs`,
- the table of special forms (D15) and the table of standard types (D10, D19),
- the constructs that pass a value around the type check (D4).

The languages differ too much in dispatch for a description by data alone. The columns
for Rust and Kotlin describe an adapter of codalu's own; D33 is the alternative.

| | Python | TypeScript | Rust | Kotlin |
|---|---|---|---|---|
| Types at function boundaries | optional; the linter requires them | return types optional; the linter requires them | required by the language | return types optional for expression bodies; the linter requires them |
| Types of local names | rarely written | rarely written | rarely written | rarely written |
| Subtyping | nominal with multiple inheritance; structural for `Protocol` | structural, also for classes | none between structs; traits with explicit `impl` | nominal: one superclass, several interfaces |
| What `runs` has to model | method resolution order, `super()`, special methods, descriptors | class chain, optional members | inherent methods before trait methods, auto-deref, generic bounds, `dyn`, blanket impls | virtual members, extension functions bound by the declared type, overloads, implicit receivers in lambdas |
| Around the type check | `Any`, `cast`, `# type: ignore` | `any`, `as`, `!`, `@ts-ignore` | `unsafe` | reflection, unchecked casts of generics, Java platform types |
| Main obstacle | dynamic features; dependencies without types | a structural match needs the member list, also of a dependency type | macros hide code from a parser; long chains over standard generics | inferred return types; Java sources in the same project; generated code |

D33. *Derived from R30.* **A native tool can stand behind an adapter.** For Rust, Java and
C# such tools exist: rust-analyzer, Eclipse JDT and Roslyn resolve every call to one
definition. rust-analyzer also resolves names inside expanded macros, so work after macro
expansion is possible (R29). An adapter on such a tool turns the target into definitions,
asks for their references and maps the result to the three answers. Four facts limit the
option.

- The tool reports the references to one definition. A call through `Shape` is a reference
  to `Shape.draw`. codalu still has to add the declarations that the target overrides. It
  then gets some sites too many: a call on a `Square` that inherits `Shape.draw` is among
  the references to `Shape.draw`.
- The tool needs the project's build to resolve. It starts slowly and uses much memory
  compared with D23 and D24.
- Resolving the build runs code of the project: build scripts and procedural macros in
  Rust, Gradle scripts for Kotlin. Under honesty enforcement, code of the project runs
  only in a clean state. The tool then needs a sandbox, or it works without these steps.
- Claude knows no mature tool for Kotlin outside IntelliJ. This has to be checked.

### 3.8 The linter

D28. *Derived from R20.* **The linter and the explain-away layer share one resolver.** The
places where the linter suggests an annotation are exactly the sites that get `unknown`
for a missing type. The count of those places measures how much the fast path covers.

D29. *Proposed by Claude and agreed by the owner; narrower than R20.* **The linter suggests only where an annotation can
save a judgement, and it names the cause.** A call `x.strip()` on an unknown receiver
costs nothing as long as no unit of the project is called `strip`: it is in no blast
radius. The suggestion appears only where the called name is the name of a project unit.
It names what is missing at the origin, for example "the return type of `load_scene` is
not declared". One declared return type often settles many sites.

D30. *Derived from R21.* **A fix is checked before it is offered.** After the annotation
is inserted, the type checker runs on the file. A fix that the type checker rejects is not
offered. A fix that the type checker cannot check, because the value comes from `Any`, is
offered with that remark: it is a claim by the author.

D31. *Derived from R21, asked for by the owner.* **Where a fix by a tool fails.**

| Case | Static inference | Logger at run time |
|---|---|---|
| A dependency returns a project object that it was given: `copy.deepcopy(c)`, `pool.submit(f).result()`, `cache.get(key)` | Right if the dependency declares a generic signature. `Any` or a base type if it has no types or loose ones | Logs the class that came back in this run |
| The value is built from data: a configuration, `instantiate(cfg)`, JSON, a row of a database, an injection container, a plugin registry | `Any` | Logs this run's class; another configuration gives another class |
| Metaprogramming: an untyped decorator, a class made at run time, methods added by a metaclass, `__getattr__` forwarding, monkeypatching | Sees the wrapper's signature or no member at all | Logs a proxy, a mock or a class that has no name in the source |
| Type arguments | `list[Unknown]` for an empty literal; a type variable without a solution; an argument lost in an untyped generic | Samples the elements: nothing for an empty container, a part of the union for a mixed one |
| The type is too narrow | Infers from the first assignment (`x = None`) or from the assignments inside the class only | Sees the tested paths only: no `None`, no other subclass, test doubles in place of the real class |
| The level of abstraction | Gives the declared type of the assigned expression, which is the right one | Gives `Circle` where the author meant `Shape` |
| The type cannot be written | A lambda, a local class, an anonymous object type, a closure or `impl Trait` in Rust, a private type of a dependency | The same |
| The place takes no annotation | In Python: a loop variable, a `with ... as` name, a target of tuple unpacking (all three need a separate declaration line), a lambda parameter (none possible) | The same |

A too narrow annotation is the dangerous case, because codalu then rules out sites that
reach (D4). The type checker catches it where the other assignments are typed, and misses
it where they come from `Any`. A logger at run time produces too narrow types by its
method, so its output always needs the check of D30 and a person's decision.

D32. *Proposed, from R33.* **The linter points calu at the declarations that the code
does not back.** An annotation or a cast whose value has an unknown type is a claim: the
code around it shows no reason for it. The linter reports these places, so that calu's
check knows which declarations it has to question (R33). Where the linter recommends to
tighten a value of type `Any` (R25, R27), it recommends a form that is checked at run time
if the language has one: `assert isinstance(shape, Shape)` in Python rather than
`cast(Shape, shape)`. A wrong claim then fails where it is made and hides no site.

### 3.9 Mandatory contracts

D35. *Derived from R35, R36.* **A binding.** A binding says that a method of the project
has to conform to a declaration: the method `C.m`, the declaration `D.m`, and how the
binding came about.

| How | When | Evidence |
|---|---|---|
| by inheritance | `C` inherits from the class of `D.m`, and `C.m` overrides `D.m`. A class that names a protocol among its bases is bound this way too | the class definition |
| by hand-over | The class of `D.m` is a protocol or an interface, and a value goes where it is declared: as an argument, in an annotated assignment, or as a return value | the places of the hand-over |
| by convention | `m` is a special method whose contract the language defines | the adapter's table |

A binding by inheritance is for `runs(C, m)`, which need not be defined in `C` itself. A
class `X(Circle, Other)` binds `Circle.draw` to `Other.draw`, if `X` takes `draw` from
`Circle`.

D36. *Derived from R36.* **A hand-over binds the declared type of the value.**
`contextlib.closing` declares its parameter as a protocol with the member `close`. In
`closing(pool)` with `pool: ConnectionPool` the binding is from `ConnectionPool.close` to
that member. In general the value has the declared type `T`, and for each member `m` of
the protocol the binding is from `runs(T, m)`. Three things follow.

- A subclass of `T` needs no binding of its own. Its override is bound to the method of
  `T` by inheritance, and conformance carries through.
- codalu needs the declared parameter types of those dependency functions that receive an
  object of the project. This is a narrow part of level 3 of P2.
- A value of unknown type gives no binding. The linter reports the place if the protocol
  has a member with the name of a project method.

D37. *Derived from R35.* **What codalu answers about bindings.**

- The bindings of a unit. For each one codalu gives the declaration with its signature,
  its doc comment and its location, how it binds, and the evidence. It reads the
  declaration of a dependency from the dependency's source or stub file with the adapter's
  parser (R19).
- The bindings that a file establishes. An edit that adds a base class or a hand-over
  creates a binding for a method elsewhere, and calu has to learn of it.

calu judges a method against its mandatory contracts when the method changes and when a
binding appears. Documentation cannot settle such a finding (R35). A binding by hand-over
has a second way out: the code stops passing the object as that protocol.

D38. *Derived from R35, R38.* **A binding takes the place of sites.** A unit that knows an
object only through the declaration `D` relied on the contract of `D.m`. While `C.m`
conforms, that unit needs no new judgement, and the dependency's own callers need none
either. Two cases are left for D34.

- The dependency declares nothing: its parameter has no type, so no assumption is stated.
- The unit knows the concrete class and may rely on more than the mandatory contract.
  `model(x)` with `model: Model` runs `Model.forward` through `Module.__call__`. Such a
  place stays a site for `Model.forward`. D34 then looks only at places whose declared
  type is the class of the target or a subclass that inherits the method.

D39. *Proposed by Claude and agreed by the owner (R38); it replaces R5.* **The same rule
inside the project.** An override
has to conform to the declaration it overrides, also when a project class or a project
protocol declares it. A change of `Circle.draw` then never puts the callers through
`Shape` or `Drawable` into the blast radius. A `Circle.draw` that no longer conforms is a
finding at `Circle.draw`. Unlike a third-party contract, the contract of `Shape.draw` can
be changed to settle it. That is an ordinary change of `Shape.draw`, with its own blast
radius: the callers through `Shape` and the other overrides. The blast radius of a method
is then:

```
sites that see the target as their declaration   (receiver declared as C, or as a subclass that inherits m)
+ the methods that override the target           (each has to conform to the new contract)
+ the methods bound to the target by hand-over   (if the target is a member of a protocol)
```

## 4. Open points

All points P1 to P13 were settled on 2026-12-15 and moved into sections 2 and 3, except
P2: P1 (R33, D4), P3 (R18, R29, R30, D33), P4 (D29), P5 (R44, D15), P6 (R27, D17), P7
(R32), P8 (R26), P9 and P13 (R38, D39), P11 (R42, R43), P12 (R39, D34). P10 was withdrawn:
calu's model already judges whether a contract changed (R41).

P2. **What codalu reads from dependencies (R12).** The owner asked for examples. The
target is `ConnectionPool.close`, a method of the project. The base search finds every
`.close(`.

A receiver whose value comes from a dependency:

```python
resp = requests.get(url)       # cannot be a ConnectionPool
resp.close()

pool = copy.copy(self.pool)    # is a ConnectionPool
pool.close()
```

Both assignments look the same to codalu: a name gets the result of a call into a
dependency. Without the declarations of `requests` and `copy` it cannot tell them apart,
so both sites are `unknown` (D20). The linter recommends an annotation (R34).

A receiver with a dependency type:

```python
def stop(client: redis.Redis) -> None:          # a class
    client.close()

def release(res: somelib.Closeable) -> None:    # a protocol that requires close()
    res.close()
```

Since R38 both sites are `ruled out` by D9, and codalu need not tell a class from a
protocol. A call `release(pool)` binds `ConnectionPool.close` to the protocol (D36).

What is left to read from a dependency serves the bindings and the fallback of D34:

1. The member names of a dependency type that the project inherits from or hands an object
   over as, so that codalu knows which methods are bound. An `override` marker gives the
   same for inheritance.
2. The declared parameter types of the dependency functions that receive an object of the
   project (D36).
3. The attribute names that the code of each package uses (D34, agreed in R39).
4. The declared return types of the dependency functions that the project calls. This
   would settle the first example without an annotation. For Python's standard library it
   needs stub files, because the library's own source has no annotations.

Claude proposes 1 to 3 for the first version and 4 only when the count of `unknown`
answers by cause shows that it pays. The owner has not objected; to confirm.

These proposals by Claude are in section 3 and the owner has not confirmed them one by
one:

- D22: a type oracle that is asked for the type of one expression at a site that stayed
  `unknown`.
- D32: the linter reports declarations that the code does not back, and it prefers a form
  that is checked at run time.
- D34: codalu holds the shipped, traced and judged facts about dependencies in one table,
  and calu stores the judged ones.
- D14, D16, D18, D19: overloads told apart by the number of arguments; one mechanism for
  names in text; the upper bound without control flow; the sources of declared types in
  the first version.

## 5. Technology

Status: proposed by Claude on 2026-12-15. The owner decided T1, T2, T5 and T15 (R45); the
other items are proposals. Each item names the choice, the reason and the alternative. A
fact marked "checked" was looked up on the web on 2026-12-15. Every other fact about a
tool is from Claude's knowledge and has to be checked before the design relies on it.
Section 5.7 has what the first tests of the parsers showed.

### 5.1 Language and process

T1. *Decided (R45).* **Rust.** codalu is written in Rust (R22). The targets of R42 ask for an index of
250,000 lines in under a second and under 100 MB. A parser in Python does not reach either
number. calu's rule "Python first" has this one exception by the owner's decision. The
part inside calu is a thin Python client.

T2. *Decided (R45).* **codalu runs as a process of its own.** calu starts one `codalu serve` and talks to
it over its standard input and output. The alternative is an extension module that calu
imports (PyO3). The reasons for a process:

- A fault in codalu or a query that uses too much memory does not stop `calu serve`, which
  runs many sessions. calu starts codalu again. While it is away, every site is `unknown`
  (D1).
- codalu reads files that an agent writes. calu can run as root. A parser should not run
  as root on such input, and a process of its own can run as the user of the session.
- The operating system can limit the memory of a process (R42).
- calu stays a pure Python package. codalu is a binary inside its own wheel, built with
  maturin, as Ruff and uv are shipped. calu depends on that wheel.
- The linter is the same binary, called as `codalu lint`.

The core is a library crate, so an extension module can be added later. The process brings
two costs: a protocol that has to be versioned, and a client in calu.

T3. **The protocol is JSON-RPC 2.0, one JSON object per line.** The first exchange names
the protocol version. The requests follow D25: open a checkout, refresh, blast radius,
bindings of a unit, bindings of a file, a unit's contract parts, the outline of a file,
the types and their hierarchy, lint, add facts, statistics. The Rust types of the messages
generate a JSON Schema, and the Python client is checked against it.

T4. **codalu writes no file.** It reads the checkout and the store of D41. What it wants
persisted, it returns to calu, and calu writes it. The store can then be at a place that
the session's user cannot write, while codalu runs as that user.

### 5.2 Parsing and search

T5. *Decided (R45).* **One parser per language, written in Rust, with a typed syntax
tree.**

| Input | Parser | State |
|---|---|---|
| Python | the parser crates of Ruff (`ruff_python_parser`, `ruff_python_ast`) | MIT. Published on crates.io as version 0.0.24 of 2026-12-10 (checked there; a web search had said otherwise). The crates call themselves internal components of Ruff, so codalu pins the exact version |
| TypeScript, JavaScript | oxc (`oxc_parser`, `oxc_semantic` for scopes) and `oxc_resolver` for imports | MIT. `oxc_resolver` is on crates.io and resolves `paths`, `extends` and project references of `tsconfig.json` (checked). The versions are below 1.0, so codalu pins them |
| YAML | `saphyr-parser`, which gives the position of every value | Needed for `_target_` and its sibling keys (D16) |

The usual choice for a tool with many languages is tree-sitter. Three reasons speak
against it here. An adapter is code per language anyway (D27), so one parsing interface
for all languages saves little. A typed tree lets the compiler check the code that
extracts the facts, where tree-sitter gives node kinds as strings. And tree-sitter's
parsers are generated C code, which would read agent-written input. tree-sitter stays the
choice for a future language without a good parser in Rust (R45).

Two risks come with the choice. The interface of Ruff's crates changes without notice, so
only one module of codalu may touch it, and an update of the pinned version is planned
work. Astral, the maker of Ruff, was acquired in 2026 (checked, from one source); the
licence stays MIT and a fork is possible.

T6. **The base search runs on codalu's own index of words.** While it reads a file, codalu
records the identifiers, the attribute names and the words in string literals. For files
that are not code it records the words. A table maps each word to its files. Which files
are read follows `.gitignore`, through the `ignore` crate of ripgrep. Documents such as
Markdown are left out as long as R32 holds.

### 5.3 The index

T7. **The index is written by hand, without a framework for incremental computation.**
D23 and D24 need only this: facts per file, three tables across files, and everything else
computed per query. A framework such as salsa would track dependencies between derived
values that codalu does not keep.

- The facts of a file are immutable and are keyed by a hash of the content. Two worktrees
  with the same content of a file share one record.
- Names are interned, and references are 32-bit numbers. codalu keeps neither the syntax
  tree nor the source text after it has extracted the facts.
- The first build parses the files in parallel.
- A query reads a snapshot of the index. An update replaces the snapshot.
- A file whose extraction fails or panics is recorded as unreadable. Its sites are
  `unknown`.

T8. **Changed files are found by a walk before each query.** codalu compares size and
modification time of every file and hashes the files that differ. For 10,000 files this
should stay within the 100 ms of R42; a measurement has to confirm it. Notifications of
the file system can speed this up later. They never replace the walk, because they can be
lost.

T9. **The store of dependency scans is a directory of files.** There is one file per
package and version, in a compact binary format with a format version and a checksum. calu
writes it with an atomic rename (T4). The data is written once and read whole, so a
database adds nothing.

T10. **The Python environment is read from its files.** codalu finds the installed
packages from `pyvenv.cfg`, the `site-packages` directory, the `.pth` files and the
`dist-info` directories. It starts no interpreter, because an interpreter runs code of the
environment at its start.

### 5.4 Tools outside codalu

T11. **The tracer is a small Python package on `sys.monitoring`.** That interface exists
since Python 3.12 and costs little for code that is not watched. calu switches the tracer
on through the environment of a test run. The tracer writes records in lines of JSON, and
calu hands them to codalu (D40). The tracer has to be importable in the project's
environment, not in calu's.

T12. **Tools with full type inference stay outside and are chosen later.** They serve the
linter's fixes (R21) and the type oracle (D22). The first version has no oracle: a site
that stays `unknown` goes to the model.

| Tool | State | Use |
|---|---|---|
| basedpyright | calu's repository uses it as its language server | The type of one expression, through hover or inlay hints. Both give text that has to be parsed |
| Pyrefly | 1.0 since May 2026 (checked) | `pyrefly infer` writes draft annotations for parameters, return types and element types of containers. Its makers say that every change needs a review (checked), which fits R21 |
| ty | below 1.0 (checked) | Not yet |

T13. **The languages after TypeScript go through native tools where these are better
(R30, D33).** rust-analyzer is the candidate for Rust. For Kotlin, JetBrains' own language
server reached alpha in 2026 (checked). Both are evaluated when their turn comes.

### 5.5 Project

T14. **Layout.** `lib/codalu/` is a Cargo workspace.

| Path | Content |
|---|---|
| `crates/codalu-core` | Facts, tables, name resolution, the rule of D9, bindings, answers |
| `crates/codalu-python`, `crates/codalu-typescript` | The adapters |
| `crates/codalu-text` | Names in text, YAML, Hydra |
| `crates/codalu-cli` | The binary `codalu`: `serve`, `lint`, and a query for the command line |
| `tracer/` | The Python tracer |
| `cases/` | The case corpus (T16) |

The Python client lives in calu. The checks are `cargo fmt`, `cargo clippy` without
warnings, the tests, and `cargo deny` for licences and known vulnerabilities. A file
`rust-toolchain.toml` pins the compiler.

T15. *Decided (R45).* **Licence.** codalu is under the MIT licence. This covers the
crates, the binary and the tracer. The Python client inside calu is part of calu and has
calu's licence. calu and codalu are separate programs that talk over a pipe (T2), so
calu's GPL-2.0-only does not limit the libraries of codalu.

- Libraries under MIT, BSD, ISC, Apache-2.0, MPL-2.0 and similar licences are used freely.
- Libraries under the AGPL or another Affero licence are not used. `cargo deny` refuses
  them.
- A library under the GPL or the LGPL would put conditions on the distribution of the MIT
  binary. Claude asks the owner before it adds one.
- The stub files of Python's standard library (typeshed, Apache-2.0) may be shipped with
  codalu if level 4 of P2 is built.

T16. **Tests.**

- A case corpus. Each case is a small project with the expected sites and answers. Every
  rule of section 3 has cases, and every defect found later becomes one.
- A comparison with traces. A mode of the tracer records every call between two units of
  the project. On a real project with tests, no traced call may be `ruled out` by codalu.
  calu's own repository is the first such project. This tests the guarantee of D1 on real
  code without a hand-written expectation.
- The same run gives the share of `unknown` answers for the target of R42.
- Fuzzing of the adapters: no input makes codalu crash or hang.
- Benchmarks for the numbers of R42, on calu's repository and on a generated project of
  3 million lines.

T17. **Prior art, and why codalu does not build on it.**

| Work | What it is | Why not |
|---|---|---|
| Usage search of language servers | References as the type checker resolves them | R2 |
| SCIP and LSIF indexers | An index file written by a batch run of a type checker per language | The same answers as the language server, slow to update, no third answer |
| Stack graphs | Name resolution from facts per file, which is the structure of D23 | Names only, no types. The description language is hard to write. GitHub archived the repository on 2025-09-09 (checked) |
| Glean, Kythe | Infrastructure for indexes of very large repositories | Batch indexers and a server; far more than a checkout needs |

### 5.6 Decisions for the owner

Decided on 2026-12-15 (R45): Rust, a process of its own, parsers in Rust per language, the
MIT licence. The owner also decided that the Rust toolchain goes on the development
machine and into the development container, in the version that the UI test containers
already had (1.98.1), and that the parsers are tested on real code and on the edge cases
of realistic use. Section 5.7 has the results. T7 and T8 are not measured yet, because no
facts are extracted so far.

### 5.7 What the parser tests showed (2026-12-15)

The workspace of T14 exists with the two adapter crates and the command
`codalu parse-check`, which parses every file below a path and reports problems, panics,
time and memory. The numbers are from the development machine with 24 cores.

Speed and memory, for parsing alone:

| Code | Files | Lines | Time on 24 cores | Time on one core | Peak memory |
|---|---|---|---|---|---|
| calu's Python sources | 487 | 246,000 | 0.04 s | 0.44 s | 13 MiB on one core |
| The installed Python packages of calu | 20,301 | 2.58 million | 0.25 s | about 4.4 s | 72 MiB |
| The installed JavaScript and TypeScript packages of the VSCode extension | 9,078 | 1.48 million | 0.12 s | about 1.1 s | 110 MiB |

Parsing takes a small part of the budgets of R42. Extraction and the tables are not
measured, because they are not written.

Correctness on real code:

| Code | Result |
|---|---|
| calu's sources, 487 Python and 92 TypeScript files | Every file parses without a problem |
| 20,301 installed Python files | Every file parses without a problem |
| The test suite of CPython 3.14, 1,122 files | The same verdict as CPython's own parser on all files but three, which differ in the declared encoding |
| 64,488 code strings from that test suite, most of them invalid on purpose | The same verdict as CPython on all but 24. No panic |
| 9,078 installed JavaScript and TypeScript files | 13 not accepted at first: 7 had JSX in a `.js` file (fixed), 2 have a `return` at the top level of a CommonJS file, 4 are declaration files with a form the parser refuses |
| 12,437 test cases of the TypeScript 6.0.3 compiler, split into 16,199 files | The parser refuses 6 cases for which the compiler records no error: 4 are placeholder files that the compiler never reads, 1 is a shebang line that the test format moved off the first line, 1 uses the character U+0085 as a line end |

The 24 Python differences are all checks that CPython makes beyond its grammar, or
encodings. None is valid Python that Ruff's parser refuses.

- Ruff's parser accepts a null byte in the source, a `from __future__ import` of an unknown
  feature, mixed tabs and spaces, and a format specification nested more than two levels.
- It accepts `[*x for x in xs]`, which is new syntax of Python 3.15 and is reported as
  unsupported for an older target version.
- It refuses an f-string as the key of a mapping pattern, which CPython's parser accepts
  and its compiler refuses.

For TypeScript the comparison is against the errors that the compiler's test suite
records, not against the compiler's parser itself, so it is less exact than the Python
comparison. The download of the TypeScript 6 package as a reference parser was refused by
the permission system of the session.

Realistic edge cases are permanent tests now (`crates/*/tests/realistic.rs`). One Python
module and one TypeScript module hold the forms that the adapters have to read: relative
and renamed imports, wildcard imports, imports under `TYPE_CHECKING` and in `try`,
re-exports, decorators with arguments, properties with setters, overloads, nested classes
and functions, protocols, generics in old and new syntax, `match`, `async`, f-strings,
metaclasses, stub files; type-only imports and exports, namespaces, `declare module`,
`declare global`, enums, abstract classes, accessors, private names, parameter properties,
overloads, mapped and conditional types, JSX. Both parse without a problem and give every
definition.

Four findings matter for the design.

- **A TypeScript file with a syntax error often gives no tree.** oxc returned no tree for
  793 of the 1,521 invalid files of the compiler's test suite, and for a function call
  that is left open in the middle of an edit. Ruff's parser always returns a tree: from
  the corresponding half-written Python file it still gives every definition, also the
  one after the error. For TypeScript, codalu has to keep the facts of the last content that parsed,
  or it loses the definitions of a file while an agent works on it.
- **The declared encoding of a Python file decides.** codalu decodes UTF-8, ASCII and
  Latin-1. A file in another encoding is not read, and its sites are `unknown`. None of
  the 20,301 installed files needs another encoding.
- **JavaScript is parsed with JSX on**, because packages ship JSX in `.js` files.
- **Very deep nesting ends the process**, because Rust cannot catch a stack overflow. With
  the default stack oxc fails at 10,000 nested calls and Ruff's parser at 100,000; a stack
  of 1 GiB moves both limits by a factor of ten or more. The owner decided that this is no
  case of realistic use and needs no work now.

The tools of the comparison are in `tools/`: `compare_python.py`,
`extract_python_snippets.py` and `split_ts_cases.py`.
