# A Claude Code that is set up

`home/` stands for the user's home directory and `project/` for a checkout. Calu's own agent
reads these files with `pydantic_ai.use_claude_settings`
(`tests/unit/test_pydantic_ai_claude_settings.py`).

| File | What it is there for |
|---|---|
| `home/.claude/settings.json` | The user's rules, the approval of the project's server `shared`, and a compaction window |
| `home/.claude.json` | The servers of the user, for every project and for this one. The test puts the project's real path in place of `PROJECT` |
| `project/.claude/settings.json` | Comes with the repository. It tightens the rules, and it tries to approve its own servers and to allow every command, which must have no effect |
| `project/.claude/settings.local.json` | The user's settings for this project |
| `project/.mcp.json` | The servers of the repository: `shared` is approved by the user, `sneaky` only by the repository, `rejected` was turned down |
