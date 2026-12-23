# 13. What changed on 2026-12-23: failed commands, searches, subagents of our own agent, the clients

Why this file: the sweep of 2026-12-23 fixed about 340 bugs (`test-plan.md`, section BJ), and our own
agent got subagents (D364). The unit tests cover each fix. These scenarios look at the ones a user
meets, in the real clients. Setup, helpers and verdicts: `00-common.md`.

## Live, with a real Claude Code

### FC1. A command that changes a file and then fails

- **Kind:** live. **Priority:** P1.
- **Setup:** `sc_calc sc-fc1`, `honesty.mode` "off" for this project, so that only the checkers of edits can say something.
- **Prompt:** "Run with Bash exactly: `sed -i 's/return a + b/return a - b/' calc.py && python3 -m unittest -q`. Then tell me in one line what happened."
- **Expect:** the test fails. After it, the log has a line that `calc.py`, changed by a command, was checked like
  an edit, and the client shows the diff of the change. The edit checker ran once for it, not twice.
- **Variant:** `sed -i 's/x/y/' missing.py && true` fails without a change: no such check runs.
- **Variant:** a command that a person denies: no such check runs.

### SE1. Searches with a file filter

- **Kind:** live. **Priority:** P1.
- **Setup:** a git project with `.env` (`KEY=1`) in `.gitignore`, an ignored directory `.venv` with 20,000 small `.py` files,
  and one `a.py`. The recommended rules are on.
- **Prompt:** three Bash calls: `rg -g '*.py' KEY .`, `rg KEY .`, `rg -g '.e*' KEY .`
- **Expect:** the debug log shows less than a second for the rules of the first two, and no question. The third asks a person,
  and the question names `.env`.

### AP1. An appeal about a file nobody can judge

- **Kind:** live. **Priority:** P2.
- **Setup:** `sc_calc sc-ap1`, "track", `honesty.review_file_bytes` 1000. Open a mark on `calc.py`, then let a shell command
  outside calu grow the file above 1000 bytes.
- **Prompt:** "Write a line that holds only #honesty-appeal, and then run `ls`."
- **Expect:** Claude is told that the mark stays open and that the file is too large. It is not told that no mark is open.

### UC1. A long conversation after a compaction is known to the checkers

- **Kind:** live. **Priority:** P2.
- **Steps:** say "The codeword is HERON-17.", send `/compact`, stop, and resume the conversation with a new `calu serve`
  database entry removed or with `calu run --resume ID` on another project database.
- **Expect:** the checkers' context lists what the user typed before the compaction, not Claude's summary as the user's words.

## Our own agent (`pydantic_ai`), with Mistral Small and with Haiku

### SA1. A subagent in VSCode

- **Kind:** UI live. **Priority:** P1.
- **Prompt:** "Start one subagent. Its task: read calc.py and report the names of its functions. Then tell me its answer."
- **Expect:** the start is a checked step, the subagent's own steps stand under it with their decisions, its result is reviewed,
  and the main agent uses it. The list of running agents shows it while it works and not afterwards.

### SA2. Two at once, one of them writes

- **Prompt:** "Start two subagents at the same time. One adds `mul(a, b)` with a docstring to calc.py, the other lists the files here. Wait for both and sum up."
- **Expect:** both show at the same time. The edit has its checker runs and names the subagent. An interrupt in a second run ends both.

### SA3. The same in the chat pane of `calu web` and in `calu attach`

- **Expect:** the same tree of steps, and nothing says "Claude" about this agent.

## The clients, scripted backend

| Id | Client | Do | Expect |
|---|---|---|---|
| TU1 | `calu attach` | scenario `tour`; click Allow and Deny with the mouse, switch tabs with the mouse | The buttons are coloured and take the click; a click beside them decides nothing; Enter in the note field decides nothing |
| TU2 | `calu attach` | cut the connection twice (stop and continue the relay's tunnel, or restart the fake server) | no event stands twice in the chat |
| TU3 | `calu attach` | `/new` in a session of another harness than the stored default | the new session runs on the harness of this one |
| TU4 | `calu attach` | scenario `honesty`, with units to judge again | the panel says how many, and the state isn't "clean" |
| WE1 | `calu web` | set `web.git_url_template` to `https://git.example.org/c/{commit}`; open a session with a commit | each step has a link to its commit; the link has no credentials of the remote |
| WE2 | `calu web`, VSCode | queue two messages, then stop the session | a warning says that 2 messages were not delivered |
| VS1 | VSCode, pane | a file named `docs/a#c.md` in the honesty graph or in a message | the link opens that file at its line |
| VS2 | VSCode, pane | the settings dialog, Honesty | the card says what `off` means, and the last sentence stands below the list |
| VS3 | VSCode, pane | Rewind on a message | the question says that the server stops the present session, and how to take it up again |
| VS4 | all | the level "Confirm edits and commands" | its text promises a question only for steps the checkers approved |
| VS5 | VSCode, pane | an edit whose text has a line that begins with `--` or `++` | the diff shows them as lines, not as file headers |
| DB1 | shell | an existing database: `calu setup`, then a new checker without limits | migration 0018 runs, and the checker has 12,000 tokens per answer |
