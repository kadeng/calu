# A signature change with five callers, in calu itself

This is the scenario of requirement 123: an agent changes the signature of a function, then
updates its callers and tests, and runs the tests. With code honesty on, that has to stay fast.

`steps.json` holds the edits a real agent made on 2026-12-22 (Claude Code on Haiku), with the
pauses it took between them. `age_text` in `src/calu/herd.py` gets a second, required parameter
`ago`. Every caller passes it, so that the texts a user sees stay the same. The edits apply to
the commit named in the file.

```text
age_text(seconds)  ──►  age_text(seconds, *, ago)      its contract changes
      ▲
      ├── ConversationRow.line        herd.py          ago=False
      ├── _conversation_label         web/app.py       ago=True, " ago" removed
      ├── running_lines               attach.py        ago=False
      ├── usage_text.limit_line       attach.py        ago=True, " ago" removed
      ├── session_row_text            tui/app.py       ago=False
      └── two tests                                    their contracts all stay the same
```

What makes it a good test:

- **The callers' own contracts don't change.** If a checker model says one did, calu also judges
  the callers of that caller again. In the first real session that happened four times.
- **One caller is called `line`.** Hundreds of places in calu read a field or call a method of
  that name on other objects.
- **The agent keeps writing** while calu looks up callers and reviews in the background.

`scripts/manual/replay_signature_change.py` replays the steps in a clone, with real checker
models, and says how long the agent waited. The small version for the unit tests, with scripted
models, is the folder `signature_change` beside this one.
