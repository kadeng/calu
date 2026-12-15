# codalu: design, version 4

Status: proposal of 2026-12-15, written by Claude. This document has the content of
`DESIGN_V3.md`, rewritten for reading and review. It also applies the three corrections
that the review of version 3 recommended; appendix B lists them. The owner has not yet
confirmed the six points of section 13. Nothing beyond the parser check is implemented.

The owner's requirements are R1 to R45 in `DESIGN.md`, section 2. They hold unchanged, and
this document records no new decision of the owner. Like the earlier designs, it does not
refer to calu's present implementation (R24).

| To read | Sections |
|---|---|
| The idea and the decisions that are asked of you | 1 |
| An example from start to end | 2 |
| The design itself | 3 to 5 |
| Dependencies, the index, the process, tools around it | 6 to 9 |
| Tests, limits, order of work | 10 to 12 |
| The points to confirm, in full | 13 |

## 1. Summary

codalu is a helper process for calu's code honesty feature. After a change it finds the
code that did not change and whose honesty judgement no longer holds, and it says why.

```
              calu                                        codalu
  +-----------------------------+   old and new    +-----------------------------+
  | knows what it judged before |   contents       | parses the files            |
  | judges meaning with models  | ---------------> | finds the places that may   |
  | remembers the verdicts      |                  |   use a changed unit        |
  | decides whether a checkout  | <--------------- | gives each place an answer  |
  |   is clean                  |   places,        | says what it could not      |
  +-----------------------------+   obligations,   |   examine                   |
                                    gaps           +-----------------------------+
```

calu owns every question of meaning: whether a contract changed, whether one method
conforms to another, whether a unit is honest. codalu owns the search. It reads code and
returns places, declarations and reasons.

The design rests on six statements.

1. The search starts from the text. codalu takes every place that names the changed unit
   and then removes candidates, each with a reason. A place that it cannot remove stays.
2. Each place gets one of four answers: `reaches`, `covered`, `unknown` or `ruled_out`.
3. A call through a base class or a protocol is `covered`. calu checks once that the
   override conforms to the declaration, and the callers through that declaration need no
   review. This is the rule the owner agreed to (R38).
4. If a declaration leaves a behaviour to its implementations, the unit that chose the
   implementation is reviewed. `Callable` is such a declaration.
5. A reply names what codalu could not examine. An empty reply with such a gap is not a
   clean result.
6. The index holds facts per file. Everything that spans files is computed for one batch
   of questions and then dropped.

The goals have an order. A skipped review needs a reason that can be checked, because a
missed caller stays verified for good and a candidate too many costs one judgement. The
performance targets of R42 come second. Simplicity comes third: codalu gets a new
mechanism when a measurement shows what it saves, and where a precise answer would need a
second type checker, codalu keeps the candidate and counts it.

The owner is asked to confirm six points. Section 13 has them in full.

| Point | Question |
|---|---|
| Selectors | Is the unit that chose an implementation reviewed when the declaration leaves the behaviour open? |
| Order of work | May the linter's fixes, the package scan, the traces and the store come after the Python path? |
| Type tool | Does a tool with full type inference stay optional and come after a measurement? |
| `callees` | Does codalu also report what a unit uses, which widens its scope? |
| Constructors | Is a subclass's constructor free of the constructor of its base? |
| Views | Will calu supply the contents that code was last judged against? |

### Terms

| Term | Meaning |
|---|---|
| Unit | A function, a method, a class, or the top-level code of a module |
| Contract | What a unit promises: its name, its signature and its documentation |
| Target | The unit whose contract changed |
| Site | A place that may use the target |
| Owner | The unit that runs a site. For a configuration file: the file and the key path |
| Declaration | The definition that the author of a site read. For `s.draw()` with `s: Shape` it is `Shape.draw` |
| Obligation | The requirement that one method conforms to a declaration |
| Witness | The place that makes an obligation exist, for example a hand-over |
| Selector | A place where code chose a concrete implementation and handed it on |
| View | An immutable set of files with their contents |
| Gap | Something codalu normally examines and could not examine this time |
| Limit | Something codalu never examines at the current stage |
| Dependency | Code that the project uses and does not contain |
| Adapter | The part of codalu that knows one language or one file format |

## 2. An example

```python
class Drawable(Protocol):
    def draw(self) -> None: ...

class Shape:
    def draw(self) -> None:
        """Draw the shape on the canvas."""

class Circle(Shape):
    def draw(self) -> None:
        """Draw the circle on the canvas."""      # this contract changes

class RoundButton(Circle):
    def draw(self) -> None: ...

def render(d: Drawable) -> None:
    d.draw()

render(Circle())                                  # a Circle is used as a Drawable
```

The contract of `Circle.draw` changes. The picture shows what is bound to what. A solid
line is a binding by inheritance, a dotted line a binding by hand-over.

```
      Drawable.draw  (protocol)              Shape.draw
            ^                                    ^
            :  bound, because a Circle           |  bound, because Circle
            :  is handed over as a Drawable      |  inherits from Shape
            :                                    |
            +............ Circle.draw -----------+      <-- the target
                              ^
                              |  bound, because RoundButton inherits from Circle
                              |
                      RoundButton.draw
```

codalu answers for each place where `draw` is used.

| Site | Receiver is declared as | Answer | Why |
|---|---|---|---|
| `c.draw()` | `Circle` | `reaches` | The author read `Circle.draw` |
| `s.draw()` | `Shape` | `covered` | The call can run `Circle.draw`, but the author read `Shape.draw` |
| `s.draw()` after `isinstance(s, Circle)` | `Shape` | `reaches` | The code shows that it knows the concrete class |
| `d.draw()` in `render` | `Drawable` | `covered` | A `Circle` is handed over as a `Drawable` |
| `q.draw()` | `Square \| None` | `ruled_out` | Neither member can be a `Circle` |
| `x.draw()` | `Any` | `unknown` | No type to decide by |
| `super().draw()` in `RoundButton.draw` | | `reaches` | The next definition in the lookup order is the target |

The reply also carries three obligations.

| Obligation | Why calu judges it |
|---|---|
| `Circle.draw` conforms to `Shape.draw` | The implementation changed |
| `Circle.draw` conforms to `Drawable.draw` | The implementation changed |
| `RoundButton.draw` conforms to `Circle.draw` | The declaration changed |

calu then has this work: it reviews the units that own the three `reaches` sites, it
judges three obligations once each, and a model reads the one `unknown` site. The two
`covered` sites and the `ruled_out` site cost nothing. If a hundred functions call `draw`
through `Shape`, the cost stays at one obligation.

## 3. What a reply contains

### 3.1 Four answers for a site

| Answer | Meaning | Work for calu |
|---|---|---|
| `reaches` | The site uses the target, and the target is the declaration that its author read | Judge the owner again |
| `covered` | The call can run the target, but the author read another declaration | None at the site. The obligation between the two has to hold |
| `unknown` | codalu cannot decide | A model reads the site |
| `ruled_out` | The site cannot run the target. The reason names the rule and can be checked | None |

`covered` and `ruled_out` both mean "no review at this site", for different reasons. A
`ruled_out` call cannot run the target. A `covered` call does run it and relies on a
declaration that still holds. This gives a test: a call that is observed at run time never
has the answer `ruled_out`.

Every site names its kind, its location, its owner and its reason. The owner is the unit
that runs the site. A default value, a decorator expression and a class body run when the
module is loaded. The top-level unit of the module owns them, and the reply also names the
definition they belong to.

### 3.2 Obligations and their verdicts

An obligation says that an implementation has to conform to a declaration, for example
`Circle.draw` to `Shape.draw`. It carries both units, the way it arose (5.3), its
witnesses, and a note whether the declaration has any documentation. Many sites cite the
same obligation. calu judges it once for each pair of contents.

calu answers two questions about an obligation, in this order.

```
   obligation:  Circle.draw conforms to Shape.draw
          |
          v
   Does Circle.draw keep what Shape.draw promises?
          |
          +-- no ---> finding at Circle.draw
          |           (for a declaration of a dependency or of the language,
          |            only a change of the code settles it)
          | yes
          v
   Does that promise cover the behaviour that changed?
          |
          +-- yes --> the covered sites need no review
          |
          +-- no ---> the declaration leaves this behaviour open:
                      review the selectors (3.3)
```

The second question exists because some declarations promise little. `Callable` promises
a call signature and nothing about effects. A method `Task.run` that is documented as "run
this task" leaves the task to the subclass. An implementation can keep such a promise and
still do something that no caller through the declaration expects.

An obligation without a verdict discharges nothing. calu keeps it pending.

Version 3 had three exclusive verdicts: conforms, violates, open. The review pointed out
that an open declaration still has promises that the implementation must keep. The two
questions above say that.

### 3.3 Selectors

```python
def my_sort(rows: list[str], cmp: Callable[[str, str], int]) -> list[str]:
    """Sort the rows with `cmp`."""
    ...
    cmp(a, b)

def report(rows: list[str]) -> list[str]:
    """Return the rows sorted by length."""
    return my_sort(rows, ByLength())
```

```
   report  ---- constructs ByLength() and passes it on ----+
                                                           |  handed over
                                                           |  as a Callable
                                                           v
   my_sort ---- cmp(a, b) ---------------------------> ByLength.__call__
                                                       (starts to write a file)
```

Suppose `ByLength.__call__` starts to write a file. `my_sort` is still honest: it calls
what it was given. Its call `cmp(a, b)` is `covered` by the obligation that
`ByLength.__call__` conforms to `Callable`. `ByLength.__call__` keeps that promise, and
the promise does not cover the new behaviour. `report` chose `ByLength`. Its documentation
is the one that became wrong, and `report` contains no call of `__call__` that a search
could find.

A selector is a place where a value that is known to be a `C` is handed to code that sees
a wider type. For an obligation of `C.m` codalu returns three kinds of selector, each as a
site with the answer `reaches` and the kind `select`:

- the hand-overs that are the witnesses of the obligation,
- the units that construct a `C`, or a subclass that inherits `m`,
- the units that pass, return or store a name declared as `C`.

codalu returns selectors when calu asks for them, which calu does after it answered the
second question with no. codalu also returns them unasked when the declaration has no
documentation at all, because such a declaration cannot cover any behaviour. Whether a
documented promise covers a behaviour is a question of meaning, and calu answers it.

### 3.4 Gaps and limits

A gap says that codalu could not examine something it normally examines. Examples are a
file that does not parse, a declaration that it could not find, and a search that exceeded
its budget. A gap names the paths or the relationship and the cause.

- An empty list of sites together with a gap is an incomplete answer.
- If the process does not reply, the client reports one gap for the whole request.

A limit is something codalu never examines at the current stage. Section 11 lists the
limits. Each reply names the limits that can affect its result, so that calu can assess
one reply without a second request. Version 3 reported limits only through `stats`; the
review asked for this change.

## 4. A batch, step by step

### 4.1 Views

A view is an immutable set of paths with their contents, plus the settings that name
resolution needs. A refresh of the checkout makes a view. A view with some files replaced,
added or removed makes another view without a write to disk. calu uses that to ask before
an edit happens. Views share the facts of the files that they have in common.

calu supplies two views. The new view is the state under review. The old view is the
state against which the affected code was last judged.

```
   content of a file      A ----------------> B ----------------> C
   calu's state           judged              review pending      now

   old view = A                                                   new view = C
```

If the review of B never finished, a comparison of B with C would miss what changed from
A to B. calu knows what it judged, so calu supplies the old contents of the changed files.
Without an old view, codalu cannot find uses that depended on the earlier state, and calu
reviews a wider scope.

### 4.2 The steps

```
     calu                                                    codalu
      |                                                         |
      |--- 1. changes(old, new) ------------------------------> |
      | <------ changed units with the parts of their contracts,|
      |         changed bindings, obligations that appeared     |
      |         or disappeared                                  |
      |                                                         |
      |    2. calu judges which contracts changed in meaning    |
      |                                                         |
      |--- 3. impact(old, new, targets) ----------------------> |
      | <------ sites with answers, obligations, gaps, limits --|
      |                                                         |
      |    4. calu reviews owners, judges obligations,          |
      |       reads unknown sites                               |
      |                                                         |
      |    A reviewed unit's own contract changed in meaning?   |
      |    Then it is a target of the next batch.               |
```

**Step 1, `changes`.** codalu compares the facts of the files that differ between the two
views. It returns the units that were added, removed or changed, with the parts of their
contracts in both views. The parts are the signature, the documentation, the decorators,
the base classes, and the code that runs when the module is loaded.

The same reply lists changed bindings. A binding changed if a name in an edited file now
leads to another definition although no definition changed. codalu reports three kinds.

| Kind | Example | Effect |
|---|---|---|
| Re-export | `from .local import save` became `from .remote import save` | Every user of `facade.save` now uses another function |
| Base class | `class Report(LocalWriter)` became `class Report(RemoteWriter)` | `Report.write` is another method now |
| Declared type that is a protocol now, or was one before | `def finish(x: Any)` became `def finish(x: Closeable)` | Unchanged calls `finish(pool)` now bind `Pool.close` to `Closeable.close` |

Each changed binding comes with the old and the new declaration, so that calu can compare
their contracts.

**Step 2.** calu decides which contracts changed in meaning (R41). This includes the
contract behind a changed binding.

**Step 3, `impact`.** For the targets that calu names, codalu returns sites, obligations,
gaps and limits. codalu resolves the candidates in both views. A site counts if it uses
the target in the old view or in the new one, and a site is ruled out only if a reason
excludes it in both. The search covers the old and the new names, so a renamed method
keeps the callers that still use its old name. Version 3 searched only the new text; the
review asked for both views.

The reply also lists the obligations that calu has to judge again. An obligation is listed
if the target is its implementation. An obligation is also listed if the target is its
declaration; these are the target's overrides and the implementations that are handed over
as it.

**Step 4.** calu does the work. A batch covers one level of use (R41): calu asks again
only for a unit whose own contract changed in meaning. Before calu accepts a result, it
checks that the new view is still the current state.

## 5. How a site is decided

```
   every place in the checkout where the word "draw" occurs
        |
        |   syntax: comments, prose, plain strings, other definitions   -> not a site
        v
   places where code uses a name or a member "draw"
        |
        |   names (5.1): scopes, imports and aliases lead elsewhere      -> ruled_out
        v
   member uses  e.draw                 sites without the name (5.4)
        |                                      |
        |   receivers (5.2): the declared type of e
        v                                      v
   +-------------+-------------+-------------+-------------+
   |   reaches   |   covered   |   unknown   |  ruled_out  |
   +-------------+-------------+-------------+-------------+
     review the    one             a model      nothing; the
     owner         obligation      reads it     reason is kept
```

The search is complete at the top: it starts from every occurrence of the word. Each step
below removes candidates and has to give a reason. A step that cannot decide leaves the
candidate as `unknown`.

### 5.1 Names

The name alone decides a call of a function, a construction and a reference.

| The name at the site | Answer |
|---|---|
| leads to the target through scopes, imports, renames, re-exports, or an alias that is assigned once at module or class level (`publish = save`) | `reaches` |
| leads to another definition: a local name, another import | `ruled_out` |
| has two possible bindings, comes through a wildcard import that cannot be listed, or is rebound at run time | `unknown` |

The search uses every name under which a file can see the target.

| Kind of site | When it counts |
|---|---|
| Call, construction, reference, decoration | Always. A reference is `callback = save` or an argument `key=by_length`. codalu does not follow the value; the unit that picked the function is reviewed |
| Import | Only when the target is the top-level code of the imported module. An import of a function or a class is a binding, and the uses of the imported name are the sites |
| Annotation that names a class | Never |

### 5.2 Receivers

The site is a use of a member: `e.m` as a call, a read, a write or a delete. The target is
`C.m`. `T` is the declared type of `e`; section 5.6 says where it comes from. Each
language adapter supplies three relations.

| Relation | Meaning |
|---|---|
| `runs(K, m)` | The definition that member `m` selects on class `K`, by the lookup order of the language. A catch-all hook such as `__getattr__` or an index signature is not a definition of `m`. A class with such a hook is called dynamic |
| `holds(T)` | The classes that a value declared as `T` can be: `T` and its subclasses in the project. For a protocol or an interface: the classes that inherit from it and the classes that are handed over as it |
| `lacks(K, m)` | True if no value declared as `K` can run any `m`. This holds if `K` is the null type or a primitive, if `K` is final and has no `m`, or if all members of `K` are known, no class in `holds(K)` defines `m`, and none of them is dynamic |

The table decides one member `K` of the declared type. The first row that fits gives the
answer.

| # | Condition | Answer |
|---|---|---|
| 1 | `K` is `Any`, missing, not resolved, or a dependency type whose declaration codalu could not read | `unknown` |
| 2 | `runs(K, m)` is `C.m` | `reaches` |
| 3 | `runs(K, m)` is another definition `D.m`, and no class in `holds(K)` runs `C.m` | `ruled_out` |
| 4 | `runs(K, m)` is another definition `D.m`, and a class in `holds(K)` runs `C.m` | `covered` by the obligation that `C.m` conforms to `D.m` |
| 5 | `K` has no `m`, and a class in `holds(K)` runs `C.m` | `reaches`, because no declaration stands between the site and the target |
| 6 | `K` has no `m`, and `lacks(K, m)` | `ruled_out` |
| 7 | `K` has no `m`, and `K` is dynamic or has members that are not known | `unknown` |

A union takes the strongest answer of its members in the order `reaches`, `unknown`,
`covered`, `ruled_out`, and it keeps the obligations of all members. A type variable takes
the answer of its bound. Without a bound it is `unknown`.

The table needs three additions.

- **Evidence of the concrete class turns `covered` into `reaches`.** The owner shows that
  the receiver is a `C` if it assigns a construction to the name (`x: Shape = Circle()`),
  checks the class (`isinstance(x, Circle)`, `instanceof`, a class pattern), or casts. The
  author then relies on what `Circle.draw` promises and not only on `Shape.draw`. A check
  that codalu cannot read gives `unknown`.
- **`holds` of a protocol is known only as far as the hand-overs are.** If a value of
  unknown type is handed over as the protocol, and `C` has the member names of the
  protocol, the answer is `unknown` and not `ruled_out`.
- **`super().m()` in a method of `A`** reaches the next definition in the lookup order of
  `A`. If a project class inherits from `A` and from another class that defines `m`, the
  answer for that other definition is `unknown`.

Section 2 shows the rows in the example. The following cases show the rows that section 2
does not have.

| Receiver is declared as | Target | Row | Answer |
|---|---|---|---|
| A dependency class `Base` that does not declare `export` | `MyModel.export`, with `class MyModel(Base)` | 5 | `reaches` |
| `None` | any | 6 | `ruled_out` |
| A dependency type that codalu could not read | any | 1 | `unknown`, with a gap |

### 5.3 How obligations arise

| How | When | Witness |
|---|---|---|
| Inheritance | A class runs `I.m` for the member `m`, and a class later in its lookup order declares `m` as `D.m`. `D` can be a class of the project, a class of a dependency (R35), or a protocol named as a base | The class definition |
| Hand-over (R36) | A value with the declared type `T` goes where a protocol or interface `P` is declared: an argument, an assignment, a field, a return value, an element of a standard container | The place of the hand-over |
| Convention (R31, R44) | `m` is a special method whose contract the language defines | The adapter's table |

- **Multiple inheritance.** A class `X(Circle, Other)` binds `Circle.draw` to `Other.draw`,
  because an `X` can be used as an `Other`.
- **A hand-over binds subclasses too.** For each member `m` of `P`, the hand-over binds
  the method of `T` and the method of every subclass of `T` to `P.m`. The documentation of
  `BasePool.close` can promise less than `Closeable.close` requires. A `SubPool.close`
  that conforms to `BasePool.close` therefore proves nothing about `Closeable`.
- **Member names alone bind nothing.** A class that merely has the member names of a
  protocol is not bound (R36).
- **An obligation by hand-over lasts while a witness exists.** `changes` reports the
  obligations that appear and disappear between two views.
- **A value of unknown type that is handed over as `P`** is recorded as an unresolved
  hand-over under `P`. It makes sites `unknown`, as 5.2 says. `Any` therefore costs work
  and hides nothing (R25).
- **Constructors are not bound by inheritance.** A subclass may take other arguments than
  its base. A call of a class value, `cls(...)` or `factory()` with
  `factory: type[Shape]`, gives `reaches` for the constructor of `Shape` and `unknown` for
  the constructors of its subclasses.

### 5.4 Uses without the name

Some code runs a method without naming it. The text search cannot find these sites by the
method's name, so the adapter finds them by their form.

| Case | Rule |
|---|---|
| Special methods where the class decides the contract (R44): `__call__`, `__enter__` and `__exit__` with their async forms, attribute hooks, `__await__`, constructors | The adapter has a table from each method to the forms that invoke it. For `__call__` the form is a call whose callee is a value. The search matches the form, and 5.2 decides by the type of the operand |
| Special methods under a convention of the language (R44): equality, hashing, ordering, text forms, truth, length, copying, destruction, item access, iteration, `in`, arithmetic | codalu reports the obligation by convention and no sites. calu's checkers judge the method |
| Accessors | A getter, a setter and a deleter are three targets. A read of `order.total` is a site of the getter. An assignment is a site of the setter |
| Overloads | The overload signatures and the body form one group. An argument count rules a call out only if no count that the call can have fits any signature. A call with `*args`, `**kwargs` or a spread is never ruled out this way |

### 5.5 Text and configuration

| Text | Answer |
|---|---|
| The full qualified name of a project unit in a string literal or a configuration file: `shapes.Circle.draw`, `shapes.cli:main`, a target of `mock.patch` | `reaches` |
| A short name in a position that looks a name up: `getattr(x, "draw")`, or the value of a registry key in a configuration format that the adapter knows | `unknown` |
| A word in prose, a comment, documentation or any other string | Not a site (R32) |

The adapter for Hydra and OmegaConf returns for a `_target_` the file, the key path, the
unit, the sibling keys as argument names, and the interpolations that it could not
resolve. The owner of such a site is the file and the key path.

### 5.6 Where declared types come from

codalu computes an upper bound of the types a name can have. It does not follow control
flow (R10). A local name has the union of the types of all its assignments, and an
assignment of unknown type adds `unknown` to that union.

The first version for Python reads these sources.

| # | Source | Example |
|---|---|---|
| 1 | Annotations of parameters, returns, variables and fields | `def f(s: Shape)` |
| 2 | `self` and `cls` | |
| 3 | Assignments to `self.attr` in the methods of a class, as the union over the class | `self.shape = shape` |
| 4 | A construction, and a copy of another name | `c = Circle()`, `d = c` |
| 5 | The declared return type of a project function or method, also along a chain; the type of a property; the result of `await` | `self.scene.active().draw()` |
| 6 | `with f() as x`, `except E as e`, a loop or a subscript over a standard container, the unpacking of a declared tuple | `for s in shapes:` |

- **Decorators.** A call of a decorated function keeps the declared return type in three
  cases: the decorator is in the adapter's table of decorators that keep the signature,
  the decorator's own declaration shows that it returns what it was given, or the
  project's settings list it. In every other case the result is `unknown`.
- **Claims.** An annotation or a cast on a value of unknown type is a claim (R33). codalu
  uses the claim and marks every answer that rests on it with the claim's location. calu
  judges a claim when it is written, and calu decides what an unjudged claim is worth.
- **Left for later.** The first version gives `unknown` for type arguments of the
  project's own generic classes, for callback parameters whose type comes from the
  context, and for the computed types of TypeScript. Section 9 says what may settle them.

## 6. Dependencies

### 6.1 From the first version

- **A dependency type alone rules out nothing.** codalu reads the declaration of a
  dependency type when the project inherits from it, declares a receiver with it, or hands
  a value over as it. codalu reads the member names, the base classes, the signatures and
  the documentation. For a dependency function that receives a value of a project type,
  codalu reads the parameter types, because one of them may be a protocol.
- **codalu reads files and runs nothing.** It reads source and stub files below the search
  roots that calu passes. It starts no interpreter and no build. A declaration that it
  cannot find gives `unknown` and a gap.
- **A table of idioms** (R39) names dependency functions that call a member on their
  receiver or on an argument.

  | Function | Calls |
  |---|---|
  | `torch.nn.Module.__call__` | `forward` on its receiver |
  | `threading.Thread.start` | `run` on its receiver |
  | `contextlib.closing` | `close` on its argument |

  An entry names the function, the position, the member and the versions it holds for. The
  project's settings can add entries. A project call of such a function is a site. Section
  5.2 decides it by the receiver or the argument: `model(x)` with `model: Model` gives
  `reaches` for `Model.forward`.
- **A missing entry rules out nothing.** It is a limit (section 11).

### 6.2 Later: package scan, traces, store

The package scan, the traces and the persistent store are requirements (R39, R40, R43)
and come in stage 4. The reviews found three defects in their first design. The later
design has to avoid them.

| Defect in the first design | Rule for the later design |
|---|---|
| The name set of a package included the names of the packages it depends on. Such a set contains every everyday name and narrows nothing | The scan keeps the names that each package uses itself. It supports one exclusion: no installed package uses the name at all |
| A scan that found nothing could override a known call | A table entry or a trace that shows a call always wins |
| Stored data was keyed by package name and version, and observations were shared by all projects | Stored scan data is keyed by the content of the package's files and the version of the scanner. Observations from traces stay with the project that made them. A model's "does not call" for one call site is never a rule for other arguments, versions or projects |

A trace only adds facts and never rules anything out. A trace also misses two kinds of
call: a callback that an event loop starts has no project frame above it, and a call
across processes is not connected.

## 7. The index

```
   per file -- immutable facts, shared by their key:
               content hash, language, parser mode, extractor version

      +--------------+   +--------------+   +--------------+   +--------------+
      | facts a.py   |   | facts b.py   |   | facts c.py   |   | facts c.py   |
      |              |   |              |   | old content  |   | new content  |
      +--------------+   +--------------+   +--------------+   +--------------+
              \                 |                  |                  /
               \                |                  |                 /
   per view -- five small tables; two views share everything but the changed files

      old view: a, b, c(old)                    new view: a, b, c(new)
      word -> files    name -> definition    type -> subtypes
      module -> importers    member name -> types that declare it

                                     |
                                     v
   per batch -- computed on demand, remembered for the batch, then dropped

      where an import leads        runs and holds
      types of receivers           witnesses of hand-overs
```

**Facts per file.** An adapter turns one file into immutable facts. The facts are the
definitions with their spans and contract parts, the scopes, the imports and aliases, the
assignments, the type expressions, the sites with a short form of their receiver and
arguments, and the words of the file for the text search. The key is the content hash, the
language, the parser mode and the version of the extractor. Views share the facts of a
file with the same key, and so do worktrees. codalu keeps neither syntax trees nor source
text.

**Tables per view.** A view has five tables: word to files, qualified name to definition,
type to direct subtypes, module to importers, and member name to the types that declare
it. The tables of two views share structure, because the views differ only by the facts of
the changed files.

**Per batch.** Everything else is computed for one batch and remembered until the batch
ends: where an import leads, `runs` and `holds`, the types of receivers, and the witnesses
of hand-overs. codalu finds a hand-over from the member name. It takes the protocols that
declare the member, then the parameters, fields and returns that are declared with those
protocols, then the calls of those functions. codalu keeps no table for this until a
measurement shows the need. A search that exceeds its budget returns what it has and a
gap.

**Scope.** calu passes the scope as two sets: the files that codalu may read to resolve
names, and the files that are subject to judgement. A file that is excluded from judgement
can still resolve an import. codalu does not derive the scope from `.gitignore`. A search
never leaves the checkout.

**Freshness.** codalu refreshes once per batch, not once per target. It lists the files in
scope and compares size, modification time, change time and inode with the last view. It
hashes every file that differs. It also hashes every file that was modified within two
seconds of the last scan, because a rewrite of equal size within one clock tick shows no
difference. calu can ask for a comparison of all contents, for example before it accepts a
commit in the mode `enforce`. A hash over the paths, the content hashes and the settings
identifies a view.

**A file that does not parse.** codalu searches the current text of the file for the words
of the query. It returns the hits as `unknown` sites that the file owns, together with a
gap. Names that other files resolve through this file become `unknown`. The facts of the
last content that parsed serve as an outline for a person and justify no answer. This
matters for TypeScript: its parser often returns no tree for a file with a syntax error
(`DESIGN.md`, section 5.7).

## 8. Process and protocol

The decisions of R45 hold.

| Decision | Content |
|---|---|
| Language | Rust |
| Process | A process of its own. It runs as the user of the session and serves that user's checkouts |
| Parsers | Ruff's parser for Python, oxc for TypeScript and JavaScript, a YAML parser that keeps positions |
| Licence | MIT; no library under an Affero licence |

codalu writes no file. calu stores what has to be stored. The protocol is JSON-RPC 2.0
with one message per line, and the message types in Rust generate its schema.

| Request | Result |
|---|---|
| `open`, `view`, `release` | A checkout with its scope and search roots. A view from the disk, or from another view with replaced contents |
| `changes(old, new)` | Changed units with their contract parts, changed bindings, obligations that appeared or disappeared |
| `impact(old, new, targets)` | Sites, obligations, gaps and limits for one level; selectors on request |
| `unit`, `outline`, `types` | The contract parts and the location of a unit; the units of a file; the types and their hierarchy |
| `bindings` | The obligations of a unit, or those that a file establishes |
| `callees` | The definitions that the sites inside a unit lead to, with their contract parts (point 4 of section 13) |
| `lint`, `stats` | Diagnostics; counts by answer and by cause, timings, all limits in force |

A location is a path relative to the checkout, a content hash and a byte range. A unit in
a view is identified by its path, its qualified name, its kind, and a discriminator for
overloads and accessors. A renamed unit appears as one removed unit and one added unit. A
lost view, a timeout and a cancelled request are errors. None of them is ever an empty
result.

## 9. Type tool, linter, languages

**Type tool.** The Python path of stage 1 works without a type tool. After the
measurement of stage 2, codalu may ask a tool with full type inference for the type of
single expressions at `unknown` sites. The tool's answer goes through the rules of section
5 like any declared type. codalu uses the tool only if the tool reads the same contents as
the view. A missing or late answer leaves the site `unknown`. codalu never uses a tool's
list of references.

**Linter** (R20, R21, R27, R34). The linter reports what the `unknown` answers already
say. It names the missing declaration at its origin, and only where the member name is the
name of a project unit. It also reports claims and values from dynamic lookups. The
linter requires annotations on the inputs and outputs of functions; where a project
already runs a checker for that, the checker's findings serve. Fixes come after stage 2.
codalu checks a fix against a view that has the fix applied, and codalu never applies a
fix.

**Languages** (R18, R30). Python comes first, TypeScript second. The test cases of stage
1 include a TypeScript case with a structural interface, so that the reply format meets a
second language early. Rust and then Kotlin are evaluated on native tools before codalu
gets any inference for them.

## 10. Tests and measures

**Cases with two or more versions.** A case is a small project in an old and a new state,
with the expected work: the units to review, the obligations, the allowed `ruled_out`
answers and the gaps. Each case runs four ways: after a build from nothing, after an
incremental update, through a view with replaced contents, and after a restart. The four
replies have to be equal. Every defect that is found later becomes a case.

| Case | Expected |
|---|---|
| The explainer's `upload_key` changes and `sync` does not | `sync` is reviewed, also when `sync` is in a function that nobody calls |
| An override conforms, then violates its base | The callers through the base are `covered` by one obligation. The violation is a finding at the override. No such call is `ruled_out` |
| A comparator object gains an effect | `report` is found although `my_sort` stays honest |
| A subclass overrides a member of a class that is handed over as a protocol | The subclass is bound to the protocol. With one of two witnesses removed the obligation stays |
| A value of type `Any` is handed over as a protocol | `unknown` work, although the hand-over names no class |
| A union with `None`; a check for the concrete class; a dependency type without the member | Only the impossible members are ruled out. The checked branch is `reaches` |
| A re-export, a base class or a parameter type changes | The changed binding is reported and leads to code in unchanged files |
| A getter changes; a default value gains an effect; the constructor behind a Hydra target changes | The read; the top-level unit of the module; the configuration entry |
| A half-written file adds the only use; the process dies | A gap, and no empty answer |
| A file goes from A to B to C while a review is pending | The comparison is A against C |
| The target changes, and in the same batch a re-export stops leading to it | The unchanged users of the re-export are reported, because they used the target in the old view |

**Traces.** A tracer records the calls between units while the tests of a real project
run. For each recorded call codalu has to give `reaches`, `covered` with its obligation,
`unknown`, or a gap. A `ruled_out` answer fails the test, and so does a missing site. The
comparison runs before any fact from that trace enters codalu. Traces say nothing about
code that did not run, so the cases above stay necessary.

**Robustness.** No input makes an adapter crash or hang. A panic in one file marks that
file as unparsed.

**Performance.** The targets are those of R42. A run reports the time for the refresh, the
extraction, the resolution and the transport, and the peak memory.

**The cost for calu.** A run reports per changed contract: the units to review, the
obligations, the `unknown` sites by cause, and the gaps. The share of `unknown` among text
hits (R42) is one of these numbers. It does not stand alone, because a use that the index
misses does not appear in it.

## 11. Limits

codalu never examines the following at the current stage. `stats` reports all limits, and
each reply names those that can affect its result (3.4).

- Names that are computed at run time, generated members, and code that `eval` runs (R26).
- Code inside macros where no expansion is available (R29).
- Callers outside the checkout.
- Until stage 4: a dependency function that calls a member on a value it was given, is not
  in the table of idioms, and declares no protocol for that parameter.
- A wrong claim that calu accepted (R33).

## 12. Stages

| Stage | Content | Decision it prepares |
|---|---|---|
| 0. Measure first | A set of real changes from calu's history with the expected reviews, and the cases of section 10. A prototype of the facts, of the name rules (5.1) and of the first type sources (5.6) on the same changes. The prototype reports what each rule settles and what it misses | Which type sources are worth their code |
| 1. Python, tracking | The path from two views to calu's work: `changes`, `impact`, the four answers, obligations, selectors, text and Hydra, declarations of dependencies, the table of idioms, gaps. calu runs it in the mode `track` next to its broad search | Whether codalu finds the same work with fewer judgements |
| 2. Validate | The comparison with the broad search on real sessions. The type tool on the causes of `unknown` that cost most. The linter's diagnostics | Whether the type tool pays. Which scope enforcement may rely on |
| 3. TypeScript | The second adapter, measured on structural hand-overs, callbacks, accessors and half-written files | Whether hand-overs need a table of their own |
| 4. Dependencies and fixes | The package scan, traces as a source of facts, the persistent store, the linter's fixes. The measured misses give the order | |
| 5. Rust, then Kotlin | Native tools behind an adapter | |

calu switches a mode of enforcement to codalu for a scope only after the cases and the
trace comparison show no unexplained miss in that scope.

## 13. For the owner to confirm

1. **Selectors (3.2, 3.3).** The conformance rule as agreed (R38) does not find `report`
   in the example of 3.3. This design adds the second question about an obligation and the
   review of the places that chose the implementation.
2. **The order of work (section 12).** The linter's fixes, the package scan, the traces
   and the store are requirements (R21, R39, R40, R43). This design places them after the
   Python path and drops none of them.
3. **The type tool (section 9).** It stays optional and comes after a measurement. Neon's
   second design wanted it as a fixed second layer in place of the linter.
4. **`callees` (section 8).** Both reviews ask that codalu also reports the definitions
   that a unit uses, with their contracts. The honesty check of an edited unit needs them,
   and the index has them. R1 names only the search for users, so this widens the scope.
5. **Constructors (5.3).** A subclass's constructor is not bound to the constructor of its
   base.
6. **Views (4.1).** calu has to supply the contents that the affected code was last judged
   against, and calu has to pass the scope and the search roots.

## Appendix A. Where this design comes from

The owner had two models review the first design independently (`DESIGN_REVIEW.md`,
`CODEX_REVIEW.md`). Each then read the other's review and wrote a second design
(`NEON_DESIGN_V2.md`, `CODEX_DESIGN_V2.md`). Version 3 reconciled the two. Its overall
approach follows Codex's design, and its rules, tables and names follow Neon's design
where they are more exact.

| Topic | Taken from | Reason |
|---|---|---|
| Separate questions: can the site use the target, what work follows, was everything searched | Codex | The conformance rule and a complete search become compatible |
| One answer per site with four values | Neon | One field is simpler to consume than evidence and actions on two axes |
| calu decides whether a promise covers a behaviour; codalu has no classifier | Codex | Meaning stays with calu (R7) |
| Old and new views; the old view is the last judged state | Codex | An index of the current state alone cannot find a relationship that disappeared |
| The table for receivers, the order for unions, the list of type sources | Neon | They can be implemented and tested as written |
| The Python path works without a language server | Codex | A language server in the main path costs start time and memory and is a second source of truth |
| The linter, the package scan and tracing stay and get stages | Codex | They are decisions of the owner |
| No table for hand-overs until a measurement asks for one | Codex | Simplicity |
| The request list and the reply with gaps | Neon | They are concrete |

The following was left out.

| Left out | From | Why |
|---|---|---|
| A language server as a fixed second layer, with a threshold of sites that triggers it | Neon | Start time, memory and a second view of the contents. The share of sites that the first layer is said to settle is not measured |
| Building the linter, the scan and the traces only if later evidence asks for them | Neon | They are the owner's requirements. This design gives each a stage |
| A table from protocols to hand-overs, a cap on fan-out, a fingerprint of a unit's assumptions, a request for unchecked claims | Neon | No measurement asks for them yet. Claims are part of `lint` |
| Evidence and four kinds of action on two axes for each site | Codex | One answer with four values and a list of obligations say the same |
| A manifest of contents that calu validates against | Codex | The hash that identifies a view serves the same check |

The reviews showed seven rules of the first design to be wrong. This design has none of
them.

| Rule of the first design | What was wrong |
|---|---|
| The name set of a package includes the names of the packages it depends on | Such a set contains every everyday name and narrows nothing (6.2) |
| A call through a base class is `ruled out` | The call runs the override |
| A receiver with a dependency type that codalu never read is ruled out | A project subclass can add the member |
| A union with `None` | It came out as `unknown`, because `None` has no definition of the member |
| A short name in any string is an `unknown` site | It floods the answer with prose |
| The facts of the last content that parsed answer for a broken file | They hide a use that the broken edit added |
| A hand-over binds only the method of the declared type | A subclass can conform to the base method and still break the protocol |

## Appendix B. The review of version 3

Codex reviewed version 3 and recommended to approve it and to start stage 0. The review
agrees with all six points of section 13. It asked for three corrections, and this version
applies them.

| Correction | Where | What changed |
|---|---|---|
| Search both views and combine their candidates | 4.2, step 3 | A site counts if it uses the target in either view. A site is ruled out only if a reason excludes it in both |
| An open declaration still requires conformance | 3.2 | calu answers two questions in order: does the implementation keep the promise, and does the promise cover the changed behaviour. Version 3 had three exclusive verdicts |
| Report the limits that apply in each reply | 3.4, 11 | Each reply names the limits that can affect its result. `stats` still lists all of them |

Claude agrees with the three corrections. Apart from them, this version changes the
wording and the order of version 3 and adds diagrams. It changes no rule.
