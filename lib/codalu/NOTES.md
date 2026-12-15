# codalu: notes

Working notes of the planning sessions, newest part last. The design is in `DESIGN.md`; a
statement moves there once it is clear whether the owner required it or Claude derived it.
These notes do not use the numbers of `DESIGN.md`, because the numbers change when the
document is reordered.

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

### What Claude added

- A site is removed only with a proof. Every doubt and every error gives `unknown`, and
  every answer carries its reason.
- A search for the identifier misses special methods such as `__call__`, import aliases
  and computed names.
- "Unrelated type" needs a closed world because of multiple inheritance.
- Protocol conformance is decided by member names only, which is safe, and from the code
  before and after the change.
- With unions decided member by member, the owner's example of a hard case needs no
  inference.
- If the changed method still conforms to a supertype's contract, the callers through that
  supertype need no new judgement. The owner stated only the opposite case.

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

### What Claude added in this part

- The proofs of the explain-away layer are only as true as the declared types. Python and
  TypeScript let a value pass through `Any` into an annotated variable unchecked.
- One rule decides every receiver: the set of classes a declared type can hold, and the
  definition that a call on each of them runs. Each adapter supplies both.
- With project types only, a receiver that comes from a call into a dependency is
  `unknown`, and so is a receiver with a dependency type that might be structural.
- A site has a kind (call, construct, reference, override, decorate, import, type use,
  name in text, mention).
- A unit named in text is one mechanism for Hydra files, entry points, `mock.patch`
  strings and settings modules. Hydra's sibling keys are the arguments of the target.
- The stored state is facts per file. Everything across files is computed per query, never
  for the whole program.
- A type oracle may sit between the explain-away layer and the model: one question to a
  tool with full inference, only for the sites that stayed unknown. It is the same
  question that produces a linter fix.
- The linter should suggest only where the called name is the name of a project unit, and
  should name the missing declaration at its origin.
- A table of the cases where a fix by static inference or by a logger at run time fails.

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

The owner did not answer three questions: the conformance shortcut, the comparison of
contracts as text, and the numbers for "fast".

### What Claude added in this part

- The owner's answer on `Any` covers a receiver of type `Any`. Claude's objection was
  about another case: a value that comes out of `Any` into an annotated variable, where a
  wrong annotation hides a site. Claude now records this as an accepted limit of the
  heuristic and asks the owner to confirm.
- The linter should prefer a form that is checked at run time (`assert isinstance`) to an
  unchecked cast.
- Special methods fall into two groups: the class decides what `__call__` or `__enter__`
  does, the language decides what `__hash__` does. codalu finds sites for the first group
  only.
- Native tools: rust-analyzer, Eclipse JDT and Roslyn exist and resolve calls statically;
  rust-analyzer works after macro expansion. They report references to one definition, so
  codalu still adds the overridden declarations. They need the build, and resolving the
  build runs project code. Claude knows no mature tool for Kotlin outside IntelliJ.
- Dependencies can be read at three levels: nothing; the kind and ancestors of the types
  the project names; also the return types of the functions the project calls.

## 2026-12-15, part 4: wrong annotations and dependencies

### What the owner said

- A wrong annotation is dishonest code. calu's edit check or (local) honesty check must
  catch it when that annotation is written.
- A value returned by a dependency: yes, this is a case where the linter should recommend
  an annotation, if some object in the project has a `close` method.
- A third-party method that calls a method on a passed object is a hard case. The owner
  asked for a recommendation on how to treat it efficiently.

### What Claude added in this part

- The linter can report the annotations and casts whose value has an unknown type. These
  are the declarations that calu's check cannot verify from the code.
- An annotation with a dependency type helps only if codalu knows that the type is a class
  and not a protocol. Claude now proposes to read the kind and the ancestors of dependency
  types in the first version.
- The recommendation for a dependency that calls a method on a given object: the site is
  the hand-over in the project's code. A scan of the attribute names that each package
  uses rules out most targets. For the rest, the calls into the packages that use the name
  are sites if an argument's type can hold the target's class. The judgement "does this
  dependency function call this method on its argument" is remembered per function and
  version, not per site.
- A method that overrides a declaration of a dependency needs no sites. It has to conform
  to that declaration, and calu judges this at the method, as for `__hash__`.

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

### What Claude added in this part

- A binding is a method, the declaration it has to conform to, and how the binding came
  about: by inheritance, by hand-over, or by convention.
- A hand-over binds the declared type of the value that is passed. Subclasses follow by
  inheritance. codalu needs the declared parameter types of the dependency functions that
  receive a project object, and nothing else of their signatures.
- codalu answers two questions: the bindings of a unit, with the text of each mandatory
  contract, and the bindings that a file establishes.
- A binding takes the place of sites: who knows the object only through the declaration
  needs no new judgement while the method conforms.
- Two cases stay with the earlier recommendation (name scan, hand-over sites, remembered
  judgement): a dependency parameter without a type, and a unit that knows the concrete
  class, as in `model(x)` for `Model.forward`.
- A binding by hand-over has a second way out: stop passing the object as that protocol.
- Proposal: the same rule inside the project. An override has to conform to what it
  overrides. A change of `Circle.draw` then never reaches the callers through `Shape`.
  This would replace the owner's requirement about supertypes and protocols.

## 2026-12-15, part 6: the conformance rule is agreed

### What the owner said

- Agreed to the proposal that an override has to conform to what it overrides, also inside
  the project. For overrides this is clear.
- For protocols it is harder to enforce, since the class does not guarantee conformance.
  If the class is used as that protocol or duck type, it binds.
- The fallback for dependencies and the questions that are still open are to be discussed
  one by one, each with its context again.

### What follows from it (Claude)

- The rule for a receiver needs only the declaration that the site sees. A receiver that
  is declared as a supertype, a protocol or a dependency type is ruled out. The set of
  classes a type can hold is needed only for bindings and for the fallback.
- codalu no longer has to tell a dependency class from a dependency protocol in order to
  rule a site out. What it reads from dependencies serves the bindings: member names of
  the types the project inherits from or hands objects over as, and the parameter types of
  the dependency functions that receive a project object.
- The list of classes that match a protocol can come later, as the owner had said.

## 2026-12-15, part 7: the fallback for dependencies

Claude gave the context again: a dependency with an untyped parameter that calls a method
on the object, and a unit that knows the concrete class and reaches the method through the
dependency (`model(x)`). The options were the scan with remembered judgements, leaving
both cases out as limits, or a hand-written table of idioms. Claude recommended to leave
them out.

The owner decided for both the scan and the table. A package such as torch may call
something through a native callback or deep inside another package, and this is most
likely for common libraries such as PyTorch and pandas.

Claude added: a package counts as using a name if a package it depends on uses it. The
remembered judgements and the table's entries have the same form, so one table can hold
both; calu would store the judged ones.

## 2026-12-15, part 8: call tracing

Claude had put the next open question, the comparison of contracts as text, with its
context. The owner first added an idea and then said that it still referred to the
previous point, the fallback for dependencies. The question about the comparison is still
open.

### What the owner said

- Cases can be generated automatically through call tracing.
- The owner is pretty sure that instrumentation at run time over the unit tests gets quite
  far, close to perfect coverage, also for Python to native to Python stack traces and for
  RPC scenarios.

### What Claude added

- A trace only adds: it proves that a dependency function reaches a method and never that
  one does not. It turns `unknown` into `reaches` and never rules out, so a missing trace
  hides nothing.
- The fact about the dependency is kept, not the place in the project, which goes stale.
  The table then has three sources: shipped, traced and judged.
- The instrumentation rides on the test runs that happen anyway.
- The same instrumentation sees what a computed name reached and is the logger of types at
  run time for the linter's fixes.
- The limits are untested paths, mocked dependencies, threads started by native code, and
  RPC across processes.

## 2026-12-15, part 9: what starts a query

Claude restated the question whether codalu should compare the contract parts of a unit
between two contents of a file.

The owner answered that calu already works this way. The change of the contract, judged by
the language model as a change of meaning that ignores wording, is what triggers the
search for the blast radius. The search is limited to one level: if the contract changes
and the contracts of all immediate users remain unaltered, the blast radius stops.

Claude withdrew the proposal as a feature of its own. codalu supplies the parts of a
unit's contract for a given content; the judgement stays with calu.

Size of this repository as an anchor for the targets (2026-12-15): 489 Python files with
247,000 lines, 125 TypeScript files with 40,000 lines, 185 Kotlin files with 42,000 lines.
Its virtual environment has 9,700 Python files in 1.1 GB.

## 2026-12-15, part 10: targets and persistence

Claude proposed targets for time, memory and the share of sites that stay unknown, with
calu's repository as the anchor. The owner agreed to all of them.

The owner added: the expensive scans of third-party libraries, which can be huge, can at
least be persisted. Claude confirmed that codalu reads two things from dependencies: the
attribute names that each package uses, and on demand the declarations that bindings need.
Both are stored under the package's name and version, in one store for all projects of a
machine. The index of the project stays in memory.

## 2026-12-15, part 11: special methods

Claude put the last open point: which special methods get sites by their syntactic form
and which are bound by a convention of the language. Claude recommended the convention
for the group in between (item access, iteration, `in`, arithmetic operators).

The owner agreed. calu will in any case not allow surprising implementations of these, and
language models that know the project's conventions judge this. A honesty checker that is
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

Claude checked the machine: no Rust toolchain is installed. calu is GPL-2.0-only, requires
Python 3.14 and builds with `uv_build`.

Claude looked these facts up on the web on 2026-12-15:

- Ruff's parser crates are not published as a library; crates.io has old or vendored
  copies. A vendored copy named `littrs-ruff-python-parser` exists.
- `oxc_resolver` is on crates.io and handles `paths`, `extends` and project references of
  `tsconfig.json`.
- GitHub archived `github/stack-graphs` on 2025-09-09.
- Pyrefly reached 1.0 in May 2026. `pyrefly infer` (earlier `autotype`) writes draft
  annotations; its makers recommend a review of every change.
- ty is below 1.0. One source says that Astral was acquired by OpenAI.
- JetBrains' Kotlin language server reached alpha in 2026.

The proposal is `DESIGN.md` section 5, items T1 to T17, with six decisions for the owner.

## 2026-12-15, part 13: the owner's technology decisions

- Agreed as recommended: Rust; a process of its own; a Rust parser per language, with
  tree-sitter maybe for future ones.
- The licence of codalu is MIT.
- Claude is not to limit itself much regarding the licences of the libraries used. The
  owner will likely put calu under a more permissive licence soon.
- Libraries under the AGPL or an Affero licence are not used.

The owner did not answer two points: where the Rust toolchain is installed, and whether an
experiment confirms the parser and index choices against the targets before the build.

Claude added: it asks before it adds a library under the GPL or LGPL, because such a
library puts conditions on the distribution of an MIT binary.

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

### What was done

- The existing toolchain is Rust 1.98.1 in the containers `calu-uitest` and
  `calu-uitest-3`. The host had none. Claude installed 1.98.1 for the user with rustup,
  without `sudo` and without a change to the shell profile; cargo is `~/.cargo/bin/cargo`.
  `rust-toolchain.toml` pins the version. `docker/dev.Dockerfile` installs the same
  version; that image has not been built since the change.
- A correction of part 12: Ruff's parser crates are on crates.io, version 0.0.24 of
  2026-12-10. The web search had said that they are not published.
- The Cargo workspace exists with `codalu-python`, `codalu-typescript` and `codalu-cli`.
  The command `codalu parse-check` parses every file below a path.
- The results are in `DESIGN.md` section 5.7. In short: both parsers read all of calu and
  all installed packages without a problem, parsing is far inside the time and memory
  targets, and the comparison with CPython's parser on 64,488 code strings of its test
  suite found no valid Python that Ruff's parser refuses.
- The finding that matters most for realistic use: oxc often returns no tree for a
  TypeScript file with a syntax error, where Ruff's parser recovers. codalu has to keep
  the facts of the last content of a TypeScript file that parsed.
- Realistic edge cases are tests in `crates/*/tests/realistic.rs`.

### What did not work

- The download of the TypeScript 6 package from npm, to use the compiler's own parser as
  the reference, was refused by the permission system of the session. The comparison for
  TypeScript uses the errors that the compiler's test suite records.
- The output of the rustup installer ended with lines that look like the output of a
  compiler's build script. Claude found no cause. The installer script is the published
  one, and the installation changed only `~/.cargo` and `~/.rustup`.
- Claude changed `DESIGN.md` and `NOTES.md` with scripts during the planning parts. The
  owner's rule in `agent/records/notes/working-here.md` asks for the edit tools. Claude
  read that file only at the start of this part and has used the edit tools since.

## 2026-12-15, part 15: two reviews and the third design

### What the owner said

- The owner asked other frontier models for reviews of the concept. Each first wrote a
  review on its own: `DESIGN_REVIEW.md` and `CODEX_REVIEW.md`. Then each read the other's
  review and wrote a second design: `NEON_DESIGN_V2.md` and `CODEX_DESIGN_V2.md`.
- Claude is to read all four, say which of the two designs it prefers and why, which is
  better in the overall approach and which in the details, and write a reconciled
  `DESIGN_V3.md`.
- Performance and simplicity are both design goals. Simplicity is a secondary goal besides
  everything discussed so far.

### What Claude found

- The reviews are right about the defects they name in the first design. Claude checked
  each passage. The main ones: a call through a base class was `ruled out` although it
  runs the override; a union with `None` came out `unknown`; a receiver with a dependency
  type that was never read was ruled out; an obligation by hand-over was passed to
  subclasses through the base method; short names in any string were `unknown` sites; the
  facts of the last content that parsed were to answer for a broken TypeScript file; the
  name scan of a package included the packages it depends on.
- The reviews also found a hole in the agreed conformance rule: an object that is called
  through `Callable` or through a method documented only as "run this task". The unit that
  chose the implementation is the one to review.
- Claude prefers the approach of `CODEX_DESIGN_V2.md`: it separates whether a site can use
  the target, what work follows, and whether everything was searched; it leaves every
  question of meaning with calu; it keeps the owner's requirements and stages them; and it
  measures before it adds precision. `NEON_DESIGN_V2.md` is better in the details: its
  table for receivers, its single answer with four values, its list of type sources and
  its request list can be implemented as written. Its approach puts a language server
  into the main path and makes the linter, the package scan and the traces depend on
  later evidence, which are the owner's requirements. `DESIGN_REVIEW.md` and
  `NEON_DESIGN_V2.md` refer to calu's present implementation, which the clean-room rule
  excludes; the third design does not.
- `DESIGN_V3.md` is the result. Its section 13 lists six points for the owner to confirm,
  and its section 14 what it leaves out of both second designs for simplicity.

## 2026-12-15, part 16: the fourth version, for reading

### What the owner said

- Claude was to find the rules against AI slop language and mannered speech that the edit
  checker gets, and to cite them. They are in `src/calu/defaults/checkers/edit.md`, lines
  7 to 15. The instructions in force are in the owner's database, which Claude did not
  read.
- With these rules in mind, Claude is to rewrite `DESIGN_V3.md` into a `DESIGN_V4.md` that
  is easy for the owner, a senior software engineer, to read and review. ASCII diagrams
  may explain complex concepts where that makes sense, and the text stays next to each
  diagram.

### What Claude did

- `DESIGN_V3.md` had gained a section 15 since Claude wrote it: a review verdict by Codex.
  It recommends to approve version 3 and to start stage 0, agrees with the six points for
  the owner, and asks for three corrections: search both views and combine their
  candidates; an open declaration still requires conformance; report the limits that apply
  in each reply.
- `DESIGN_V4.md` has the content of version 3 in another order: a summary with the six
  points for the owner, an example from start to end, then the design. The comparison of
  the second designs moved to an appendix. It has eight diagrams.
- Claude applied the three corrections, because it agrees with each, and listed them in
  appendix B. The owner did not ask for this. Apart from them, version 4 changes no rule.

## 2026-12-15, final design

The owner chose Neon's fourth draft as the base and accepted the corrections and
the six decisions in `DESIGN_FINAL.md` §12. Use that file for implementation.
`DESIGN.md` still holds the requirements (§2) and the parser measurements (§5.7).

The owner pointed out that a comparator named `ByLength` shouldn't upload data
even if its documentation says it does. Calu's default honesty rules now count
the class name as part of the operation's name. The example in §4.4 uses
`RemoteLoggingComparator` so the change affects the caller's honesty even
when the comparator itself is honest.

## Open

Start with stage 0 in `DESIGN_FINAL.md` §11. We haven't measured the index yet.
