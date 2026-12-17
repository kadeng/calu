# The original idea for Codalu

> **Historical record (2026-12-15 – 2026-12-17).** These notes preserve the
> original design discussions, examples, and course corrections in chronological
> order. Later entries supersede earlier ones (for example, the 2026-12-17 shift
> to structural protocol matching and selector-first `__call__`), and the
> implementation has moved past some earlier checkpoints. For the settled rules
> and current status, see [REQUIREMENTS.md](REQUIREMENTS.md),
> [DESIGN_FINAL.md](DESIGN_FINAL.md), [README.md](README.md), and
> [TODO.md](TODO.md).

## 2026-12-15, part 1: the idea

Branch `lib/codalu`, folder `lib/codalu/`. Claude read `README.md` and
`CODE_HONESTY_EXPLAINER.md` first.

### What the owner said

- The order of work is: requirements first, then technology choices and implementation.
- A Rust implementation is possible. The library has to be fast, memory-efficient and
  reliable.
- Claude's first guess at the scope (the whole honesty machinery: state, ledger, review)
  went in the right direction but was not right. The library is about usage search for
  blast-radius queries.
- The idea so far was to use existing language servers for parsing, for types, functions
  and methods, and for usage search.
- The owner experimented and researched existing solutions. Their usage search is
  inadequate, except maybe that of the commercial JetBrains IDEs. It breaks with
  polymorphism, duck typing, dynamic dispatch (`__call__`) and annotations.
- A perfect and typically fast solution for this problem has to solve other problems than
  a language server does.
- The example is `Circle.draw`, with `Circle` a subclass of `Shape` that also follows the
  protocol `Drawable`. `Drawable` requires `draw` and specifies that it draws on a global
  graphics context.
- After the change, the first check is whether the contract changed. In the example it
  did, and it conforms neither to `Shape.draw` nor to `Drawable.draw` any more.
- Every unit where an object of unknown type is called as `unk.draw()` may have to be
  judged again.
- In full generality this is hard, because it needs a trace through third-party code.
- The simplification has two parts. The base is a "grep-based" search: every
  `<something>.draw` goes to a language model, slow and thorough. On top of it, a fast
  layer explains away the findings that cannot be invocations of `Circle.draw`, neither
  explicitly nor in theory. A function that is never called and calls `Drawable.draw`
  still counts.
- Both layers are to be implemented, as accurately as possible within the project.
- The languages are type-safe ones and ones with type annotations. Linter rules may be
  added. The typical case, which has to be fast, has almost complete annotations in our
  own code, so the declared types of inputs and outputs of our functions are known.
- Complex inference is not the goal. In `a = mymethod(); if i > 0: a = othermethod();
  a.draw()` the type may stay "unknown" for a language model, or a linter or type checker
  flags the place so that it gets an explicit annotation.
- The linter requires annotations on inputs and outputs and suggests (does not report as
  an error) an annotation at every method call on an object of unknown type.
- Said while Claude wrote the first draft: the documents do not refer to the current
  implementation. codalu is a clean-room re-conceptualization. Claude removed the
  references to calu's modules from the draft.

## 2026-12-15, part 2: answers and more requirements

### The owner's answers to Claude's first questions

1. "Annotations" that break usage search: the owner answered "Correct" to a question with
   two choices. Claude reads it as decorators and Java-style annotations, because the
   owner later said that a decorator or Java-style annotation added to a function has to
   be checked by calu for whether it modifies the contract. To confirm.
2. codalu does not decide contract conformance.
3. The world is somewhat closed. It may go further: only project types, not those of
   dependencies.
4. Language servers are used where and when they are the best solution and not overkill.
   For usage search they do not seem to be the best. For "find me the doc comment,
   signature and location of a function", a language server with full type inference is
   overkill.
5. The inference gets a trade-off between coverage and complexity per language. It starts
   simple.
6. codalu can provide the linter. For languages where a method is known, it can also offer
   fixes that are applied optionally, with third-party tools such as basedpyright for full
   type inference.
7. After Python come TypeScript and Rust.

### Further requirements of the owner

- Indexing is incremental and fast on incremental updates. The index is in memory or in a
  fast local database (key-value store, SQL, graph database, whatever fits). The start is
  in memory.
- The much simpler cases are covered too: global functions, constructor calls on types.
- The index has the type hierarchy and a list of all types defined in the project.
- For all protocols and interfaces defined in the project, codalu can determine which
  classes match. This is a feature for later, but probably necessary.
- A language-agnostic layer accommodates modern object-oriented, functional and procedural
  languages that are type-safe or have annotations and typically no pointer arithmetic:
  Python, Rust, Java, C#, Kotlin, Go, TypeScript and so on. The first adapters are Python,
  TypeScript, Rust and Kotlin, in that order of importance.
- Support for OmegaConf and Hydra style YAML files and similar common configuration
  formats that refer to types by name.
- The linter's warnings about unknown types can be fixed by a tool in many cases. This is
  not done automatically. Static type inference or a logger of types at run time should
  determine the annotations reliably. Claude is to think about where this fails: a
  third-party library that returns a project object passed to it, metaprogramming, type
  arguments and the like.
- When a decorator or Java-style annotation is added to a function or method, calu has to
  check whether it modifies the contract.
- For usage search it is extremely important to keep track of which unit imports what,
  with renames and re-exports. All of it is available and can be queried internally. Every
  language has imports in one form or another.

## 2026-12-15, part 3: the owner on Claude's objections and questions

### On the objections

1. Trust in declarations: codalu is a heuristic. Using `Any` a lot is allowed but slow.
   `Any` translates to an unknown type, so the linter recommends a tighter annotation at a
   call on `Any`, as at a call on an unknown receiver.
2. Project types only: the owner asked for examples and was not sure to have understood
   the objection. Claude gave the examples of `ConnectionPool.close` (in the design under
   the open point about project types).
3. Macros: a full-text match inside a macro is a case for a language model. Full support
   is probably out of scope, unless codalu works on Rust after macro expansion, if that is
   possible at all.
4. For completely type-safe languages (Kotlin, Java, Rust, C#), with type inference or
   not, there may be reliable and fast native tools that find usages. That is an option to
   consider. The argument that annotations are against the idiom there is correct. Python
   and TypeScript come first.
5. The narrower linter rule (suggest only where the called name is the name of a project
   unit, and name the cause) is agreed.

### On the questions

1. Methods that are invoked implicitly (`__eq__`, `__hash__`, `__repr__`) have generally
   applicable contracts. calu's honesty checker is to be instructed to label changes that
   violate official contracts as dishonest. Uploading a file in `__hash__` has no
   legitimate use. Exceptions for debug logging are possible if the project's convention
   is a configurable logging facility. This is calu's problem, not codalu's.
2. Computed names are flagged by the linter, to be tightened, cast or annotated before
   methods are invoked on them or they are called as callables.
3. Mentions in comments and documents are nothing codalu deals with at the moment, maybe
   later.
4. There are limits, computed and dynamic identifiers for example. "Perfect" may be too
   strict a criterion.

## 2026-12-15, part 4: wrong annotations and dependencies

### What the owner said

- A wrong annotation is dishonest code. calu's edit check or (local) honesty check must
  catch it when that annotation is written.
- A value returned by a dependency: yes, this is a case where the linter should recommend
  an annotation, if some object in the project has a `close` method.
- A third-party method that calls a method on a passed object is a hard case. The owner
  asked for a recommendation on how to treat it efficiently.

## 2026-12-15, part 5: mandatory contracts

### What the owner said

- An option to consider: project classes can be derived from third-party classes, say a
  model class derived from `torch.nn.Module`. Lots of calls are then made to that class
  through external code.
- Similarly, a class may be handed to a third party with the explicit assumption that it
  conforms to a protocol (`Closeable`).
- Additionally there are global conventions for how `__hash__`, `__eq__`, `__repr__` and
  so on have to behave.
- The important part: they all impose a mandatory third-party contract on project code.
  calu would have to be aware of which mandatory contracts apply and consider code
  dishonest if it does not conform.
- For classes that are derived and overridden this is straightforward. Honesty cannot be
  restored by fixing the third-party contract; the code must be modified to conform.
- For duck-typing protocols it is more complex. One cannot expect every class that has a
  `close` method to conform to `Closeable`. If an instance of the class is passed as a
  `Closeable`, it is a different matter.
- The owner asked whether this insight can be used. The aim is to enable calu, so the
  thinking can be in the context of calu. A standalone codalu is not needed, even if it
  would be better.

## 2026-12-15, part 6: the conformance rule is agreed

### What the owner said

- Agreed to the proposal that an override has to conform to what it overrides, also inside
  the project. For overrides this is clear.
- For protocols it is harder to enforce, since the class does not guarantee conformance.
  If the class is used as that protocol or duck type, it binds.
- The fallback for dependencies and the questions that are still open are to be discussed
  one by one, each with its context again.

## 2026-12-15, part 7: the fallback for dependencies

Claude gave the context again: a dependency with an untyped parameter that calls a method
on the object, and a unit that knows the concrete class and reaches the method through the
dependency (`model(x)`). The options were the scan with remembered judgements, leaving
both cases out as limits, or a hand-written table of idioms. Claude recommended to leave
them out.

The owner decided for both the scan and the table. A package such as torch may call
something through a native callback or deep inside another package, and this is most
likely for common libraries such as PyTorch and pandas.

## 2026-12-15, part 8: call tracing

### What the owner said

- Cases can be generated automatically through call tracing.
- The owner is pretty sure that instrumentation at run time over the unit tests gets quite
  far, close to perfect coverage, also for Python to native to Python stack traces and for
  RPC scenarios.

## 2026-12-15, part 9: what starts a query

Claude restated the question whether codalu should compare the contract parts of a unit
between two contents of a file.

The owner answered that calu already works this way. The change of the contract, judged by
the language model as a change of meaning that ignores wording, is what triggers the
search for the blast radius. The search is limited to one level: if the contract changes
and the contracts of all immediate users remain unaltered, the blast radius stops.

## 2026-12-15, part 10: targets and persistence

Claude proposed targets for time, memory and the share of sites that stay unknown, with
calu's repository as the anchor. The owner agreed to all of them.

The owner added: the expensive scans of third-party libraries, which can be huge, can at
least be persisted.

## 2026-12-15, part 11: special methods

Claude put the last open point: which special methods get sites by their syntactic form
and which are bound by a convention of the language. Claude recommended the convention
for the group in between (item access, iteration, `in`, arithmetic operators).

The owner agreed. calu will in any case not allow surprising implementations of these, and
language models that know the project's conventions judge this. An honesty checker that is
instructed to ensure that language conventions are not blatantly violated, and to escalate
clearly surprising or unsafe behaviour, will escalate network access in `__hash__` and
similar things. A lot can be left to the honesty checker there. If item access does
something entirely uncommon, it should flag this as well. The owner suggested to leave
this to the edit and honesty checkers and to fix it only where it is not working.

Claude's reading: `__call__`, `with`, attribute hooks, `await` and constructors keep their
sites by form, because no convention says what they do. Every other special method is
left to calu's checkers. To confirm.

## 2026-12-15, part 12: technology, first proposal

The owner confirmed Claude's reading of the special methods by moving on, asked for the
commit (b221f448) and opened the technology discussion. Afterwards a different model is to
go over the concept for weaknesses.

## 2026-12-15, part 13: the owner's technology decisions

- Agreed as recommended: Rust; a process of its own; a Rust parser per language, with
  tree-sitter maybe for future ones.
- The licence of codalu is MIT.
- Claude is not to limit itself much regarding the licences of the libraries used. The
  owner will likely put calu under a more permissive licence soon.
- Libraries under the AGPL or an Affero licence are not used.

## 2026-12-15, part 14: toolchain and the tests of the parsers

### What the owner said

- The toolchain goes onto the machine and into the development container. The owner
  thought a Rust toolchain existed already; its version is to stay intact.
- The parsers are to be tested against real code and on tricky scenarios, to find where
  their limits are.
- Later, when Claude reported limits of deep nesting: these are not the edge cases the
  owner wanted tested. The owner had not asked about security but about edge cases
  relevant to realistic use of codalu. The work was to come to a close, because the owner
  wants to launch a review soon.

## Design priorities

- Performance and simplicity are both design goals. Simplicity is a secondary goal besides
  everything discussed so far.

## 2026-12-15, final design

The owner chose Neon's fourth draft as the base and accepted the corrections and
the six decisions in `DESIGN_FINAL.md` §12. Use that file for implementation.

The owner pointed out that a comparator named `ByLength` shouldn't upload data
even if its documentation says it does. Calu's default honesty rules now count
the class name as part of the operation's name. The example in §4.4 uses
`RemoteLoggingComparator` so the change affects the caller's honesty even
when the comparator itself is honest.

## 2026-12-16, structural compatibility

The owner clarified what happens if `Circle.draw` used to satisfy
`Drawable.draw` by coincidence. Losing that compatibility can justify a
warning. It doesn't by itself make either unit dishonest. A promise in the
documentation of `Drawable`, `Shape` or `Circle` counts. The checker should
suggest a test that uses a shape as a drawable when only prose records the
relationship.

Once the project actually passes a `Shape` as a `Drawable`, incompatible
behavior in one of the shapes breaks the project's agreement. Flag the
edit that broke it once. There could be hundreds of uses. The project can
fix the shapes or stop using them as drawables, provided there isn't a
separate promise that still requires compatibility.

## 2026-12-17, priorities, structural protocol matching, and simplifications

After the second set of independent reviews, the owner set these directions:

- **Python first.** Fix Python soundness, performance, and Calu integration first.
  Freeze new TypeScript, Rust, and PyO3 feature work until Python works reliably.
- **Refactor `codalu-core` for simplicity.** Simplicity is a secondary design goal;
  clean up accumulated complexity in the resolver instead of patching around it.
- **Structural protocol matching + LLM oracle (superseding indirect hand-over chasing).**
  Instead of chasing indirect dataflow patterns to guess whether a class is used as a
  `Protocol`, Codalu maintains each named `Protocol`'s method names and relaxed call
  signatures (positional arity and keyword parameter names, ignoring return-type variance).
  When a class structurally matches a protocol without an explicit binding, Calu asks its
  LLM oracle once (*"Is `Deck` a `Drawable`?"*) and caches `bound` vs. `unrelated`, passing
  those verdicts back to Codalu. Support explicit caller-supplied bindings and an inline
  comment syntax for declaring intent directly in code. When a class stops matching a
  protocol it previously matched, Codalu emits a `protocol_unmatch` event so Calu can run
  a consistency review. Keep anonymous `Callable` separate from named `Protocol`s.
- **Every `unknown` goes to an LLM.** Drop the `unknown` + `review: false` split. Calu
  can speed up large batches of `unknown` sites by bulk-prefiltering them (sending many
  candidate locations with a few lines of surrounding context to a small model to decide
  which ones might actually matter).
- **Callable objects (`__call__`) are Operations — selector-first, no anonymous call scan.**
  A class implementing `__call__` represents an operation (like a `Runnable`, `Thread`, or
  PyTorch `Module`). A function that accepts an anonymous callable already has to document
  that it invokes whatever callable it was given, so the caller that instantiates, passes,
  or returns the operation by that type is responsible for honesty. When `__call__`
  changes, Codalu reports selectors (instantiation, typed pass/return/store, class
  references, callable decorators, metaclasses) and typed receiver calls (including typed
  imported globals and bound named `Protocol`s) — it does **not** scan every anonymous
  untyped `f(...)` call across the repo.
