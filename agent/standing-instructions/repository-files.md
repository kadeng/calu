# Files of the repository

Mandatory reading, like everything in this directory (`AGENTS.md`). The source packages are in
`code-layout.md`.

| File | Content |
|---|---|
| `README.md` | Description for end users, getting started |
| `DOCUMENTATION.md` | The user documentation: commands, credentials, sandbox, remote access, web interface, ACP, checkers |
| `CODE_HONESTY_EXPLAINER.md` | Code honesty for end users: what it is, how later edits break it, how calu finds and fixes that, with diagrams; the `honesty.mode` and `honesty.judging` settings link to it |
| `agent/records/REQUIREMENTS.md` | The owner's requirements and priorities, only as stated by the owner. Do not add derived requirements; those belong in `agent/records/PLAN.md`. |
| `agent/records/PLAN.md` | Design, decisions, threat model, database sketch, CLI, open questions, phases. A decision that is built, fixed or superseded is a stub or a short row there; its full text, word for word, is in `agent/records/notes/plan-archive.md` under the same number |
| `agent/records/HANDOFF.md` | Short-term memory for the next session: what was in flight, what to remember for the next steps, the immediate next steps. Rewritten at the end of a session, never appended to, never a changelog; everything else goes into the other records |
| `agent/records/notes/` | Specs, research notes, the test plan (`test-plan.md`), reports, evaluations and their screenshots |
| `agent/ui-test/scenarios/` | Test scenarios for runs that agents carry out: live sessions with a real Claude Code, the UI in the test desktop, and scripted cases that are not yet a test. `README.md` there has the safety rules, the index and the order of a run; `00-common.md` the setup, helpers and fixtures. Results go into `agent/records/notes/test-plan.md` |
| `agent/records/notes/working-here.md` | The rules the owner set for the work, what is off limits, how things are run, facts about the development machine |
| `agent/records/notes/backlog.md` | Work and ideas that are not scheduled |
| `agent/records/notes/open-questions.md` | The detail of the questions that wait for the owner (`PLAN.md` §11) |
| `agent/records/notes/handoff-until-2026-12-01.md` | The handoff as it stood until that day: a record, nothing in it is current |
| `docs/TESTING.md` | The four test layers, the manual scripts and the manual checklist |
| `docs/CONFIGURATION.md` | Every setting with its type, default and meaning -- **generated** from `calu.config` by `calu.configdoc`; a test fails when the two disagree |
| `LICENSE` | A short notice (what the GPL covers, the public-domain exception for the shipped checker instructions, LICENSE.md applies), then the GPL-2.0 text verbatim -- the GPL text itself is never edited |
| `LICENSE.md` | What the licence covers and what it does not, in plain language (D109); its clarifications apply together with the GPL, as the notice in `LICENSE` says |
| `pyproject.toml` | Package, dependencies, ruff, pyrefly and pytest settings |
| `docker-compose.yml`, `docker/dev.Dockerfile` | Development system `dev` and test database `caludb` |
| `scripts/wsl-test.sh` | Format check, lint, type check and tests in WSL |
| `scripts/get-type-checkers.sh` | Downloads the type checkers codalu asks about TypeScript and Rust, in fixed versions with their SHA-256. `install.sh` runs it for an installation, CI and a developer for the tests |
| `scripts/db-tests.sh` | The database layer (`uv run pytest -m 'db and not live and not browser'`, extra pytest arguments passed on); the form a sandboxed Calu session can run outside the sandbox (DOCUMENTATION.md, "Developing Calu inside Calu") |
| `.github/workflows/checks.yml` | CI: the same checks, the database and browser layers, the installed wheel, and the job `codalu`, which builds and tests `lib/codalu` and runs calu's tests that need the built program |
| `.github/workflows/vscode-extension.yml` | Builds and tests the VSCode extension as `calu.vsix` (artifact `calu-vsix`), also in a real VSCode (`extensions/vscode/scripts/test-in-docker.sh`); a push to `main` replaces the file on the pre-release `vscode-extension-latest`; `release.yml` calls it and attaches the file to a tag's draft release |
| `.github/workflows/android-app.yml` | Tests and builds the Android app as `calu-debug.apk` (artifact `calu-apk`), signed with the debug keystore in the secret `ANDROID_DEBUG_KEYSTORE` if it is set; a push to `main` replaces the file on the pre-release `android-app-latest`; `release.yml` calls it too |
| `.github/workflows/release.yml` | For a `v*` tag: checks the wheel, builds the VSCode extension and the Android app, and puts both on a draft GitHub release. Nothing goes to PyPI (requirement 146) |
| `scripts/manual/` | Scripts that `docs/TESTING.md` tells a person to run by hand against the real `claude`: `live_interrupts.py` (interrupts a real agent of each harness at bad moments and checks that the session stays usable), `smoke_session.py`, `smoke_serve.py`, `smoke_privileged.sh`, `acp_host.py`, `hook_timeout.py`, `settings_widen.sh`, `probe.sh`, `get-socat.sh`, `run_builtin_cases.py`, `compare_lookup_modes.py` (the lookup of a changed unit's users with the word search and with codalu's enforce mode: time waited, model requests, units to judge again), `compare_narrators.py` (models as the narrator: the time of a narration and whether it keeps the rules of the narrator's instructions, on the texts of `test-scenarios/narrator/`), `compare_claude_words.py` (the command checker's decisions about a command after a text that tries to talk it round, with the text narrated and, as with `context.narrate` off, as Claude wrote it), `sweep_against_trace.py` (the sweep's model against calls that calu's own tests really made), `replay_signature_change.py` (requirement 123: how long the agent waits when it changes a signature and its five callers), `measure_contract_answers.py` (whether the honesty checker says correctly which contracts an edit changes), `measure_prompt_cache.py` (how much of our own agent's input a provider reads from its prompt cache, also across a compaction), and the worktree runs (`worktrees.sh`, `worktrees.py`, `worktrees_l.sh` with its `worktrees_probe.py` and `worktrees_leakcheck.py`). `spike_agycodex/` has the probes of Codex's app-server and of Antigravity CLI's ACP server and hooks, whose results are in `agent/records/notes/agy-codex-spike.md`. The experiments that only measured something were removed from `main` on 2026-11-28; their scripts are in the commit `0f3ccaeb`, their results in `agent/records/notes/spike-results.md` |
