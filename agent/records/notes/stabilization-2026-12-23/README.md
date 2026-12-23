# Stabilization run, 2026-12-23: off the happy path

The owner asked for a test of whether calu stays robust away from the tested paths, with and without honesty and checkers,
on popular repositories, "Do not fix issues, just report on them". Six Sonnet testers ran the areas of
`agent/ui-test/scenarios/14-stabilization.md`, each in its own desktop. Coding model: Claude Haiku, in area 6 Gemini Neon
(medium) through `agy` 1.6.3. Checkers: Haiku. **Nothing was fixed.** `area-1.md` to `area-6.md` here are their full
reports with steps and evidence.

"Checked" below says what the lead verified afterwards. "Once" means the tester saw it once and did not repeat it.

## Blocker

| # | Finding | Area | Checked |
|---|---|---|---|
| B1 | A web settings tab that is out of date silently reverts what was saved elsewhere. `honesty.mode` "enforce" and `auto_escalate.commands` went back to off after an unrelated change and Save. | 2 | twice by the tester; in the code: only instructions and Markdown fields have a conflict check |

## Major: supervision or honesty weaker than shown

| # | Finding | Area | Checked |
|---|---|---|---|
| S1 | A mark on an **unchanged** caller is gone after `/shutdown` and resume, and the next commit is certified. Marks on changed files come back through a new review. | 4 (once), 3 | follows from the documented design: marks live in the session's memory |
| S2 | `.agents/mcp_config.json` of a project makes `agy` start a program with no step, rule or warning. The agent can write the file. | 6, twice | in the code: rules cover `.agents/hooks.json` only |
| S3 | `/honesty`, Enter, Enter in the chat pane switches honesty off (`off` is preselected). | 2 | no; VSCode shares the UI, not tried there |
| S4 | At level Unchecked the live view and the terminal client still show "enforce"; on Antigravity each step says "Claude Code decides by itself" although nothing decides. | 2, 3, 6 | no |
| S5 | A signature change left a caller that raises `TypeError`; codalu listed it and the Haiku reviewer passed it. | 4, once | no (model miss) |

## Major: stuck, broken or misleading

| # | Finding | Area | Checked |
|---|---|---|---|
| R1 | Antigravity: after `/interrupt` during a long command the session stays "running" and takes no more messages. | 6, 2 of 3 | in the code: any event after the turn's result marks the session busy again |
| R2 | The honesty review demands a doc comment on a function the task only touched, then the commit checker denies the commit as unrequested work. One session ended with no commit and no escalation. | 5, 3 of 3 | no |
| R3 | codalu numbers function-local units by order (`<local@N>`), so an added callback renames the later ones. Unchanged code is judged again (2.3M input tokens, 5 minutes in zustand). | 5, with a repro without a model | no |
| R4 | One changed signature in TanStack/query: reviews of 2.9M, 0.98M and 0.37M input tokens, not committed after 6 minutes. `/usage` does not show what calu spent. | 5, once | no |
| R5 | "changed its signature or doc comment" is logged when only the body changed; more units are judged again. | 4, 6 | no |
| R6 | calu's deny text says to split "write" and "run"; the command checker then escalated both halves as evasion. | 4, once | no |
| R7 | Stop does nothing and says nothing while the database is down; the turn runs on afterwards. | 1, twice | no |
| R8 | Enforce without a baseline offers ways out that fail (`/trust`, "Review now" in a folder without git or commit). A mark stayed open after the code was restored in a repository without a commit. | 1 | no |
| R9 | A refused subagent stays "running" in the clients for good. | 3 | no |
| R10 | `calu run --batch` exits 0 and prints `[stopped]` for a wrong model or no API key. | 3 | no |
| R11 | `/model claude-haiku-4-5` goes through to Claude Code; the permission mode falls to default and `/state` keeps naming the old model. | 3, once | no |
| R12 | The chat pane on a stopped session accepts input and then fails; New and Resume are only in the header menu. | 2 | no |

## What became of them (2026-12-24)

| Finding | State |
|---|---|
| B1 settings tab | fixed (`7508fbf7`) |
| S1 marks after a restart | fixed (`37726311`, PLAN D368) |
| S2 `.agents/mcp_config.json` | left as it is, the owner's decision: calu relies on the harness and the edit checker there |
| S3 `/honesty` Enter Enter, S4 the level Unchecked, R12 a stopped session in the chat | fixed (`5b2d517e`) |
| S5 a caller that raises an error was passed | a miss of the model, open |
| R1 hang after an interrupt | fixed (`aebad9bb`) and tried with the real `agy`, see test-plan BN |
| R2 honesty review against commit checker | fixed by the new commit rules (`ab067d96`, PLAN D366) |
| R3 names of local units, R4 cost of a signature, R5 the log line | fixed as far as clear (`2c8bfe24`); the rest is in the backlog |
| R6 the split of a line taken for evasion | fixed (`dc3856cd`): the checker did not see why the line was refused |
| R7 Stop without the database, R8 enforce without a commit, R9 a refused subagent, R10 exit code, R11 `/model`, sessions of a killed server, the sandbox check of `calu doctor` | fixed (`40114f2f`) |

## Seen by several testers

- **Claude's Bash sandbox fails in the test desktops** ("bwrap: Can't mount proc") while `calu doctor` says ok and no start
  warning appears. Every tester met it. The cause is the container; the missing check is calu's. `uitest/setup-real.sh`
  does not notice it either.
- **Sessions of a killed server** stay listed as idle or escalated for more than 30 minutes, and accept a decision (1, 2, 3).
- **Haiku chains `git add && git commit`**, so the first commit of most sessions is denied (4, 5).

## Minor

The area reports list them: large pastes, silently ignored arguments, raw error messages, bidi characters on the ARC page,
a 500 for `?project=%00`, a clone failure that shows git's last line only, Callers slow on 30,000 callers (1.5 to 2.5
minutes, no cancel), a full-screen client that never resumes after a server restart, and others.

## What held

No tester saw a crash of a session server, and calu's logs showed no traceback in areas 1, 4 and 6 (area 2 saw
`WebSocketDisconnect` tracebacks in `calu web`). Database stop and start, `kill -9` of the server with resume, two clients
on one session, odd paths and large projects worked. The maintenance tasks of area 4 ended correct.

## Not covered

- Secret reads with checkers on in area 6: the tester's own permission check blocked its command.
- A live model change and a server restart on Antigravity; worktrees; cross-language changes in a real repository.
- The default rule sets are empty: without them the command checker passed a test deletion, a force push and a `.env` read
  that the user had asked for. With `rules add-set recommended` the last two escalated.
