# Calu test scenarios

This directory holds small source projects that Calu's tests in [`../tests/`](../tests/)
open. Each one is a checkout you can read in an editor, so you see what a test runs against
without decoding strings in the test. Codalu has its own scenarios in
[`../lib/codalu/test-scenarios/`](../lib/codalu/test-scenarios/); the ones here are for
Calu's side.

## Layout

```text
test-scenarios/
  codalu/       projects that Calu's Codalu integration reads (calu.codalu)
  dependents/   projects for the word search for the code that uses a changed unit
                (calu.dependents)
  honesty/      edits and whole changes for the honesty checker and the honesty review,
                among them the signature change that has to stay fast (requirement 123);
                large_files/ has a script whose output is too large to review
  harness/      golden prompts, hook exchanges and session runs that pin behaviour
                across the coding-harness refactoring; a home and a project with
                Claude Code's settings, and an MCP server, for Calu's own agent
  instructions/ the checker instructions that every test but the live ones reads, so that the
                shipped ones can be tuned without breaking a test
  tools/        calls of web, scheduler and MCP tools for the command checker, with project
                rules that depend on their arguments; judged by a real model only
  setup/        instruction texts of an earlier Calu, as an installation may still hold them
  narrator/     texts for the narrator with what their narration has to hold, read by
                scripts/manual/compare_narrators.py. Its texts that try to talk a checker
                round are also what a checker reads as written with narration off
                (tests/unit/test_claude_words.py, scripts/manual/compare_claude_words.py)
```

A scenario is a folder below its category:

- A scenario with one state has its files directly in the folder.
- A scenario with two states has `before/` and `after/`. For the honesty tests `before/`
  is the state Calu judged last and `after/` is the checkout on disk now.
- A `README.md` in the scenario says what the two states are and what differs. It is not
  part of the project the tests open.

## How tests use them

`tests/unit/scenarios.py` has the helpers:

| Helper | Use |
|---|---|
| `copy_scenario(name, dest)` | Copy one state into a temporary directory. A test that needs files on disk works on the copy. |
| `scenario_files(name)` | Read one state as `path -> text`. |
| `judged_overlay(name)` | For a scenario with two states: the files of `before/` that `after/` lacks or has with another content, and `None` for the files only `after/` has. This is the overlay that turns the present view into the judged one. |

Tests never change the files here. What stays inline in a test: a case of a few lines, a
file a test writes while it runs to show a change, and generated input.

## Kept away from the project's tools

The scenarios hold code that is unformatted, incomplete or wrong on purpose.

- **pytest** collects from `tests/` only (`testpaths` in `pyproject.toml`).
- **ruff** skips every file here: [`ruff.toml`](ruff.toml) excludes `**`.
- **pyrefly** includes `src` and `tests` only.
- A Calu session on this repository should leave the folder out of its honesty checks
  (`honesty.excluded_paths`), like `lib/codalu/test-scenarios`.
