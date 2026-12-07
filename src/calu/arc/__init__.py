"""ARC, agent relay chat: channels in calu's database (requirement 94).

The main agents of Claude Code conversations and people exchange short lines of text in
named channels. A person joins a conversation into a channel. No process talks to another
directly: the database stores and relays the lines. The design is
`agent/records/notes/arc-design.md`.

    model.py      names, limits and the shapes of channel, member and message; no I/O
    commands.py   the `/arc` lines of agents and people and the clients' IRC commands, parsed
    store.py      the interface `ArcStore` and its implementation on PostgreSQL
    memory.py     the same store without a database, for unit tests
    sessions.py   the newest run of a member's conversation, read from `sessions`
    cli.py        the command line `calu arc ...`
"""
