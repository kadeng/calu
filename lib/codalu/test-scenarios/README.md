# Codalu Test Scenarios

This directory contains real, browsable source projects used by the test suite
in [`../tests/`](../tests/). Each subdirectory under a category is a standalone
scenario checkout that you can inspect directly in an IDE to see what Codalu
covers for each language and cross-language boundary.

## Layout

```text
test-scenarios/
  python/           Python modules, packages, values, protocols, and ecosystem patterns
  kotlin/           Kotlin packages, receivers, extension functions, operators, and scripts
  rust/             Rust crates, traits, patterns, macros, and module layouts
  typescript/       TypeScript and JavaScript (ESM/CJS) modules, classes, and configs
  cross-language/   PyO3 (Rust <-> Python) bindings and multi-language workspaces
  config/           YAML/Hydra, JSON/tsconfig, layout roots, exclusions, and lint cases
```

## How tests use these scenarios

- Tests never mutate files under `test-scenarios/` in place.
- Two-version scenarios have explicit `before/` and `after/` subdirectories so
  you can inspect or diff both versions directly in an IDE:
  ```text
  test-scenarios/python/<scenario>/
    before/...
    after/...
  ```
  [`load_scenario_pair`](../tests/scenario.py) reads `before/` and `after/` and
  derives the minimal edit set (changed, added, and deleted files).
  `Scenario.compare_scenario` writes those files into a fresh temporary
  directory and verifies identical results across all four indexing modes
  (`overlay`, `refresh`, `cold`, and `restart`).
- Single-version scenarios place their files directly inside the scenario
  folder and are loaded via [`load_scenario`](../tests/scenario.py) or copied
  recursively into a temporary directory via [`copy_scenario`](../tests/scenario.py)
  for mutating or CLI-driven tests.
- Small 1–5 line micro-cases, parameterized template loops, binary/invalid-UTF-8
  inputs, symlinks, and large synthetic stress generators stay inline in
  `../tests/` rather than living here.

## Intentional errors and tooling isolation

Many scenarios deliberately include unannotated functions, unused imports,
missing dependencies, or syntax errors so Codalu's diagnostics, coverage gaps,
and fallback paths stay tested.

To prevent project tooling from treating scenario fixtures as real source code
or runnable unit tests:

- **Unit tests:** `test-scenarios/` sits outside `tests/`, so neither
  `unittest discover -s tests` nor `pytest` discovers fixture files as tests.
- **Ruff:** [`ruff.toml`](ruff.toml) excludes `**`, so repo-wide
  `ruff check .` and `ruff format --check .` skip every file here.
- **Pyrefly:** the parent project's `[tool.pyrefly]` only
  includes `src` and `tests`, ignoring `lib/codalu/test-scenarios/`.
- **Cargo / rust-analyzer:** `lib/codalu/Cargo.toml` lists workspace members
  explicitly and does not include `test-scenarios/`.
