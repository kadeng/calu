"""How calu learns what the tools of a Claude Code session do: their descriptions and schemas.

Claude Code tells calu the names of its tools and nothing about them. But it has to send every
definition to its model. So calu starts it once more in an empty session and reads them there:

    sent    claude -p x ──POST /v1/messages {tools: [...]}──► an endpoint of calu on 127.0.0.1
            Exact, and no model is called: calu takes the list and ends the process. Claude Code
            gets a made-up token, so the user's login is not used. The connectors of claude.ai
            need that login and are missing.

    asked   claude -p "report the definition of ..." ──► the model, with the user's login
            For a tool that `sent` does not have. The model copies the definition into a JSON
            schema, so it may contain mistakes (`ToolDefinition.copied`). It costs about a cent.

Both sessions start the MCP servers of the user's configuration a second time, for a few seconds.

The agent runs as the same user as this second Claude Code. A command of it that watches for the
private settings file during these seconds could read the address and hand calu a made-up list.
A tool's description can also talk the copying model round. Neither is prevented here: the
checker gets every description as an unchecked claim.
"""

import json
import logging
import os
import secrets
import signal
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import anyio
from anyio.abc import Process, SocketStream
from anyio.streams.buffered import BufferedByteReceiveStream
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookContext,
    HookInput,
    HookJSONOutput,
    HookMatcher,
    ResultMessage,
)

from calu.harness.api import ToolDefinition

log = logging.getLogger(__name__)

SENT_TIMEOUT_S = 30.0
"""How long `sent` waits. Claude Code sends its first request when its MCP servers have started
or failed; without a slow one that takes about two seconds."""

ASKED_TIMEOUT_S = 30.0
"""How long `asked` waits for the model's answer (measured: 7 s)."""

ASKED_MODEL = "haiku"
"""The model that copies a definition."""

CLOSE_WAIT_S = 5.0
"""How long the end of a second Claude Code may take before it is killed."""

MAX_HEAD, MAX_BODY = 64 * 1024, 64 * 1024 * 1024
"""The most bytes of the head and the body of a request that the endpoint reads."""

ANSWER = {
    "type": "object",
    "properties": {
        "tools": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "input_schema": {"type": "object"},
                },
                "required": ["name", "description", "input_schema"],
            },
        }
    },
    "required": ["tools"],
}
"""The schema of the answer `asked` wants."""

QUESTION = (
    "Report the definition of the tool `{name}` exactly as it was given to you. If it is not "
    'loaded, load it with ToolSearch (query "select:{name}"). Do not call the tool itself. Copy '
    "its description word for word and its input schema completely; do not shorten, explain or "
    "invent anything. If there is no such tool, report an empty list."
)
"""What `asked` asks."""


def parsed(tools: object, copied: bool = False) -> dict[str, ToolDefinition]:
    """Read a list of tool definitions as the Messages API has them.

    Args:
        tools: The list. An entry without a name, and anything of another shape, is left out.
        copied: Whether a model wrote the list down.

    Returns:
        The definitions by tool name.
    """
    found = {}
    for tool in tools if isinstance(tools, list) else []:
        if isinstance(tool, dict) and isinstance(name := tool.get("name"), str) and name:
            schema = tool.get("input_schema")
            found[name] = ToolDefinition(
                description=str(tool.get("description") or ""),
                input_schema=schema if isinstance(schema, dict) else {},
                copied=copied,
            )
    return found


class _Endpoint:
    """The endpoint that takes the tools out of Claude Code's first request with tools.

    It refuses every request with status 400. The address holds a random part, so that a program
    that does not know it cannot hand calu made-up definitions. A program of the same user can
    read it from the settings file (see the module docstring).
    """

    def __init__(self) -> None:
        """Start without tools."""
        self.secret = secrets.token_urlsafe(24)
        self.tools: dict[str, ToolDefinition] = {}
        self.got = anyio.Event()

    async def answer(self, stream: SocketStream) -> None:
        """Read one request, keep its tools and refuse it. A broken request is dropped.

        Args:
            stream: The connection; it is closed at the end.
        """
        async with stream:
            reader = BufferedByteReceiveStream(stream)
            try:
                head = (await reader.receive_until(b"\r\n\r\n", MAX_HEAD)).decode("latin-1")
                target = head.split(" ", 2)[1]
                sizes = [
                    int(line.partition(":")[2])
                    for line in head.split("\r\n")
                    if line.lower().startswith("content-length:")
                ]
                if sizes and 0 < sizes[0] <= MAX_BODY:
                    body = json.loads(await reader.receive_exactly(sizes[0]))
                    ours = target.startswith(f"/{self.secret}/")
                    if ours and isinstance(body, dict) and (tools := parsed(body.get("tools"))):
                        self.tools = self.tools or tools
                        self.got.set()
                await stream.send(b"HTTP/1.1 400 Bad Request\r\ncontent-length: 0\r\n\r\n")
            except (
                anyio.IncompleteRead,
                anyio.DelimiterNotFound,
                anyio.BrokenResourceError,
                anyio.EndOfStream,
                ValueError,
                IndexError,
            ) as exc:
                log.debug("a request to the tool endpoint could not be read: %r", exc)


def _settings(address: str) -> str:
    """Return the settings document of the session that `sent` starts.

    Claude Code gets the address from here and not from its environment: these settings go before
    those of the user and the project, which may name a gateway or a cloud provider, and an
    argument would show the secret in the process list.

    Args:
        address: The endpoint's address.

    Returns:
        The JSON document: no hook runs, and the model's address is `address`.
    """
    env = {
        "ANTHROPIC_BASE_URL": address,
        "ANTHROPIC_AUTH_TOKEN": "calu-reads-the-tools",
        "CLAUDE_CODE_USE_BEDROCK": "0",
        "CLAUDE_CODE_USE_VERTEX": "0",
        "CLAUDE_CODE_USE_FOUNDRY": "0",
        # With the tool search Claude Code sends the definitions only on demand.
        "ENABLE_TOOL_SEARCH": "false",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    return json.dumps({"disableAllHooks": True, "env": env})


@asynccontextmanager
async def _process(
    argv: Sequence[str], workspace: Path, env: dict[str, str]
) -> AsyncGenerator[Process]:
    """Run a program without input and output for the length of the block, then end it.

    It is ended together with the programs it started, such as MCP servers.

    Args:
        argv: The program and its arguments.
        workspace: Its working directory.
        env: Its whole environment.

    Yields:
        The running program.

    Raises:
        OSError: If it cannot be started.
    """
    null = subprocess.DEVNULL
    process = await anyio.open_process(
        argv,
        stdin=null,
        stdout=null,
        stderr=null,
        cwd=workspace,
        env=env,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        with anyio.CancelScope(shield=True):
            with suppress(ProcessLookupError):
                process.terminate()
            with anyio.move_on_after(CLOSE_WAIT_S):
                await process.wait()
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)  # whatever is left of its session
            await process.wait()


async def sent(
    program: str, workspace: Path, env: Mapping[str, str], sources: Sequence[str] | None
) -> dict[str, ToolDefinition]:
    """Read every tool definition Claude Code sends from this directory (see the module docstring).

    Side effects: listens on a free port of 127.0.0.1, writes a private temporary file, and runs
    Claude Code without hooks until its first request, which starts its MCP servers.

    Args:
        program: Claude Code's executable, or calu's launcher.
        workspace: The project directory.
        env: Changes to this process's environment, as the session's Claude Code gets them.
        sources: The settings files Claude Code reads (`claude.setting_sources`).

    Returns:
        The definitions by tool name; {} if none came within `SENT_TIMEOUT_S` or before Claude
        Code ended.

    Raises:
        OSError: If the port cannot be opened.
        ExceptionGroup: With the `OSError` in it, if the file or the program cannot be opened.
    """
    endpoint = _Endpoint()
    listener = await anyio.create_tcp_listener(local_host="127.0.0.1", local_port=0)
    async with listener, anyio.create_task_group() as tasks:
        port = listener.extra(anyio.abc.SocketAttribute.local_port)
        tasks.start_soon(listener.serve, endpoint.answer)
        with tempfile.TemporaryDirectory(prefix="claude-") as private:
            settings = Path(private) / "settings.json"
            settings.write_text(
                _settings(f"http://127.0.0.1:{port}/{endpoint.secret}"), encoding="utf-8"
            )
            argv = [program, "-p", "x", "--no-session-persistence", "--settings", str(settings)]
            if sources is not None:
                argv += ["--setting-sources", ",".join(sources)]
            whole = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"} | dict(env)
            async with _process(argv, workspace, whole) as process:
                with anyio.move_on_after(SENT_TIMEOUT_S) as wait:

                    async def ended() -> None:
                        """Stop waiting when Claude Code ended by itself."""
                        await process.wait()
                        wait.cancel()

                    tasks.start_soon(ended)
                    await endpoint.got.wait()
        tasks.cancel_scope.cancel()
    return endpoint.tools


async def _only_the_search(
    given: HookInput, _tool_use_id: str | None, _context: HookContext
) -> HookJSONOutput:
    """Allow the tools that `asked` needs and refuse every other call (a PreToolUse hook).

    Args:
        given: The hook's input.
        _tool_use_id: Unused.
        _context: Unused.

    Returns:
        "allow" for the tool search and the structured answer, else "deny".
    """
    free = given.get("tool_name") in ("ToolSearch", "StructuredOutput")
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if free else "deny",
            "permissionDecisionReason": "" if free else "Only report the definition.",
        }
    }


async def asked(
    name: str,
    program: str | None,
    workspace: Path,
    env: Mapping[str, str],
    sources: Sequence[str] | None,
) -> dict[str, ToolDefinition]:
    """Let Claude Code's model copy the definition of one tool (see the module docstring).

    Side effects: runs Claude Code with the user's login and settings, but without the user's
    hooks. That starts its MCP servers and calls the model `ASKED_MODEL`. No tool but the tool
    search runs.

    Args:
        name: The tool.
        program: Claude Code's executable or calu's launcher; None lets the SDK find it.
        workspace: The project directory.
        env: Changes to this process's environment, as the session's Claude Code gets them.
        sources: The settings files Claude Code reads (`claude.setting_sources`).

    Returns:
        {`name`: its definition}, or {} if there was no answer about it within `ASKED_TIMEOUT_S`.

    Raises:
        claude_agent_sdk.ClaudeSDKError: If Claude Code cannot be started or fails.
    """
    options = ClaudeAgentOptions(
        cwd=str(workspace),
        cli_path=program,
        model=ASKED_MODEL,
        max_turns=8,
        setting_sources=sources,  # type: ignore[arg-type]
        # The user's hooks; the one below still runs (measured with CLI 2.1.352).
        settings=json.dumps({"disableAllHooks": True}),
        env=dict(env),
        output_format={"type": "json_schema", "schema": ANSWER},
        extra_args={"no-session-persistence": None},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[_only_the_search])]},
    )
    answer: Any = None
    client = ClaudeSDKClient(options)
    try:
        with anyio.move_on_after(ASKED_TIMEOUT_S):
            await client.connect()
            await client.query(QUESTION.format(name=name))
            async for message in client.receive_response():
                if isinstance(message, ResultMessage):
                    answer = message.structured_output
    finally:
        with anyio.CancelScope(shield=True), anyio.move_on_after(CLOSE_WAIT_S):
            await client.disconnect()
    found = parsed(answer.get("tools") if isinstance(answer, dict) else None, copied=True)
    return {name: found[name]} if name in found else {}
