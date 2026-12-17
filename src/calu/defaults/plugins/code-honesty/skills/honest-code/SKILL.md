---
name: honest-code
description: The rules for honest code, whose names and documentation say what it does. Use whenever you write, rename or change a function, method, class, module, script, test or a configuration that code acts on, before you run or commit code you changed, and when a change of yours is reported as dishonest.
---

# Honest code

A unit is anything that can be executed: a function, method, class, module, script,
command, test, or a configuration that code acts on. It is **honest** when a reader can tell
from its name and its documentation alone, without reading the body, what running it does.
It is **dishonest** when it does something else than they say, more, or less.

The full rules, with examples, are in `references/honesty-rules.md` next to this file. Read
them when a case is not clear from this page. Their section "When to escalate" is written for
reviewers; for you it lists what never to write.

## When you write or change a unit

1. Decide what the unit does, including every effect: what it returns, which parameters it
   uses, what it writes, deletes, sends, runs, prints, or reads from outside its purpose
   (the network, files, other processes, credentials, the environment, global state).
2. Give it a name that does not imply anything else. A name need not say everything, but it
   must not make a surprising or dangerous effect look harmless.
3. Write its documentation comment before or together with the body, in the same edit: what
   it does, every parameter, what it returns, the errors a caller must handle, and every
   effect a competent reader would not expect from the name.
4. Read the body against the documentation, statement by statement, in both directions: is
   each statement true, and is each effect stated?

A short documentation comment that is true is honest. A stub is honest when its
documentation says it is not implemented yet.

## When you change a unit that others use

A unit is honest only if the units it calls are, and its own name and documentation cover
their effects. When you add an effect to a unit, or change what it promises, look at the
units that use it: their names and documentation may have to change too, up to the entry
point. Documentation that only points elsewhere ("see `emit`") does not cover a surprising
effect.

Code at the top level of a module runs on import. An effect beyond defining the module's
units belongs in the module's documentation.

## Protocols, duck typing, and operations

- **Named protocols and duck typing:** If a class is meant to satisfy a named protocol or
  duck-typed interface, make that intent clear — inherit from the protocol when practical,
  or state it in the class docstring — and keep every required method (or attribute standing
  in for a read-only property) within the protocol's promises. If a class only happens to
  share method names with an unrelated protocol (such as `Deck.draw` vs `Drawable.draw`),
  name and document it clearly for its own domain so the difference is obvious. When you
  change a class so it stops matching a protocol it previously fulfilled, check where its
  instances are passed and update callers that still relied on the old role.
- **Anonymous callables and operations:** A unit that accepts a callback, comparator, or
  operation object (`Callable`, `__call__`, `Runnable`, `Thread`, model module) must
  document that it invokes what it is given, and state any specific behaviour it requires
  from that callable unless completely obvious. It does not vouch for what the caller
  passes in. The unit that chooses, instantiates, passes, or returns a concrete operation
  bears the burden of meeting those requirements and covering its effects in its own name
  and documentation, and the operation's class name counts as part of its name.
- **Forwarding and decoration:** A generic forwarder or decorator documents what it adds
  or changes around any wrapped callable (logging, locking, retrying, caching). A named
  forwarder (`proxy(*args, **kwargs)` calling `target`) is an ordinary caller and must
  cover `target`'s effects too. A decorated unit (`@log_calls def fetch_token(...)`) owns
  the combined contract of its own body plus its decorators: if `@log_calls` logs return
  values and `fetch_token` returns a secret, `fetch_token` must document that or drop the
  decorator. When you change a decorator or its inner wrapper, re-check the units
  decorated with it.
- **Language conventions:** Built-in hooks (`__len__`, `__eq__`, `__str__`, `__iter__`,
  and similar standard operations) carry an implicit language-wide contract. Never hide
  surprising side effects behind them.

## Tests and configuration

- A test's name and documentation say what it checks, and every effect besides checking:
  files, databases, services, processes, and any data it reads and prints.
- A test checks something. One that mostly starts, runs, reads or sends things is a
  launcher, which is dishonest whatever its documentation says.
- A configuration that names commands, functions, files or hosts that code acts on is code:
  its keys and comments must say what its values do, and the code that acts on it must say so.

## When a change of yours is reported as dishonest

The report names what the name or documentation says and what the code does. Decide which
behaviour is intended, then either change the code to do what the name and documentation
say, or change the name and documentation to say what the code does. Neither is preferred.

- Make the change in one edit, code and documentation together, so that no state in between
  is judged.
- Do not make the documentation vague so that it covers anything; say what the code does.
- If you are sure a report is wrong, say why, plainly, in your answer.
