"""The MCP servers of a session of calu's own coding agent, behind the session's gate.

    session starts ──► every server connects in a task of its own, for at most CONNECT_S
                       (the first turn waits for them; the session's start does not)
    model calls mcp__<server>__<tool> ──► gated(): rules, checkers, a person ──► the server
    session ends ──► the connections close, and the programs calu started are stopped

The tools have the names they have in Claude Code, so calu's `tool_routes` and Claude Code's
permission rules mean the same tool on both. A server is a program or a service of the user's
choice: it runs with the user's rights and outside the sandbox of the agent's commands.
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import anyio
from fastmcp.client.transports import SSETransport, StdioTransport, StreamableHttpTransport
from pydantic_ai import BinaryContent, RunContext
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.toolsets import ToolsetTool, WrapperToolset
from pydantic_core import to_json

from calu.harness.api.tools import ToolDefinition
from calu.harness.pydantic_ai.tools import Caller, Outcome, ToolRuntime, gated

log = logging.getLogger(__name__)

CONNECT_S = 30.0
"""How long a server may take to connect, as in Claude Code (`MCP_TIMEOUT`)."""

MAX_RESULT_CHARS = 100_000
"""The most characters of a tool's result that the model gets, about Claude Code's 25,000
tokens."""


def _clean(name: str) -> str:
    """Replace what a tool's name cannot contain, as Claude Code does.

    Args:
        name: The name of a server or a tool.

    Returns:
        The name with `_` for every character but ASCII letters, digits, `_` and `-`.
    """
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


@dataclass
class GatedTools(WrapperToolset[Caller]):
    """The tools of a server. Each call goes through the gate, as the agent's own tools do."""

    rt: ToolRuntime

    async def get_tools(self, ctx: RunContext[Caller]) -> dict[str, ToolsetTool[Caller]]:
        """List the tools; each runs alone, because calu can't know which of them writes.

        Args:
            ctx: Pydantic AI's context.

        Returns:
            The tools by name.
        """
        return {
            name: replace(tool, tool_def=replace(tool.tool_def, sequential=True))
            for name, tool in (await super().get_tools(ctx)).items()
        }

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[Caller],
        tool: ToolsetTool[Caller],
    ) -> Any:
        """Ask the gate about a call and send it to the server if it may run.

        Args:
            name: The tool.
            tool_args: Its input.
            ctx: Pydantic AI's context of the call.
            tool: The tool's definition.

        Returns:
            What the model gets: the text of the result with calu's remarks, and its images.
        """
        images: list[BinaryContent] = []

        async def act() -> Outcome:
            """Call the server.

            Returns:
                Whether it worked, and the text of the result or of the error.
            """
            try:
                result = await super(GatedTools, self).call_tool(name, tool_args, ctx, tool)
            except Exception as exc:
                return False, str(exc) or type(exc).__name__
            items = result if isinstance(result, list) else [result]
            images.extend(item for item in items if isinstance(item, BinaryContent))
            texts = [
                item if isinstance(item, str) else to_json(item, fallback=str).decode()
                for item in items
                if not isinstance(item, BinaryContent)
            ]
            text = "\n".join(texts) or ("(an image)" if images else "(no output)")
            if len(text) > MAX_RESULT_CHARS:
                text = f"{text[:MAX_RESULT_CHARS]}\n[cut here, {len(text)} characters in all]"
            return True, text

        definition = ToolDefinition(
            tool.tool_def.description or "", tool.tool_def.parameters_json_schema
        )
        said = await gated(self.rt, ctx, name, tool_args, act, definition=definition)
        return [said, *images] if images else said


class Server:
    """One MCP server during a session."""

    def __init__(
        self, name: str, spec: Mapping[str, Any], environ: Mapping[str, str], rt: ToolRuntime
    ) -> None:
        """Prepare the server; `hold` connects to it.

        Args:
            name: Its name in the configuration.
            spec: Its entry of `mcpServers`, with the variables filled in.
            environ: The environment for a server that is a program; `env` of the entry adds
                to it.
            rt: What the agent's tools share.
        """
        self.name = name
        self.tools: GatedTools | None = None
        """Its tools while it is connected."""
        self.count = 0
        """How many tools it has."""
        self.problem = ""
        """Why it is not connected."""
        self.settled = anyio.Event()
        """Set once it is connected or has failed."""
        self._spec = spec
        self._environ = environ
        self._rt = rt

    def _transport(self) -> StdioTransport | StreamableHttpTransport | SSETransport:
        """Build the way to reach the server.

        Returns:
            For a program: one that starts it in the project directory and stops it at the end.
            What it writes to stderr is dropped.
        """
        spec = self._spec
        if "command" in spec:
            return StdioTransport(
                command=spec["command"],
                args=[str(argument) for argument in spec.get("args") or []],
                env={**self._environ, **{k: str(v) for k, v in (spec.get("env") or {}).items()}},
                cwd=str(self._rt.workspace),
                keep_alive=False,
                log_file=Path(os.devnull),
            )
        kind = SSETransport if spec.get("type") == "sse" else StreamableHttpTransport
        return kind(spec["url"], headers=dict(spec.get("headers") or {}))

    async def hold(self, until: anyio.Event) -> None:
        """Connect, and stay connected until the session ends.

        Side effects: starts the program or opens the connection; sets `tools` or `problem`,
        and then `settled`. Gives up connecting after `CONNECT_S`, or when the session ends.
        Never raises: a session works without its servers.

        Args:
            until: Set at the end of the session.
        """
        limit = anyio.CancelScope()

        async def give_up_at_the_end() -> None:
            """End the attempt to connect if the session ends during it."""
            await until.wait()
            if not self.settled.is_set():
                limit.cancel()

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(give_up_at_the_end)
            await self._connect(until, limit)
            tasks.cancel_scope.cancel()

    async def _connect(self, until: anyio.Event, limit: anyio.CancelScope) -> None:
        """Do the work of `hold`.

        Args:
            until: Set at the end of the session.
            limit: Gets the deadline for connecting; cancelled if the session ends before.
        """
        try:
            # Without the library's own limit of 5 s for the handshake.
            toolset = MCPToolset[Caller](
                self._transport(), id=self.name, tool_error_behavior="error", init_timeout=None
            )
            limit.deadline = anyio.current_time() + CONNECT_S
            with limit:
                async with toolset:
                    names = [tool.name for tool in await toolset.list_tools()]
                    self.count = len(names)
                    limit.deadline = math.inf
                    # A provider refuses a request with another character in a tool's name.
                    renamed = {_clean(name): name for name in names if _clean(name) not in names}
                    named = toolset.renamed(renamed).prefixed(f"mcp__{_clean(self.name)}_")
                    self.tools = GatedTools(named, self._rt)
                    self.settled.set()
                    await until.wait()
            if limit.cancelled_caught:
                ended = "the session ended before it answered"
                self.problem = (
                    ended if until.is_set() else f"it did not answer within {CONNECT_S:g} s"
                )
        except Exception as exc:
            log.info("the MCP server %s failed", self.name, exc_info=True)
            self.problem = str(exc) or type(exc).__name__
        finally:
            self.tools = None
            self.settled.set()
