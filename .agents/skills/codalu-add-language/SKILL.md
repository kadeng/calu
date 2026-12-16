---
name: codalu-add-language
description: Add or extend programming language support in Codalu. Use for parser selection, Rust adapters, module and type resolution, cross-language bindings and tests of which callers a code change affects.
---

# Add a language to Codalu

Start with a caller you expect Codalu to find. Suppose a library exposes
`save` from a different module after an edit. The client still calls
`publish()`, the name it imported `save` under. A parser can report every
declaration correctly and still lose that client.

Work in `lib/codalu`. Read the [adapter guide](../../../lib/codalu/ADDING_A_LANGUAGE.md)
for the worked example, exact integration points, and the test matrix.
Use `DESIGN_FINAL.md` §§3–6 for the resolution rules and §9 for the checks.
When the current code falls short of the design, describe the limit and
write a test that would expose it.

## Choose a starting point

- Look at `crates/codalu-python/src/extract.rs` for decorators, nested scopes,
  dynamic lookup and special methods.
- Look at `crates/codalu-typescript/src/{extract,modules}.rs` for structural
  interfaces, references in value position and imports resolved against an overlay.
- Look at `crates/codalu-rust/src/lib.rs` for separate type and value namespaces,
  trait implementations and names relative to a crate.

Check how the language actually dispatches a call. If a compiler or native
analyzer can answer a hard type question, measure it on a small example before
building inference. Keep the worker read-only. It must be able to inspect a
checkout without running its build, macros, plugins or tests.

Check for common binding libraries in mixed-language projects. They may
deserve a small rule of their own. With PyO3, a Rust `PyModel::new` can
appear in Python as `native.Model()`. Search for the exported name and
its aliases. Compare against independent text hits in the calling
language. Keep a match based on spelling alone `unknown`. See
[the binding example](../../../lib/codalu/ADDING_A_LANGUAGE.md#cross-language-bindings).

## Build one case all the way through

1. Write a two-version project in `tests/test_<language>_projects.py` using
   `scenario.Scenario.compare`. Assert the exact caller and answer in each
   version, including a same-name definition that shouldn't be chosen.
2. Add the adapter crate to the workspace and wire both the parser survey
   in `codalu-cli/src/main.rs` and worker indexing in `codalu-cli/src/service.rs`
   under `crates/`. Check extension and dialect handling in both.
3. Return `codalu_core::Facts` for one decoded file. The worker shares these
   by content and dialect. Resolve imports against the files in the chosen
   view. An overlay may contain a file that has never existed on disk.
4. Inspect `outline`, `changes`, `impact`, `bindings` and `callees` for the same
   edit. Trace a wrong answer back through `View`, the links and the recorded
   sites. A missing use and an incorrect exclusion each need a regression case.
5. Add the language-specific cases from the guide. Exercise ordinary, broken
   and repaired source. A parse failure needs current word hits and a gap.
   A `covered` site needs a matching obligation in that view. Keep uncertain
   dispatch as `unknown` with the reason.

Document every module and callable, including private helpers and tests.
Describe the intent, parameters, return, failures and observable effects.
Run the guide's checks on the new adapter and the existing languages. Compare
independent runtime evidence before supplying any observations to Codalu.

Report what the adapter handles, any unexplained misses or gaps, the tested
scope and measurements. Keep the decision about contract meaning and
enforcement with the caller.
