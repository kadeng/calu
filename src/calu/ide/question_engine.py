"""The read-only Claude Code session that answers code questions (requirement 87).

`calu.ide.question` decides what such a session may do and runs one per thread of the
editor; this module is the session itself, on the Agent SDK. It is imported with the first
question, so `calu ide` starts without the SDK.

    open_session ──► ClaudeSDKClient(question_options(...)) ──► Claude Code
                       tools: Read, Grep, Glob                    │ every tool call
                       mcp server "editor": the lookups           ▼
                       no settings file, no other MCP server,    PreToolUse hook: refusal()
                       no transcript

The session cannot write, run a program or reach the network: the layers that see to it are
listed at `question_options`.
"""

import logging
import os
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    CLINotFoundError,
    HookMatcher,
    ResultMessage,
    SdkMcpTool,
    StreamEvent,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)
from claude_agent_sdk.types import PermissionResultDeny, ToolPermissionContext

from calu.config import claude_cli_path
from calu.ide.question import (
    BRIEFING,
    LOOKUP_SERVER,
    LOOKUPS,
    NEVER_TOOLS,
    READ_ONLY,
    READ_TOOLS,
    Answer,
    Engine,
    Lookup,
    LookupFailed,
    LookupKind,
    QuestionFailed,
    QuestionStopped,
    Tell,
    lookup_params,
    lookup_schema,
    question_env,
    refusal,
    render_lookup,
    status_of,
)

log = logging.getLogger(__name__)

HOOK_TIMEOUT_S = 30.0
"""How long Claude Code waits for the PreToolUse hook, which only compares paths."""

MAX_TURNS = 60
"""How many model turns one answer may take, tool calls included."""

TEXT_INTERVAL_S = 0.25
"""The shortest time between two reports of the answer so far."""

CLOSE_WAIT_S = 5.0
"""How long the end of a session waits for Claude Code to stop."""

NOT_INSTALLED = "Claude Code was not found. Install it, or name its executable in CALU_CLAUDE_PATH."
"""What the user reads when the session cannot start for lack of `claude`."""

NOT_STARTED = (
    "Claude Code could not be started ({error}). If it is not logged in for this user, run "
    "`claude` in a terminal once and log in."
)
"""What the user reads when the session does not start for another reason."""


def lookup_tools(project: Path, lookup: Lookup) -> list[SdkMcpTool[Any]]:
    """Make the MCP tools through which a session asks the editor's language features.

    Each tool checks its input (`lookup_params`: the path must be inside the project), asks
    the editor through `lookup`, and returns the result as text (`render_lookup`). A refused
    input and a lookup without a result come back as an error result the model can read.

    Args:
        project: The project directory.
        lookup: Asks the editor: (kind, parameters) -> result.

    Returns:
        One tool per entry of `LOOKUPS`.
    """

    def make(kind: LookupKind) -> SdkMcpTool[Any]:
        """Make the tool of one lookup.

        Args:
            kind: The lookup.

        Returns:
            The tool.
        """

        @tool(kind.name, kind.description, lookup_schema(kind))
        async def run(args: dict[str, Any]) -> dict[str, Any]:
            """Ask the editor for this lookup.

            Args:
                args: The tool's input.

            Returns:
                The MCP tool result: the lookup's text, or the reason it failed with
                `is_error`.
            """
            try:
                result = await lookup(kind.name, lookup_params(kind, args, project))
            except LookupFailed as failed:
                return {"content": [{"type": "text", "text": str(failed)}], "is_error": True}
            return {"content": [{"type": "text", "text": render_lookup(result)}]}

        return run

    return [make(kind) for kind in LOOKUPS]


def question_options(
    project: Path, model: str, effort: str | None, lookup: Lookup | None
) -> ClaudeAgentOptions:
    """Build the options of a read-only session.

    What keeps the session from writing, running a program or reaching the network:

    - `tools`: Claude Code has only `READ_TOOLS` as built-in tools.
    - `disallowed_tools`: `NEVER_TOOLS` are named once more.
    - The PreToolUse hook answers every call from `calu.ide.question.refusal`: "allow" for
      the read tools and the lookups on paths inside the project, "deny" for everything else.
    - `permission_mode` "dontAsk" and no `allowed_tools`: nothing is approved in advance, so
      a call the hook did not allow is denied, also if the hook should fail.
    - `can_use_tool` denies whatever still asks.
    - `setting_sources` empty and `strict_mcp_config`: no settings file is read, so no hook,
      plugin, skill or MCP server of the user or the project is loaded.

    The session keeps no transcript (`--no-session-persistence`), and its environment holds
    no provider key of the checkers and, with a subscription login, no Anthropic key
    (`calu.ide.question.question_env`).

    Side effect: reads Claude Code's credentials file, to see whether the user has a
    subscription login.

    Args:
        project: The project directory: the session's working directory and the only place
            it reads.
        model: Claude Code's model alias or id.
        effort: The reasoning effort, or None for Claude Code's default.
        lookup: Asks the editor for a lookup; None gives the session no lookup tools.

    Returns:
        The options.
    """
    lookups = lookup is not None

    async def pre_tool_use(input_data: Any, tool_use_id: str | None, context: Any) -> dict:
        """PreToolUse hook: allow a call `refusal` has nothing against, deny every other.

        Args:
            input_data: The hook input (`tool_name`, `tool_input`).
            tool_use_id: The id of the tool call (unused).
            context: The SDK's hook context (unused).

        Returns:
            The hook output with `permissionDecision` "allow", or "deny" and the reason.
        """
        tool_input = input_data.get("tool_input")
        reason = refusal(
            str(input_data.get("tool_name") or ""),
            tool_input if isinstance(tool_input, dict) else {},
            project,
            lookups,
        )
        output: dict[str, Any] = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if reason is None else "deny",
        }
        if reason is not None:
            output["permissionDecisionReason"] = reason
        return {"hookSpecificOutput": output}

    async def can_use_tool(
        tool_name: str, tool_input: dict[str, Any], context: ToolPermissionContext
    ) -> PermissionResultDeny:
        """Deny a tool call Claude Code asks about: nobody answers questions here.

        Args:
            tool_name: The tool (unused).
            tool_input: Its input (unused).
            context: The SDK's permission context (unused).

        Returns:
            The denial, with `READ_ONLY` as its message.
        """
        return PermissionResultDeny(message=READ_ONLY)

    servers: dict[str, Any] = {}
    if lookup is not None:
        servers[LOOKUP_SERVER] = create_sdk_mcp_server(
            LOOKUP_SERVER, tools=lookup_tools(project, lookup)
        )
    return ClaudeAgentOptions(
        cwd=str(project),
        model=model,
        effort=effort,  # type: ignore[arg-type]
        cli_path=claude_cli_path(),
        tools=list(READ_TOOLS),
        disallowed_tools=list(NEVER_TOOLS),
        permission_mode="dontAsk",
        can_use_tool=can_use_tool,
        hooks={
            "PreToolUse": [
                HookMatcher(
                    matcher=None,
                    hooks=[pre_tool_use],  # type: ignore[list-item]
                    timeout=HOOK_TIMEOUT_S,
                )
            ]
        },
        system_prompt={"type": "preset", "preset": "claude_code", "append": BRIEFING},
        setting_sources=[],
        mcp_servers=servers,
        strict_mcp_config=True,
        env=question_env(os.environ, Path.home()),
        extra_args={"no-session-persistence": None},
        include_partial_messages=True,
        max_turns=MAX_TURNS,
    )


class ClaudeEngine:
    """A connected read-only session (`calu.ide.question.Engine`)."""

    def __init__(self, client: ClaudeSDKClient) -> None:
        """Take the connected client.

        Args:
            client: The SDK client of the session.
        """
        self._client = client
        self._stopped = False

    async def ask(self, prompt: str, tell: Tell) -> Answer:
        """Send one question and follow Claude Code's messages until its answer is complete.

        Side effects: `tell` gets a "status" for every tool call and, at most every
        `TEXT_INTERVAL_S`, a "text" with the text of the message being written.

        Args:
            prompt: The question, with the place it is about.
            tell: Receives the progress.

        Returns:
            The answer: Claude Code's result text, the model, the duration and the cost.

        Raises:
            QuestionFailed: If Claude Code reports an error (its message, e.g. that it is
                not logged in), fails, or ends without a result.
            QuestionStopped: If `interrupt` ended the answer.
        """
        self._stopped = False
        text, model, told_at = "", "", 0.0
        try:
            await self._client.query(prompt)
            async for message in self._client.receive_response():
                if isinstance(message, StreamEvent):
                    if message.parent_tool_use_id is not None:
                        continue
                    event = message.event
                    kind = event.get("type")
                    if kind == "message_start":
                        text = ""
                    delta = event.get("delta") if kind == "content_block_delta" else None
                    if isinstance(delta, dict) and delta.get("type") == "text_delta":
                        text += str(delta.get("text") or "")
                        if time.monotonic() - told_at >= TEXT_INTERVAL_S:
                            told_at = time.monotonic()
                            await tell("text", text)
                elif isinstance(message, AssistantMessage):
                    model = message.model or model
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            await tell("status", status_of(block.name, block.input))
                elif isinstance(message, ResultMessage):
                    if self._stopped:
                        raise QuestionStopped()
                    if message.is_error:
                        raise QuestionFailed(message.result or f"Claude Code: {message.subtype}")
                    return Answer(
                        message.result or text,
                        model,
                        message.duration_ms,
                        message.total_cost_usd,
                    )
        except ClaudeSDKError as error:
            if self._stopped:
                raise QuestionStopped() from error
            raise QuestionFailed(f"Claude Code failed ({error}).") from error
        if self._stopped:
            raise QuestionStopped()
        raise QuestionFailed("Claude Code ended without an answer.")

    async def interrupt(self) -> None:
        """Interrupt the answer that is being written; `ask` then raises `QuestionStopped`.

        Raises:
            claude_agent_sdk.ClaudeSDKError: If Claude Code cannot be reached.
        """
        self._stopped = True
        await self._client.interrupt()


@asynccontextmanager
async def open_session(
    project: Path, model: str, effort: str | None, lookup: Lookup | None
) -> AsyncGenerator[Engine]:
    """Start a read-only Claude Code session, give its engine, and end it at the exit.

    Side effects: starts Claude Code as this process's user with `question_options`. At the
    exit it is stopped, also when the caller was cancelled; the stop waits at most
    `CLOSE_WAIT_S`.

    Args:
        project: The project directory.
        model: Claude Code's model alias or id.
        effort: The reasoning effort, or None for Claude Code's default.
        lookup: Asks the editor for a lookup; None gives the session no lookup tools.

    Yields:
        The engine of the running session.

    Raises:
        QuestionFailed: If Claude Code is not installed or cannot be started.
    """
    client = ClaudeSDKClient(options=question_options(project, model, effort, lookup))
    try:
        await client.connect()
    except CLINotFoundError as error:
        raise QuestionFailed(NOT_INSTALLED) from error
    except ClaudeSDKError as error:
        raise QuestionFailed(NOT_STARTED.format(error=error)) from error
    try:
        yield ClaudeEngine(client)
    finally:
        with anyio.CancelScope(shield=True), anyio.move_on_after(CLOSE_WAIT_S):
            try:
                await client.disconnect()
            except Exception:
                log.warning("ending a question session failed", exc_info=True)
