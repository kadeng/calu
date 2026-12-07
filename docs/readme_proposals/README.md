# README proposals

This folder holds seventeen variants of a new `README.md` for Calu. Each variant is a
complete README. The variants state the same facts. They differ in what comes first, in
their length, and in how much they explain or argue.

## The variants

| # | File | How it opens | Lines | How much it explains | Does it argue for Calu? |
|---|---|---|---|---|---|
| 1 | [01-minimal.md](01-minimal.md) | It opens with a short description and the install command. | 90 | It explains little. | It lists what Calu catches in one paragraph. |
| 2 | [02-reference-card.md](02-reference-card.md) | It opens with tables that say what stays, what Calu adds and what Calu costs. | 160 | It explains little. | It has one table of problems. |
| 3 | [03-one-session-walkthrough.md](03-one-session-walkthrough.md) | It follows a session through four situations that other safeguards struggle with. | 260 | It explains by example. | The examples make the argument. |
| 4 | [04-objections-faq.md](04-objections-faq.md) | It answers a sceptic's questions, such as "why is it not a plugin?". | 235 | It explains much. | It argues by answering. |
| 5 | [05-collapsible.md](05-collapsible.md) | It opens with a short summary and folds everything else. | 370 | It explains much, on demand. | The argument is folded. |
| 6 | [06-three-entrances.md](06-three-entrances.md) | It opens with a table that sends three kinds of reader to three places. | 165 | It explains a medium amount and links out often. | It has one table of problems. |
| 7 | [07-failure-modes-first.md](07-failure-modes-first.md) | It opens with a table of failures of coding agents and Calu's answer to each. | 185 | It explains a medium amount. | The table makes the argument. |
| 8 | [08-honesty-first.md](08-honesty-first.md) | It opens with code honesty and an example of dishonest code in a call chain. | 275 | It explains code honesty in depth. | It argues through that case. |
| 9 | [09-checkers-first.md](09-checkers-first.md) | It opens with checker rules and what the checkers catch. | 265 | It explains the checkers in depth. | The examples make the argument. |
| 10 | [10-architecture-first.md](10-architecture-first.md) | It opens with the processes, the decision as pseudocode and the trust boundaries. | 275 | It explains the design in depth. | It does not argue. |
| 11 | [11-trust-and-limits-first.md](11-trust-and-limits-first.md) | It opens with what the installer puts on the machine and where the protection ends. | 205 | It explains a medium amount. | It does not argue. |
| 12 | [12-comparison-first.md](12-comparison-first.md) | It compares Calu with auto mode, hooks, sandboxes, pull request review and tests. | 180 | It explains a medium amount. | The comparisons make the argument. |
| 13 | [13-screenshots-first.md](13-screenshots-first.md) | It shows the VSCode extension in pictures with a short text for each. | 150 | It explains little. | The pictures make the argument. |
| 14 | [14-long-complete.md](14-long-complete.md) | It opens with a table of contents and covers every topic, with the full quickstart. | 605 | It explains everything. | It has a full section on what Calu catches. |
| 15 | [15-tutorial-first.md](15-tutorial-first.md) | It leads through numbered steps from the install to a rule of your own. | 245 | It explains by doing. | It does not argue. |
| 16 | [16-balanced.md](16-balanced.md) | It opens with a screenshot and a diagram, shows what Calu catches, and folds the objections. | 315 | It explains a medium amount. | The examples make the argument, and the objections are folded. |
| 17 | [17-short-top-folded-long.md](17-short-top-folded-long.md) | It opens with seven key features and the install steps. Everything else is folded, including the walkthrough of variant 3 and the content of variant 14. | 580 | It explains everything, on demand. | The folded walkthrough makes the argument. |

Variants 5, 16 and 17 use collapsible sections. Variant 7 uses them for its examples.
Variant 17 was built last, from the owner's preferences among the first sixteen.

## Which reader each variant serves

| Reader | Variants that serve this reader best |
|---|---|
| The reader knows Calu and wants to install it. | 1, 2, 15 |
| The reader does not know Calu and has two minutes. | 3, 5, 13, 16 |
| The reader thinks "another agent harness, this should have been a plugin". | 4, 12, 7 |
| The reader does not want to give up what they have. | 4, 2, 16 |
| The reader asks whether Calu is safe and can be trusted. | 11, 10 |
| The reader wants to understand checkers. | 9, 3 |
| The reader wants to understand code honesty. | 8, 14 |
| The reader runs several agents and wants herd management and ARC. | 10, 12, 14, 16 |
| The reader reads everything. | 14 |

## What all variants share

- The first paragraph says what Calu is.
- Every variant has a section with the heading "Quickstart", because `DOCUMENTATION.md`
  links to `README.md#quickstart`. Variants 14 and 15 carry the setup answers. The other
  variants link to [Installation](../../DOCUMENTATION.md#installation).
- Every variant names the four problems that other safeguards struggle with. A function
  deep in the call chain hides what it does behind a harmless command. A doc comment
  contains slop. An upload to the project's own bucket is safe while a web search with
  customer data is not. A small wrong turn gets expensive when later steps build on it.
- Every variant says that checkers add your rules on top of auto mode, that a rule can
  tighten auto mode or allow a specific thing, and that a rule can be temporary.
- Every variant names the ways to take part while the agents work: the pause, `/btw`,
  "Ask Claude About This", comments on lines, and messages to a subagent.
- Every variant names the features for the review of a session. Calu can write a session
  log with every message of the user into the project, and it can record the user's own
  edits separately from the agent's edits. A reviewer can then check the user's messages
  for missing requirements, such as a privacy guarantee.
- Every variant names the features for several sessions: sessions that continue with no
  client attached, the list of all sessions, the Android app, and ARC with its rules.
- Every variant states the costs and limits: a model call for each checked step, a key for
  the checkers, Linux and WSL2 only, alpha status, and that Calu is not a sandbox.
- No variant gives figures for cost or delay, because the documentation has none.

## How the variants are written

- Every sentence has its subject first, and no sentence starts with a number word.
- Bullets and table cells that describe something are full sentences. Names, values and
  headings stay as labels.
- Bold marks a term inside a sentence. It does not stand in front of a sentence as a
  label.

## What to do before a variant becomes the README

- Remove the prefix `../../` from the links. Every link to a file of the repository starts
  with it, so that the proposals render in this folder.
- Check the cover name. Variants 10, 11 and 14 name the decoy folder, and they write the
  name with the character reference that `tests/unit/test_disguise.py` requires. That test
  also requires the root README to contain the name in this form. Any other variant needs
  that paragraph added.
- Decide about the example transcripts. The remark about a docstring sentence is taken
  from the screenshot `docs/assets/calu_slop_correction.jpg`. The other transcripts and
  the call-chain diagram are invented illustrations, and each variant says so. A real
  transcript would be stronger.
- Decide about the test triggers. Variant 15 does not quote the trigger texts. The edit
  checker of the session that wrote these files refused them, because its own instructions
  still carry the triggers. The variant links to the documentation's list.
- Decide about the DeepSeek sentence. Variant 14 keeps the observation about DeepSeek V4
  from the present README. It has no source.
- Move sections between variants if you like. The problem tables of 2 and 12, the failure
  table of 7 and the diagram of several sessions in 10 fit into most other variants.
