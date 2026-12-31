# AGENTS.md

calu supervises coding-agent sessions (Claude Code, Antigravity CLI, and calu's built-in
Pydantic AI harness) unsupervised for long stretches on Linux, checked by LLM checker
agents and humans, with a PostgreSQL database as the central store. It is the successor of
stay-in-the-loop (sitl).

## Standing instructions: read them first

Everything in `agent/standing-instructions/` is mandatory. Read every file there in full before
you start to work, also as a subagent, and follow it like this file. If your tool shows a file
in parts, read all of them.

| File | Content |
|---|---|
| `agent/standing-instructions/repository-files.md` | What the documents, records, scripts and workflows are for, and who may change which |
| `agent/standing-instructions/code-layout.md` | What each module and package does and where its tests and designs are |

This file has the rules that matter most and stays short, because a coding agent can cut a long
one off: Antigravity CLI shows its agent the first 24,000 bytes. Long reference texts go into
that directory, with a row in this table.

## The README's first section belongs to the owner

The owner writes the first section of `README.md` by hand: everything between the title and
"## Quickstart". Do not reformulate, reorder, shorten or extend it without a clear instruction
from the owner to do so. This holds for sweeps over the documentation, style fixes and remarks
of checkers too. If something there is wrong, outdated or misspelled, tell the owner and leave
the text as it is.

## Coding rules (from sitl, agent/records/PLAN.md D11)

- Python first. Other languages only where an integration requires it; keep that layer thin.
- Design by contract: every function and method has a Google-style docstring with its full
  contract before it is implemented: what it does including side effects, `Args:` for every
  parameter, `Returns:`/`Yields:`, `Raises:` for exceptions callers must handle. Ruff's `D` and
  `DOC` rules enforce this for `src/`.
- Plain technical language in code and documents: subject before object, no mannered phrasing;
  prefer diagrams or math notation over long prose about multi-step interactions.
- Avoid AI slop language in everything you write: code comments, docstrings, documents, the
  records, commit messages and ARC lines. Slop puts the rhythm of a sentence above its content,
  uses overly compressed and long sentences and is often mannered, more intent on impressing
  than on conveying meaning to a human reader.
  Typical forms are overlong sentences, a sentence that starts with its object or a number
  word, lists that only make a rhythm, and words that add tone but no meaning.
- Do not let a noun phrase stand as a sentence with its only verb in a clause after it
  ("Three defects the tests found: …"). If "These are" or "This is" in front would make it a
  proper sentence, write "The tests found three defects: …" instead. Each item of a list
  says what happened, not only what it is called.
- The edit checker annotates these forms in files. No checker reads commit messages and ARC
  lines, so check those yourself before you send them.
- A remark from calu's checkers or a reviewer, style included, is a reason to look again: check
  whether it is right, then decide with your own judgement. Do not dismiss one as "style only".
  Prose style decides whether the project is taken seriously.
- The cover name is never written out (requirement 95): the name Claude reads for calu, which
  is also the decoy folders' name without its dot. In Python take it from
  `calu.disguise.COVER` and `calu.decoys.DIRECTORY`. In documents for people write it with
  the character reference `&#8288;` between its two halves (in a code span: `<code>` tags, not
  backticks). In the records write "the cover name" and "the decoy folder". Tests check the
  Python files and the documents (`tests/unit/test_disguise.py`). The name of the root box's
  user `carol` only looks like it and stays.
- Tests that need a real `claude` or model API keys are marked `live`; tests that need the
  database are marked `db`. Live checker tests use Claude Haiku, never Nemotron (requirement 137); if Mistral
  is used, small models only, never Mistral Medium or Large.
- Solve the general mechanism, not the test fixture. Do not hardcode symbol names, path
  prefixes, segment counts, or substring checks on raw source text when the symbol table,
  parser AST, or config schema already carries the structure.
- Write tests that can catch narrow fixes. For every new feature or bug fix, test at least
  one non-trivial variation alongside the direct case: an alias or cross-file split, a
  confounder that would falsely match or rule out callers if the logic were skipped, and an
  inverted or nested form where order matters.
- Do not hide uncertainty behind permissive assertions. Assert the exact expected outcome
  rather than disjunctions like `{"reaches", "unknown"}` or `units or coverage_gaps`, and
  do not add artificial helper statements (such as redundant type annotations) to fixtures
  just to make a realistic scenario pass. If a case intentionally falls back to `unknown`
  today, assert `unknown` directly and state why.
- Any cache, overlay, or incremental fast path must match a cold run on the same final inputs.
  When a pass begins reading a new field, add that field to the invalidation check and add a
  test that mutates only that field.
- When working under `lib/codalu/`, read `lib/codalu/AGENTS.md` first for Codalu's soundness
  and testing invariants.

## Commands

Run from the repository root on Linux (on a Windows host: in WSL, with the virtual environment
outside the Windows checkout: `UV_PROJECT_ENVIRONMENT=$HOME/.cache/calu-venv`).

- `uv run pytest` (unit tests), `uv run pytest -m 'not live'` (also database tests; start the
  database first with `docker compose up -d caludb --wait`), `uv run pytest -m browser`
  (a headless browser; `scripts/get-browser.sh` installs it without root), `uv run pytest -m live`
  (a real `claude` or API keys), `uv run pytest -m fuzz -s tests/fuzz` (random load on the
  locking component, about a minute; never in CI). `docs/TESTING.md` explains the layers, the
  manual scripts and the manual checklist.
- In a Calu session with Claude Code's sandbox on, run the database tests exactly as
  `scripts/db-tests.sh [pytest args]` (one command, no `./`, no `cd` or chain): only that form
  can reach the test server there.
- A new configuration field needs a docstring **under** it (`ConfigModel` turns those into
  descriptions, which the reference, the web settings form and the JSON schema read) and a
  regenerated `docs/CONFIGURATION.md`; `tests/unit/test_configdoc.py` says how.
- `uv run ruff format .`, `uv run ruff check .`, `uv run pyrefly check`
- pyrefly is the type check and an editor's language server (`.venv/bin/pyrefly lsp`), with one
  set of settings (`[tool.pyrefly]`). A calu session starts no language server: codalu names
  the units of a file and finds the code that uses a changed unit.
- `scripts/wsl-test.sh [pytest args]`: all of the above
- Sync with `uv sync`. calu is one package without optional extras: the web interface and the full-screen terminal client are ordinary dependencies.
- CI runs the same checks on every push and pull request, plus the browser layer, the installed wheel and codalu's build and tests (`.github/workflows/checks.yml`). A change of the VSCode extension or the Android app also builds and tests that. The live layer never runs in CI.
- The tests that use the real codalu program are skipped where it is not built. Before a run that should include them: `~/.cargo/bin/cargo build --locked --release` in `lib/codalu`, and `scripts/get-type-checkers.sh ~/.cache/calu-type-checkers` for those that ask the TypeScript compiler or `rust-analyzer`. The Python files below `lib/codalu` are formatted and checked for Python 3.12 (`lib/codalu/ruff.toml`), because they run on the machine's own `python3`.
- Every `calu ...` line in the documentation's code blocks is parsed by the real parser in a test (`tests/unit/test_documented_commands.py`), so a renamed flag or a stale example fails the suite rather than a reader's terminal.

## Documentation style (Peer RFC)

For documents meant for both humans and agents — especially design docs, RFCs, architecture
notes, and guides — use the **Peer RFC** style defined in the `human-docs` skill
(`.claude/skills/human-docs/SKILL.md`, `.codex/skills/human-docs/SKILL.md`,
`.agents/skills/human-docs/SKILL.md`).

Write as a senior engineer posting a design for peer review among colleagues: lead with the
problem before the abstraction, use ASCII diagrams paired with exact rules/tables right beside
them so agents never have to parse diagrams alone, and avoid both AI slop and the stiff,
clipped "anti-slop overcorrection" cadence.

## Status and records

Implementation in progress; see `agent/records/HANDOFF.md` for what is in flight and the
next steps, and `agent/records/PLAN.md` §4 for the phases.

Most design notes, reviews and run logs were removed on 2026-12-31. A path written
`45923e43:<path>` names the text in that commit; `git show 45923e43:<path>` prints it.

`agent/` holds what the coding agents write and maintain for themselves. Everything written for
people stays outside it (README, guide, `docs/`, the extensions' READMEs). This file stays at
the top level, where every agent looks first.

| Path | Content |
|---|---|
| `agent/standing-instructions/` | Mandatory instructions, see above |
| `agent/records/REQUIREMENTS.md` | The owner's rulings that still hold, and an index of the numbered requirements. Only what the owner stated; derived requirements belong in `PLAN.md`. What calu does is described in `README.md`, `DOCUMENTATION.md` and `docs/` |
| `agent/records/PLAN.md` | Design, decisions and phases |
| `agent/records/HANDOFF.md` | Short-term memory for the next session. Rewritten, never appended to |
| `agent/records/notes/` | Architecture notes, designs not built and known limits (`open-designs-and-limits.md`), the backlog and the test plan (`test-plan.md`) |
| `agent/records/notes/working-here.md` | The owner's rules for the work and what is off limits on this machine. Read it before you run anything outside the test suite |
| `agent/ui-test/scenarios/` | Test scenarios that agents carry out |
| `agent/traces/` | Session traces, when they are switched on |

## The code in short

| Path | Content |
|---|---|
| `src/calu/` | calu itself, in Python |
| `src/calu/session/`, `gate.py`, `checkers/` | A session, the decision about each tool call, and the checker agents |
| `src/calu/harness/` | The coding agents calu can run, behind one interface |
| `src/calu/honesty.py`, `unit_ledger.py`, `change_queue.py`, `codalu/`, `refindex/` | Code honesty, and which code has to be judged again after a change |
| `src/calu/db/`, `store/` | The database, its migrations, and the database as a session sees it |
| `src/calu/protocol/`, `tui/`, `web/`, `ide/`, `acp/` | The client protocol and the clients |
| `extensions/` | The VSCode extension with the web chat pane, the Android app |
| `lib/codalu/` | codalu, in Rust: finds the code that uses a changed unit |
| `tests/`, `test-scenarios/` | Tests, and the projects and recorded runs they open |
| `scripts/`, `uitest/` | Test and manual scripts, the test desktop and the root box |

A new module of `src/calu` gets its row in `code-layout.md` in the same commit.
