# Codalu requirements

codalu answers one question for calu's code honesty feature: when the contract of a unit
of code changed, which places in the project might use that unit and have to be judged
again? The set of those places is the blast radius of the change.

The [original notes](NOTES.md) record the examples and decisions behind
these requirements. The [final design](DESIGN_FINAL.md) describes how we
intend to meet them.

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
does for third-party declarations (R35). Check an override once against the declaration.
Callers through the supertype rely on that agreement. For structural protocols see R36.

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

R36. **Structural protocol matching with an LLM oracle.** Codalu tracks each named
protocol's required method names and relaxed call signatures (positional arity and
keyword parameter names, ignoring return-type variance). When a type structurally matches
a protocol without an explicit relationship (inheritance, direct typed use, or an inline
binding comment), Calu asks its LLM oracle once whether the type is meant to satisfy that
protocol (reading the implementation, docstrings, and comments) and caches the verdict
(`bound` or `unrelated`) rather than reviewing every call site or chasing complex
indirect dataflow. Codalu accepts explicit caller-supplied bindings (and exclusions) as
well as inline comment syntax. When a type ceases to match a protocol it previously
matched, Codalu emits a `protocol_unmatch` event so Calu can run a consistency review.

Honesty is a property of the project. If a change breaks a bound agreement, flag the edit
that broke it once, even if the project uses shapes as drawables in hundreds of places.
Restoring compatibility or removing all the uses that require it can settle the finding.
Any independent promises still have to hold.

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

## The rule agreed in R20

D29. *Proposed by Claude and agreed by the owner; narrower than R20.* **The linter suggests only where an annotation can
save a judgement, and it names the cause.** A call `x.strip()` on an unknown receiver
costs nothing as long as no unit of the project is called `strip`: it is in no blast
radius. The suggestion appears only where the called name is the name of a project unit.
It names what is missing at the origin, for example "the return type of `load_scene` is
not declared". One declared return type often settles many sites.
