"""Routing of tool calls to checkers.

The harness's vocabulary decodes a call into a kind and flags (`calu.harness.api.tools`), and
the first line that fits gives its `Route`. The examples are Claude Code's tools, except for
`ASKS_PERSON`:

    kind COMMAND (Bash, Monitor)          -> COMMAND   (command checker)
    kind EDIT (Edit, Write, ...)          -> EDIT      (edit checker)
    kind QUESTION (AskUserQuestion)       -> QUESTION  (the human answers it; PLAN.md D35)
    flag UNCHECKED_BY_DEFAULT             -> ALLOW     (no check: tools that read, and others
      (Read, Grep, Agent, Skill, ...)                  such as the start of a subagent)
    flag ASKS_PERSON                      -> ESCALATE  (work calu cannot follow call by call)
      (Antigravity's schedule, swarm)
    anything else (WebFetch, MCP tools)   -> `default` (COMMAND unless configured otherwise)

The table can be overridden per tool name, for example to escalate all calls of one MCP tool.
With Antigravity, an entry for `call_mcp_tool` holds for every MCP tool without its own.
The user's allow and deny lists (`calu.checkers.rules`) apply before the route. They can
escalate a call, let a Bash call run without a check, or send a read of an unlisted path to
the command checker.

A shell call that creates a git commit stays on COMMAND. The command checkers judge the line.
For a line that is one plain `git commit`, the session also runs the checkers of CHANGESET,
with the diff the commit would record. Any other line with a commit is denied while a changeset
checker is in use, or while `honesty.mode` guards commits and the honesty state is not clean;
otherwise only the command checkers judge it (`calu.checkers.changeset`, `calu.gate`).
CHANGESET is also the route of the review of what a command wrote (agent/records/PLAN.md D31).

`AskUserQuestion` goes to QUESTION. No checker judges it, because only the human knows the
answer. The answer reaches Claude as the message of the refusal that keeps the call from
running (D35).
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum

from pydantic import BaseModel, Field

from calu.harness.api.tools import Flag, ToolCall, ToolKind


class Route(StrEnum):
    """What happens to a tool call before it runs."""

    COMMAND = "command"  # reviewed by the command checker
    EDIT = "edit"  # reviewed by the edit checker
    CHANGESET = "changeset"  # the checkers that review a whole change: a commit's diff (next
    # to the command checkers) and a command's write set; no tool is routed here by default
    ALLOW = "allow"  # runs without a check
    ESCALATE = "escalate"  # always asks the human
    SUBAGENT = "subagent"  # a subagent's final result, reviewed by the result checker
    QUESTION = "question"  # the agent asks the human; the answer goes back as the result
    DENY = "deny"  # never runs


class ToolPolicy(BaseModel):
    """Maps tool names to routes.

    `overrides` take precedence over the built-in table; `default` applies to tools that the
    table does not know.
    """

    overrides: dict[str, Route] = Field(default_factory=dict)
    default: Route = Route.COMMAND

    def route_call(self, call: ToolCall) -> Route:
        """Return the route for a decoded `ToolCall`.

        Args:
            call: Decoded tool call from a harness's `ToolVocabulary`.

        Returns:
            The route from `overrides` for the tool, else for its group, else from `call.kind` /
            `call.flags`, else `default`.
        """
        for name in (call.name, call.group):
            if name in self.overrides:
                return self.overrides[name]
        if call.kind is ToolKind.COMMAND:
            return Route.COMMAND
        if call.kind is ToolKind.EDIT:
            return Route.EDIT
        if call.kind is ToolKind.QUESTION:
            return Route.QUESTION
        if Flag.UNCHECKED_BY_DEFAULT in call.flags:
            return Route.ALLOW
        if Flag.ASKS_PERSON in call.flags:
            return Route.ESCALATE
        return self.default

    def route(self, tool_name: str, harness: str = "claude") -> Route:
        """Return the route for a call of `tool_name` without its input.

        Args:
            tool_name: Name of the tool as the harness reports it (e.g. "Bash", "mcp__x__y").
            harness: Harness name whose vocabulary decodes `tool_name` (defaults to `'claude'`).

        Returns:
            The route from `overrides`, else from the harness's vocabulary, else `default`.
        """
        if tool_name in self.overrides:
            return self.overrides[tool_name]
        from calu.harness import registry as harness_registry

        return self.route_call(harness_registry.get(harness).tools.call(tool_name, {}))


def unknown_tools(
    offered: Sequence[str],
    configured: Mapping[str, Route] | None = None,
    harness: str = "claude",
) -> list[str]:
    """Return the tools a harness offers that no route was chosen for.

    See agent/records/PLAN.md D154.

    A harness may add tools with its own updates. Such a tool goes to `default_route`, which is
    the command checker unless configured otherwise, so it is not unchecked. Naming them warns
    the user that they exist. A harness may leave out the tools of MCP servers (`mcp__...`),
    because the default route is meant for them.

    Args:
        offered: The tool names announced by the harness at startup.
        configured: `tool_routes`, whose names count as chosen.
        harness: Harness name whose vocabulary defines the known tools (defaults to `'claude'`).

    Returns:
        The unknown names, sorted.
    """
    from calu.harness import registry as harness_registry

    return harness_registry.get(harness).tools.unknown_tools(offered, configured)
