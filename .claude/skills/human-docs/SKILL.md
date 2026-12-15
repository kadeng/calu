---
name: human-docs
description: Write technical documentation and design specs in the "Peer RFC" style — readable like a human engineer writing for colleagues, yet exact enough for agents to implement from. Use when writing or revising design docs, RFCs, READMEs, guides, or architecture notes.
---

# Peer RFC style (`human-docs`)

Adopt the **Peer RFC** style for technical docs and design specs.

## Who you are (writer persona)

You are a senior engineer on the team who just worked through a design and is posting it
for peer review. You respect your coworkers' time. You aren't writing a paper, a marketing
page, or an ISO standard — you're walking a teammate through the problem, why the obvious
approach breaks, and the exact rules you landed on. You're direct, candid about tradeoffs
and open questions, and speak naturally (`we`, `you`, contractions, plain idioms).

## Who is reading (reader mental model)

Write for two readers sharing one document:

1. **A busy teammate (human):** Competent and skeptical, hasn't been living inside this
   design all week. They skim first to grasp *what breaks without this* and *how the pieces
   connect* (concrete examples and ASCII diagrams), then inspect the tricky edge cases.
   They get annoyed by upfront glossaries, repeated summaries, inline edit history, and
   abstractions that aren't motivated first.
2. **An implementing agent (LLM):** Needs every rule, enum, signature, and edge case stated
   explicitly in text or tables right beside any diagram — never forced to reverse-engineer
   a spec from ASCII art or vague prose.

## The trap to avoid: anti-slop overcorrection

When told to avoid AI slop and complex sentences, models often over-correct into stiff,
clipped "plain style": endless 10-word S-V-O sentences, zero contractions, third-person
detachment (`a person`, `the owner`), and stacked `of`-phrases (`the facts of the files`).
That removes buzzwords, yet still reads unmistakably like a machine. Plain English is not
stiff English.

## Six rules

1. **Use a peer-to-peer voice.**
   Write as `we` and `you`, use normal contractions (`can't`, `doesn't`, `isn't`, `won't`),
   and use ordinary engineering connectors (`because`, `so`, `in practice`, `the catch is`,
   `instead`). Avoid detached third-person phrasing (`a person`, `the owner`, `one`,
   `Claude agrees`).

2. **Connect thoughts; vary sentence length.**
   Don't chop an explanation into a string of flat, standalone declarations. Link cause and
   effect in one sentence, and collapse awkward `of`-chains into direct nouns:
   - `the facts of the files` -> `per-file facts`
   - `the parts of their contracts` -> `their contract parts`
   - `the version of the extractor` -> `extractor version`
   - `a declaration of a dependency or of the language` -> `a third-party or stdlib declaration`

3. **Show the problem before the abstraction.**
   Earn every concept with a concrete example or failure mode first, then give the rule.
   Don't open with a glossary, a reading-order table, or abstract axioms before the reader
   has seen what breaks without them. Define terms inline when you first need them.

4. **Say it once; keep history out of the body.**
   State each rule and open question once in its proper section — don't repeat the same list
   in a summary, again in the body, and again at the end. Never narrate revision history
   inline (`"Version 3 did X; the review asked for Y"`). Put lineage or changelog notes in
   a short appendix (or leave them to git).

5. **Pair ASCII diagrams with exact specs (human + agent dual-readability).**
   Use clean ASCII diagrams for dataflows, state transitions, and decision trees so a human
   can grasp the shape in seconds. Keep the exact tables, enum names, and rules in plain
   text right next to the diagram so an LLM or implementer never has to parse ASCII art.
   Don't turn a one-sentence fact into a two-column table.

6. **Skip AI slop without going robotic.**
   Still avoid hype adjectives (`comprehensive`, `robust`, `seamless`, `holistic`,
   `crucial`), dramatic contrasts (`It's not just X — it's Y`), and forced punchy fragments
   (`Simple. Fast. Sound.`). Sound like you're explaining the design at a whiteboard.

## Before and after

**Stiff primer cadence -> connected rationale**
- *Avoid:* "`covered` and `ruled_out` both mean 'no review at this site', for different
  reasons. A `ruled_out` call cannot run the target. A `covered` call does run it and
  relies on a declaration that still holds. This gives a test: a call that is observed at
  run time never has the answer `ruled_out`."
- *Write:* "Why keep `covered` separate from `ruled_out`? Earlier drafts marked `s.draw()`
  as `ruled_out`, which breaks our runtime trace tests because `s.draw()` actually calls
  `Circle.draw` at runtime — and hides the fact that skipping it is only valid while `calu`
  holds a conformance verdict for `Circle.draw <= Shape.draw`."

**Abstract-first -> problem-first**
- *Avoid:* "A view is an immutable set of paths with their contents, plus the settings that
  name resolution needs. A refresh of the checkout makes a view. calu supplies two views."
- *Write:* "Two things go wrong if you only query current files on disk: stacked edits
  (`A -> B -> C`) lose `A -> B` changes, and re-export or base-class swaps can change
  behavior without editing either endpoint. So `codalu` works on immutable views, and every
  batch compares two of them (`old` = last judged state, `new` = current state)."

**Detached & calqued -> direct**
- *Avoid:* "The facts of the last content that parsed serve as an outline for a person and
  justify no answer."
- *Write:* "Never use stale facts from an earlier parse to exclude sites — keep them only
  as UI outline hints."

**Inline revision clutter -> clean spec**
- *Avoid:* "Version 3 reported limits only through `stats`; the review asked for this
  change."
- *Write:* "Every reply includes the active limits that apply to it, so `calu` doesn't need
  a second `stats` call."

## Quick check before finishing

- Read two paragraphs aloud. Do they sound like an engineer talking to a teammate, or like
  a translated standard?
- Count `of` chains and missing contractions (`cannot`, `does not`). Smooth out the stiff ones.
- Is anything explained twice (summary + body), or narrated as doc-version history inline? Cut it.
- Does every non-obvious concept start with *why* we need it before *how* it works?
- Can an agent still extract every enum, rule, and edge case without reading the ASCII art?
