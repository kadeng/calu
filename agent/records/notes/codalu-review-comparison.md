# Codalu review of 85597cc1

Codex, 16 December 2026. Both reviewers saw the same archive of
`lib/codalu`, the first review and the diff since `ac1cc110`. Both got
the protocol decision and two known problems with `ChangeQueue[str]`
and `Console.__call__`. Neither ran the code. I checked the cases below
with a release build of the reviewed commit, using small temporary
projects. Later fixes are tracked in [Codalu's TODO](../../../lib/codalu/TODO.md).

## Verdict

I'd use [Claude Fable 5.2, xhigh](codalu-fable-review-2.md) to decide
the order of work. Its best example shows how an apparently successful
repair could leave a broken agreement in place. It also found a common
false exclusion that [Gemini 4 Neon](codalu-neon-review-2.md) missed.
Neon gave us the better set of regression cases, especially for Rust,
PyO3 and Python functions wrapped by other objects. Its claims about
complete losses and the likely speedup need more qualification.

Both understood why seeing a `draw` method on a class doesn't commit it
to every protocol with a `draw` method. Both recommended a limited Python
comparison and opposed enforcement. The work they propose mostly fits the
design. I'd keep all three requested adapters under test while prioritizing
Python. Fable's suggestion to remove type hints would also remove a planned
experiment. Neon's full-suite and latency targets make sense before relying
on the results. We can already run offline comparisons to discover misses.

## The disappearing obligation

I indexed this as `m.py`, queried `m.Circle.draw`, then deleted the last
line in an overlay and compared the two views.

```python
from dataclasses import dataclass
from typing import Protocol

class Drawable(Protocol):
    def draw(self) -> None: ...

class Circle:
    def draw(self) -> None: pass

@dataclass
class Frame:
    item: Drawable

def show(d: Drawable): d.draw()
def render(f: Frame): f.item.draw()
def main(): render(Frame(Circle()))
show(Circle())
```

The old answer had one obligation with **one** witness. The new answer
removed it. Both calls to `draw` became `unknown` with `review: false`,
with no gap or review owner. The generated constructor still accepts a
circle as a drawable. If a reviewer had previously found the implementation
incompatible, dropping the finding on the strength of this diff would
be a mistake. That consequence is hypothetical. Calu hasn't switched its
enforcement to Codalu.

Both reviewers traced the same problem to the tests. The old assertion
accepted any `unknown`, including one that initiated no work. The trace
comparator also accepted an unrelated match on the same line.

## Checks against the reviewed binary

| Source | Case | Observed result |
| --- | --- | --- |
| Both | `emit = show` inside a function, then `emit(Circle())`. Also `s.run(Circle())` with untyped `s` and a project `Screen.run(d: Drawable)`. | No review owner, obligation or gap. The second case needs investigation at the call, since we don't know that `s` is a screen. |
| Both | Explicit typed hand-over, annotated default, or `list[Drawable].append(Circle())` | The obligation survives. Passing an untyped argument to a known first slot yields a reviewable input. |
| Fable | `self.mail = None`, then `job.mail = Mailer()` elsewhere. Also a global and a nonlocal initialized to `None`. | The later `.send()` was falsely excluded in all three. A fallback `Encoder = None` also hid construction after a successful import. |
| Fable | `yield Circle()` in an `Iterator[Drawable]`, `partial(show, Circle())`, `pool.submit(show, Circle())`, nested Hydra targets | No binding or review. The YAML case needs evidence connecting the targets, beyond finding their names. |
| Fable | `map(Point, rows)`, `field(default_factory=Point)`, `partial(Point, 5)`, imported generic alias | No constructor site. A local generic alias in Neon's example did produce a reviewable `unknown`. |
| Fable | Rust `impl Render for &Circle` containing `helper()`, blanket `impl<T> Render for T` | No call or gap for `helper`. A call on a concrete circle was excluded for the trait declaration in the blanket case. |
| Neon | Non-first protocol parameter supplied by `*args`, accumulating an untyped list, or `xs: list[Drawable]` followed by `xs += [Circle()]` | No binding or review. A separate `dict.update` case retained a reviewable input for the empty dictionary, which didn't identify the inserted value. |
| Neon | `@Cached` wrapping a function, metaclass dispatch, `map(log, xs)`, and `self.cls()` | The actual invoking owner disappeared. The wrapper bodies could still produce rows, so checking only for a nonempty result misses the failure. |
| Neon | A `dict` subclass replaces `get`. A conditional second override is called through its base. | False exclusions in both. The duplicate override retained a base obligation. The direct receiver case that Fable marked fixed does work. |
| Neon | Tighten a bound method parameter, or put the only untyped input outside the judgement scope. | The first creates an obligation but loses the edited callee for attribution. The second can leave no review task. Respect judgement scope and expose incomplete evidence to the consumer. |
| Neon | `<X as B>::run(x)` with two traits defining `run` | The query excluded `B.run`. Both implementations also acquired obligations to both traits. With the implementations in separate files both were excluded and a gap was present. |
| Both, especially Neon | PyO3 class renamed in one file and `#[new]` in another, `model(x)`, Hydra `_target_` | The class lookup found the Python construction. The Rust constructor lookup missed it. The callable and YAML examples also lost their respective uses. |
| Both | TypeScript `@/lib/store` path mapping with `save as persist` | The import survived as `unknown` but the call to `persist` was missing. Neon's structural type alias and field cases retained a reviewable call, without an obligation. |

Neither review establishes that an external class, an imported callable
or a decorated method can always be excluded. A package can forward an
argument. A matching name in a package doesn't establish a transfer either.
For Rust, `Config::default()` produced only a convention check. That
matches the present tests. We still need to decide which explicit calls
should also be visible when a trait leaves application behavior open.

## Measurements

I opened `src` and `tests` of Calu `6b385ef3`, using `src` as an import
root, with the reviewed release binary. No dependency roots or package
scans were supplied. These are single runs on Linux, including the client
round trip for each query.

| Target | Elapsed | Review owners |
| --- | ---: | ---: |
| `calu.machine.calu_processes` | 1 ms | 4 |
| `calu.credentials.CredentialStore.save` | 10 ms | 113 |
| `calu.dirty_files.Texts.get` | 174 ms | 518 |
| `calu.bus.Bus.__init__` | 200 ms | 318 |
| `calu.run.Console.__call__` | 9,359 ms | 4,284 |

The initial build took 600 ms and reported six structural lookup budget
gaps. A blank-line overlay took 1 ms despite those gaps. Changing a body
took 433 ms and a parameter edit took 415 ms. The distinction matters
when interpreting both reviews. A gap already present during linking can
prevent reuse. Lookup gaps created later don't necessarily do so.

A separate replay with the generic constructor fix used the 36 eligible
Calu edits starting at `6b385ef3` and only Python files under `src` and
`tests`. It selected one surviving function or method per commit, preferring
changed signatures or docs (34 of 36). New versions yielded 1,054 word
hits in about 705 enclosing units, compared with 568 owners for Codalu.
Those are sums across queries. 259 word positions lacked an overlapping
site and 131 had only exclusions. Each view had four structural lookup
budget gaps. The queries returned no obligations. The sample cannot tell
us how often we miss a binding or how many model calls we'd save.

| Stage | Median | p95 |
| --- | ---: | ---: |
| Cold build | 413 ms | 471 ms |
| Overlay | 324 ms | 485 ms |
| Disk refresh | 308 ms | 383 ms |
| Changes | 74 ms | 94 ms |
| Two-view impact, including transport | 1.85 ms | 339 ms |

The replay includes multi-file changes. Use the separate one-file probe
before comparing updates with R42. The sample excludes deleted definitions,
many binding-only edits and the worst functor query. Keep those as explicit
cases. See the [handover](../../../lib/codalu/TODO.md) for commands.
