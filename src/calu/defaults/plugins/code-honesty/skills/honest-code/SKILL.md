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
