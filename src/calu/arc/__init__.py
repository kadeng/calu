"""ARC, agent relay chat: channels in calu's database (requirement 94).

The main agents of Claude Code conversations and people exchange short lines of text in
named channels. A person joins a conversation into a channel. No process talks to another
directly: the database stores and relays the lines. The design is
`agent/records/notes/features-architecture.md`.

    model.py      names, limits and the shapes of channel, member and message; no I/O
    commands.py   the `/arc` lines of agents and people and the clients' IRC commands, parsed
    store.py      the interface `ArcStore` and its implementation on PostgreSQL
    memory.py     the same store without a database, for unit tests
    sessions.py   the newest run of a member's conversation, read from `sessions`
    info.py       what `/info` tells about a member; no I/O
    link.py       a session's side: the checks of an agent's `/arc` line, the notes, wake
    cli.py        the command line `calu arc ...`
    tui/          the full-screen client, and `ArcClient`, which the web tab and the editor
                  bridge use too
"""
