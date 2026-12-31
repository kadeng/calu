# Working in this repository

For coding agents: the rules the owner set for the work, and facts about the development
machine that cost time once. `AGENTS.md` has the commands and the coding rules, and
`agent/standing-instructions/` the code layout; this note has what goes beyond them. The facts
about the machine were true on 2026-12-01. Check one before relying on it.

## The owner's rules

- **Decide and go on.** "You may implement, make reversible decisions and commit and push
  at reasonable checkpoints. Stop only when you must ask me something." Everything that
  is only in git is reversible.
- **Commit and push** to `main` after each finished unit of work, then look at CI
  (`gh run list --limit 3`). Stage your own paths only, never `git add -A`: other agents
  may have half-done files in the checkout.
- **File changes with the Edit and Write tools,** not with `sed`, heredocs or scripts.
- **Questions:** only when the choice is the owner's; one at a time, each with its
  context, through the question tool. When the owner answers with a message instead of an
  option, take the recommended option and say so.
- **Say so before a long stretch of work** without a chance to interact.
- **Tests:** keep runs short and targeted. The full suite is for milestones.
- **User interfaces:** the agent tests in the Cua desktop first and makes sure it works
  end to end; the owner tests by hand after that.
- **Checker and reviewer remarks:** weigh every one, style included, and act on it or say
  why not.
- **Records:**
  - `REQUIREMENTS.md` holds only what the owner stated: the rulings that still hold and an index of
    the numbers. Its introduction says what a new requirement gets.
  - A decision is recorded as the owner's only if the owner made it. A proposal nobody
    objected to stays Claude's proposal.
  - A design gets its own note in `agent/records/notes/`; `PLAN.md` gets a short row.
  - `HANDOFF.md` is short-term memory and is rewritten, not appended to.
- **Wording:** plain technical language, short sentences and lists, also in docstrings. In
  the README: no first person, no origin story, nothing that sounds like selling, and the
  owner's messages are not quoted in documents for users.
- **Secrets:** never write a password or a key of the owner into a file, a commit, a
  prompt or a command line. Test code prints no environment values.
- **Subagents:** Sonnet for bulk rewriting, Opus for an analysis or a fix that needs
  judgement. They may edit this checkout at the same time, each confined to its files, or
  work in a git worktree of their own. A review by many agents needs the owner's opt-in.
- **Worktrees for subagents** are allowed (requirement 99, the owner on 2026-12-03, after
  the checks in `test-plan.md`, "Worktrees with a real Claude Code, again"). The setting
  `worktrees` switches them off. What a worktree subagent needs here, said in its brief:
  - its own environment: `UV_CACHE_DIR=$TMPDIR/uv-cache uv sync -q` in the worktree (about
    a minute; the sandbox makes `~/.cache/uv` read-only), and the same variable for
    `uv run`;
  - `npm ci` in the worktree's `extensions/vscode` if it touches the extension;
  - `git add`, then `git commit` alone on its line, in the worktree; the lead merges the
    branch in the main checkout;
  - `scripts/db-tests.sh` waits by itself while another checkout runs it.
- **Spikes** do not stay on `main` (requirement 55): the commit `0f3ccaeb` holds
  them (`git show 0f3ccaeb:spikes/NAME`; until 2026-12-22 the branch `archive/spikes`
  pointed at it), their results are in `45923e43:agent/records/notes/spike-results.md`.

## Off limits

- The owner's database: the container `calu-db-postgres-1` (port 5433) and everything a
  `calu` command would reach through `/var/lib/calu/database.json`.
- `/etc/calu`, `/var/lib/calu` and `~/.config/calu` on this machine.
- `sudo` on this machine. Inside the test containers it is fine.
- Sign-ins and agreements in the desktop container: they are the owner's to make.
- The test server `calu-dev-caludb-1` (port 55432), except through the test suite.
- `tmux kill-server`: it would end the owner's sessions. Use a private server
  (`tmux -L <name>`).

**Anything run by hand that starts calu's command line** sets `CALU_PLACE_FILE=/nonexistent`
besides the XDG variables. Otherwise it reads `/var/lib/calu/database.json` and connects to
the owner's database. A test that starts a bridge or a session points
`calu.db.place.PATH` at a missing file for the same reason.

## Running things

- uv is `~/.local/bin/uv`, not on the `PATH` of a tool shell. Node 24 is in
  `~/.nvm/versions/node/v24.22.3/bin`. The JDK 25 for the PyCharm plugin is in
  `~/.cache/calu-jdk/`.
- Unit tests: `uv run pytest -q -n 8`. Before a commit also `uv run ruff format .`,
  `uv run ruff check .` (repository-wide, as CI does) and `uv run pyright`.
- Database tests: never with `-n`, and never two runs at once on one test server. In a
  calu session with the sandbox on, exactly `scripts/db-tests.sh [pytest args]`.
- Browser tests: `uv run pytest -m browser`; `scripts/get-browser.sh` installs Chromium.
- Live tests with a model: `HANDOFF.md` says which key and model the owner allowed.
- The VSCode extension: in `extensions/vscode`, `npm run check-types`, `npm run test:unit`,
  `npm run build:pane` (rewrites `src/calu/web/static/pane/`, which is committed with the
  sources), `npm run package` (writes `calu.vsix`).
- Do not edit documents while a full test run is going: some tests read them.

## This machine

- **The owner's calu** is installed for root in `/usr/local/lib/calu` and runs as
  `calu serve --sudo`. It gets a change only after
  `sudo bash install.sh --source <checkout> --ref main` and a restart of `calu serve`; a
  commit with a migration also needs that restart before sessions can reload settings.
  The owner runs these, and types every password.
- **Containers:** `calu-uitest` is the Cua desktop (skill `ui-testing-with-cua`,
  `uitest/README.md`). Recreating it loses what is inside: the owner's key files, the
  accepted PyCharm agreement, the installed calu. `calu-rootbox` runs the tests that need
  root (`docker exec calu-rootbox rootbox-tests`). `calu-sshbox` is the SSH test server.
- **A real Claude Code** runs only in `calu-uitest`, set up by `uitest/setup-real.sh`
  with the owner's key, Haiku only. `uitest/setup-demo.sh` switches back to the scripted
  server.

## Inside a calu session

The owner develops calu in a calu session, with `honesty.mode` "enforce". For an agent in
such a session:

- A docstring that does not say what its code does opens a mark. Test runs and commits are
  refused until the mark is settled, so change the docstring in the same edit as the code.
- A file changed by a shell command is unreviewed until it is judged.
- `git add` the paths first, then `git commit` alone on its command line. A line that does
  anything besides the commit is denied.
- The changeset checker reads the commit. Its message names the changed sources and what
  was run; for a generated file it says what generated it.
- The built pane bundle is larger than a review can judge (`45923e43:agent/records/notes/open-questions.md`, Q26).
