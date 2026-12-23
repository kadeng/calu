"""`calu acp`: serve a running calu session to any editor that speaks the Agent Client Protocol.

`calu.acp.messages` holds the protocol's shapes, `calu.acp.peer` the JSON-RPC framing over
newline-delimited JSON, `calu.acp.adapter` the translation between ACP and calu's own protocol,
`calu.acp.modes` the session modes and config options that stand for calu's auto-escalation
categories and Claude Code's permission mode, and `calu.acp.serve` the entry point the CLI
calls. The package itself imports none of them: the harnesses use `calu.acp.peer` alone, and the
adapter takes a third of a second to import.
"""
