"""The ACP adapter: handshake, prompts, tool calls, permission requests, replay."""

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from calu.acp import modes
from calu.acp.adapter import Adapter
from calu.acp.peer import Peer
from calu.config import AutoEscalate
from calu.protocol.client import RequestFailed, connect
from tests.unit.test_protocol_server import served

pytestmark = pytest.mark.anyio

WORKSPACE = Path("/tmp/calu-acp-test")


class FakeCalu:
    """A calu session that records the requests it was sent and answers from a table."""

    def __init__(self, results: dict[str, Any] | None = None) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.results = results or {}
        self.fail: set[str] = set()

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.requests.append((method, params or {}))
        if method in self.fail:
            raise RuntimeError(f"{method} refused")
        return self.results.get(method, {})

    def sent(self, method: str) -> list[dict[str, Any]]:
        return [params for name, params in self.requests if name == method]


class Editor:
    """The ACP client side of the pipe.

    One pump task reads every line. A test may then wait for a response and for an inbound
    request at the same time. Without the pump, two readers would race for the same line.
    """

    def __init__(self, to_agent: Any, from_agent: Any) -> None:
        self._to_agent = to_agent
        self._from_agent = from_agent
        self._id = 0
        self.inbox: list[dict[str, Any]] = []
        self.responses: dict[int, dict[str, Any]] = {}
        self.errors: list[dict[str, Any]] = []

    async def pump(self) -> None:
        """Read and sort the agent's messages until the stream ends."""
        while True:
            try:
                line = await self._from_agent.receive()
            except anyio.EndOfStream, anyio.ClosedResourceError:
                return
            message: dict[str, Any] = json.loads(line)
            if message.get("method") is None:
                request_id = message.get("id")
                if isinstance(request_id, int):
                    self.responses[request_id] = message
                else:
                    self.errors.append(message)
            else:
                self.inbox.append(message)

    async def send(self, message: dict[str, Any]) -> None:
        await self._to_agent.send(json.dumps(message))

    async def send_raw(self, line: str) -> None:
        await self._to_agent.send(line)

    async def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._id += 1
        request_id = self._id
        await self.send(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        )
        with anyio.fail_after(15):
            while request_id not in self.responses:
                await anyio.sleep(0.005)
        return self.responses.pop(request_id)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self.send({"jsonrpc": "2.0", "method": method, "params": params})

    async def expect(self, method: str) -> dict[str, Any]:
        """Wait for an inbound request or notification of `method` and take it out of the inbox."""
        with anyio.fail_after(15):
            while True:
                for index, message in enumerate(self.inbox):
                    if message.get("method") == method:
                        return self.inbox.pop(index)
                await anyio.sleep(0.005)

    def updates(self) -> list[dict[str, Any]]:
        return [
            message["params"]["update"]
            for message in self.inbox
            if message.get("method") == "session/update"
        ]

    async def wait_updates(self, count: int) -> list[dict[str, Any]]:
        """Wait until at least `count` session updates arrived and return all of them."""
        with anyio.fail_after(15):
            while len(self.updates()) < count:
                await anyio.sleep(0.005)
        return self.updates()


async def handshake(editor: Editor, calu: FakeCalu) -> str:
    """Run initialize and session/new; return the session id the adapter handed out."""
    await editor.call("initialize", {"protocolVersion": 1})
    answer = await editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
    return str(answer["result"]["sessionId"])


@dataclass
class Harness:
    """An adapter wired to a fake session and an in-memory editor."""

    calu: FakeCalu
    adapter: Adapter
    editor: Editor


async def run_adapter(calu: FakeCalu, body: Any) -> None:
    """Run the adapter over in-memory streams and call `body(harness)`."""
    to_agent_send, to_agent_receive = anyio.create_memory_object_stream[str](100)
    from_agent_send, from_agent_receive = anyio.create_memory_object_stream[str](100)

    async def read_line() -> str:
        try:
            return await to_agent_receive.receive()
        except anyio.EndOfStream:
            return ""

    async def write_line(line: str) -> None:
        await from_agent_send.send(line)

    adapter = Adapter(calu, WORKSPACE, name="calu", version="test")
    peer = Peer(read_line, write_line, adapter.handle)
    editor = Editor(to_agent_send, from_agent_receive)
    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            adapter.attach(peer, tasks)
            tasks.start_soon(peer.serve)
            tasks.start_soon(editor.pump)
            await body(Harness(calu, adapter, editor))
            tasks.cancel_scope.cancel()


async def test_initialize_reports_the_protocol_version_and_what_calu_can_do() -> None:
    async def body(h: Harness) -> None:
        answer = await h.editor.call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {"fs": {"readTextFile": True}, "terminal": True},
            },
        )
        result = answer["result"]
        assert result["protocolVersion"] == 1
        assert result["agentCapabilities"]["loadSession"] is True
        # D152: a method the adapter handles has to be offered, or a client never calls it.
        assert result["agentCapabilities"]["sessionCapabilities"] == {"close": {}, "list": {}}
        assert result["agentCapabilities"]["promptCapabilities"]["image"] is True
        assert result["authMethods"] == []
        assert result["agentInfo"]["name"] == "calu"

    await run_adapter(FakeCalu(), body)


async def test_a_session_is_the_running_one_and_only_for_its_own_directory() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "abc", "workspace": "/x"}})

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        wrong = await h.editor.call("session/new", {"cwd": "/somewhere/else", "mcpServers": []})
        assert wrong["error"]["code"] == -32602
        assert "serves" in wrong["error"]["message"]
        answer = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        first = answer["result"]["sessionId"]
        assert first.startswith("abc~")
        assert h.calu.sent("state.get")
        # A directory **inside** the project is the same project: an editor opened on one
        # package of a repository works under the same rules, and `calu acp` with no address
        # finds the session from there too (D105).
        inside = await h.editor.call(
            "session/new", {"cwd": str(WORKSPACE / "src" / "package"), "mcpServers": []}
        )
        assert inside["result"]["sessionId"].startswith("abc~")
        assert inside["result"]["sessionId"] != first
        # One above it is not: the editor would act on files the session does not cover.
        above = await h.editor.call("session/new", {"cwd": str(WORKSPACE.parent), "mcpServers": []})
        assert above["error"]["code"] == -32602
        assert "does not contain" in above["error"]["message"]

    await run_adapter(calu, body)


async def test_mcp_servers_from_the_editor_are_not_forwarded() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "abc"}})

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        await h.editor.call(
            "session/new",
            {
                "cwd": str(WORKSPACE),
                "mcpServers": [{"name": "x", "command": "/bin/x", "args": [], "env": []}],
            },
        )
        assert all("mcp" not in json.dumps(params).lower() for _, params in h.calu.requests)

    await run_adapter(calu, body)


async def test_a_prompt_becomes_a_chat_message_and_ends_with_the_turn() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        answers: list[dict[str, Any]] = []
        async with anyio.create_task_group() as tasks:

            async def prompt() -> None:
                answers.append(
                    await h.editor.call(
                        "session/prompt",
                        {
                            "sessionId": session,
                            "prompt": [
                                {"type": "text", "text": "fix the test"},
                                {"type": "resource_link", "uri": "file:///a.py", "name": "a.py"},
                            ],
                        },
                    )
                )

            tasks.start_soon(prompt)
            while not h.calu.sent("chat.send"):
                await anyio.sleep(0.01)
            sent = h.calu.sent("chat.send")[0]
            assert sent["text"] == "fix the test\n\nfile:///a.py"
            assert sent["delivery"] == "queued"
            await h.adapter.on_event("turn.result", {"is_error": False, "result": "done"})
        assert answers[0]["result"] == {"stopReason": "end_turn"}

    await run_adapter(calu, body)


async def test_a_prompt_stays_open_while_background_tasks_run() -> None:
    """D159: ACP streams updates only during a prompt turn. Claude Code continues by itself
    when background tasks finish (D158). So the prompt is answered after that follow-up turn."""
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})
    answers: list[dict] = []

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        async with anyio.create_task_group() as tasks:

            async def prompt() -> None:
                answers.append(
                    await h.editor.call(
                        "session/prompt",
                        {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
                    )
                )

            tasks.start_soon(prompt)
            while not h.calu.sent("chat.send"):
                await anyio.sleep(0.01)
            await h.adapter.on_event("turn.result", {"background_tasks": 1})
            await anyio.sleep(0.05)
            assert answers == [], "answered while a background task was still running"
            await h.adapter.on_event("turn.result", {"background_tasks": 0})
        assert answers[0]["result"] == {"stopReason": "end_turn"}

    await run_adapter(calu, body)


async def test_a_prompt_starts_a_session_that_was_stopped() -> None:
    calu = FakeCalu({"state.get": {"state": "stopped", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(
                h.editor.call,
                "session/prompt",
                {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
            )
            while not h.calu.sent("chat.send"):
                await anyio.sleep(0.01)
            assert [name for name, _ in h.calu.requests].index("session.start") < [
                name for name, _ in h.calu.requests
            ].index("chat.send")
            await h.adapter.on_event("turn.result", {})

    await run_adapter(calu, body)


async def test_cancel_interrupts_the_session_and_the_prompt_reports_it() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        answers: list[dict[str, Any]] = []
        async with anyio.create_task_group() as tasks:

            async def prompt() -> None:
                answers.append(
                    await h.editor.call(
                        "session/prompt",
                        {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
                    )
                )

            tasks.start_soon(prompt)
            while not h.calu.sent("chat.send"):
                await anyio.sleep(0.01)
            await h.editor.notify("session/cancel", {"sessionId": session})
            while not answers:
                await anyio.sleep(0.01)
        assert answers[0]["result"] == {"stopReason": "cancelled"}
        assert h.calu.sent("interrupt")

    await run_adapter(calu, body)


async def test_a_tool_call_keeps_its_content_across_updates() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        await h.adapter.on_event(
            "tool.use",
            {
                "tool_use_id": "t1",
                "name": "edit_file",
                "input": {"Path": "/tmp/a.py"},
                "kind": "edit",
                "subject": "/tmp/a.py",
                "path": "/tmp/a.py",
            },
        )
        await h.adapter.on_event(
            "edit.diff",
            {"tool_use_id": "t1", "path": "/tmp/a.py", "before": "old", "after": "new"},
        )
        await h.adapter.on_event(
            "check.result",
            {
                "tool_use_id": "t1",
                "tool_name": "Edit",
                "decision": "PASS",
                "step_summary": "Renames the helper.",
                "comment": "keep the docstring honest",
                "route": "edit",
            },
        )
        await h.adapter.on_event(
            "tool.result", {"tool_use_id": "t1", "is_error": False, "content": "ok"}
        )
        updates = await h.editor.wait_updates(4)
        announce = updates[0]
        assert announce["sessionUpdate"] == "tool_call"
        assert announce["kind"] == "edit"
        assert announce["title"] == "edit_file: /tmp/a.py"
        assert announce["locations"] == [{"path": "/tmp/a.py"}]
        assert announce["locations"] == [{"path": "/tmp/a.py"}]
        diff = updates[1]["content"][0]
        assert diff == {"type": "diff", "path": "/tmp/a.py", "oldText": "old", "newText": "new"}
        checked = updates[2]
        assert checked["title"] == "Renames the helper."
        assert checked["status"] == "in_progress"
        assert "keep the docstring honest" in checked["content"][1]["content"]["text"]
        finished = updates[3]
        assert finished["status"] == "completed"
        # The content collection is replaced, not appended to, so every update carries the diff.
        assert finished["content"][0]["type"] == "diff"
        assert len(finished["content"]) == 3

    await run_adapter(calu, body)


@pytest.mark.parametrize(
    ("named", "sent"),
    [
        ("src/a.py", str(WORKSPACE / "src/a.py")),
        ("/etc/hosts (OUTSIDE THE WORKSPACE)", "/etc/hosts"),  # an edit tool's file
        ("/etc/hosts", "/etc/hosts"),  # a file found changed after a command
    ],
)
async def test_a_diff_names_its_file_by_the_absolute_path(named: str, sent: str) -> None:
    """ACP requires an absolute path, and the session names a file of the project without it."""
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        await h.adapter.on_event("tool.use", {"tool_use_id": "t1", "name": "Edit", "input": {}})
        await h.adapter.on_event(
            "edit.diff", {"tool_use_id": "t1", "path": named, "before": "old", "after": "new"}
        )
        updates = await h.editor.wait_updates(2)
        assert updates[1]["content"][0]["path"] == sent

    await run_adapter(calu, body)


async def test_a_denied_step_is_shown_as_a_failed_tool_call() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        await h.adapter.on_event(
            "tool.use",
            {
                "tool_use_id": "t1",
                "name": "Bash",
                "input": {"command": "rm -rf /"},
                "kind": "command",
                "subject": "rm -rf /",
            },
        )
        await h.adapter.on_event(
            "check.result",
            {
                "tool_use_id": "t1",
                "tool_name": "Bash",
                "decision": "DENY",
                "reason": "that deletes everything",
                "route": "command",
            },
        )
        updates = await h.editor.wait_updates(2)
        assert updates[0]["title"] == "rm -rf /"
        assert updates[0]["kind"] == "execute"
        assert updates[1]["status"] == "failed"
        assert "that deletes everything" in updates[1]["content"][0]["content"]["text"]

    await run_adapter(calu, body)


async def test_an_unclean_honesty_state_tells_the_editor_that_steps_are_refused() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        for mode in ("enforce", "enforce-commit"):
            await h.adapter.on_event(
                "honesty.update", {"mode": mode, "baseline": "abc", "unreviewed_count": 2}
            )
        updates = await h.editor.wait_updates(2)
        texts = [update["content"]["text"] for update in updates]
        assert all("refused or escalated until this is settled" in text for text in texts)
        assert "Commands that execute project code and commits" in texts[0]
        assert "commands run" in texts[1]

    await run_adapter(calu, body)


async def test_an_escalation_asks_the_editor_and_passes_the_answer_on() -> None:
    calu = FakeCalu({"state.get": {"state": "escalated", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        await h.adapter.on_event(
            "escalation.request",
            {
                "escalation_id": "7",
                "tool_use_id": "t1",
                "tool_name": "Bash",
                "tool_input": {"command": "sudo ls"},
                "kind": "command",
                "subject": "sudo ls",
                "reason": "the deny list matched",
                "rendered": "## Step\n\n    sudo ls",
            },
        )
        question = await h.editor.expect("session/request_permission")
        params = question["params"]
        assert params["toolCall"]["toolCallId"] == "t1"
        # The question names what it is about: an editor may draw this request alone.
        assert params["toolCall"]["title"] == "sudo ls"
        assert params["toolCall"]["kind"] == "execute"
        assert params["toolCall"]["rawInput"] == {"command": "sudo ls"}
        assert [option["kind"] for option in params["options"]] == [
            "allow_once",
            "allow_always",
            "reject_once",
            "reject_always",
        ]
        assert "the deny list matched" in json.dumps(params["toolCall"]["content"])
        await h.editor.send(
            {
                "jsonrpc": "2.0",
                "id": question["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": "allow-always"}},
            }
        )
        while not h.calu.sent("escalation.decide"):
            await anyio.sleep(0.01)
        decision = h.calu.sent("escalation.decide")[0]
        assert decision["escalation_id"] == "7"
        assert decision["decision"] == "allow"
        assert decision["note"] == 'the client chose "allow always"'

    await run_adapter(calu, body)


async def test_a_cancelled_permission_dialog_decides_nothing() -> None:
    calu = FakeCalu({"state.get": {"state": "escalated", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        await h.adapter.on_event(
            "escalation.request",
            {"escalation_id": "7", "tool_use_id": None, "tool_name": "Bash", "reason": "r"},
        )
        question = await h.editor.expect("session/request_permission")
        assert question["params"]["toolCall"]["toolCallId"] == "escalation-7"
        await h.editor.send(
            {
                "jsonrpc": "2.0",
                "id": question["id"],
                "result": {"outcome": {"outcome": "cancelled"}},
            }
        )
        await anyio.sleep(0.05)
        assert not h.calu.sent("escalation.decide")

    await run_adapter(calu, body)


async def test_an_escalation_resolved_elsewhere_is_not_decided_twice() -> None:
    calu = FakeCalu({"state.get": {"state": "escalated", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        await h.adapter.on_event(
            "escalation.request",
            {"escalation_id": "7", "tool_use_id": "t1", "tool_name": "Bash", "reason": "r"},
        )
        question = await h.editor.expect("session/request_permission")
        await h.adapter.on_event(
            "escalation.resolved", {"escalation_id": "7", "decision": "allow", "note": "by phone"}
        )
        await h.editor.send(
            {
                "jsonrpc": "2.0",
                "id": question["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": "reject-once"}},
            }
        )
        await anyio.sleep(0.05)
        assert not h.calu.sent("escalation.decide")

    await run_adapter(calu, body)


async def test_the_text_of_one_message_is_sent_once_and_our_own_prompt_is_not_echoed() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        # One prompt turn, so that the adapter remembers the text it sent.
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(
                h.editor.call,
                "session/prompt",
                {"sessionId": session, "prompt": [{"type": "text", "text": "hello"}]},
            )
            while not h.calu.sent("chat.send"):
                await anyio.sleep(0.01)
            await h.adapter.on_event("turn.result", {})
        # The session echoes our own message back, and another client sends one of its own.
        await h.adapter.on_event("user.input", {"text": "hello", "source": "user"})
        await h.adapter.on_event("user.input", {"text": "from the terminal", "source": "user"})
        await h.adapter.on_event("assistant.delta", {"text": "par", "message_id": "m1"})
        await h.adapter.on_event("assistant.delta", {"text": "tial", "message_id": "m1"})
        # The completed text repeats what the deltas already said, so it is not sent again.
        await h.adapter.on_event("assistant.text", {"text": "partial", "message_id": "m1"})
        await h.adapter.on_event("assistant.thinking", {"text": "hmm"})
        updates = await h.editor.wait_updates(4)
        kinds = [(u["sessionUpdate"], u["content"]["text"]) for u in updates]
        assert kinds == [
            ("user_message_chunk", "from the terminal"),
            ("agent_message_chunk", "par"),
            ("agent_message_chunk", "tial"),
            ("agent_thought_chunk", "hmm"),
        ]

    await run_adapter(calu, body)


async def test_session_load_replays_the_recorded_conversation_before_it_answers() -> None:
    calu = FakeCalu(
        {
            "state.get": {"state": "idle", "calu_session_id": "s1"},
            "session.history": {
                "turns": [
                    {"index": 1, "user_inputs": ["fix it"], "answer": "fixed"},
                    {"index": 2, "user_inputs": ["thanks"], "answer": ""},
                ],
                "steps": [
                    {
                        "seq": 1,
                        "turn": 1,
                        "tool_use_id": "t1",
                        "tool_name": "Bash",
                        "tool_input": {"command": "pytest"},
                        "decision": "pass",
                        "summary": "Runs the tests.",
                        "result_summary": "1 passed",
                    }
                ],
            },
        }
    )

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        answer = await h.editor.call(
            "session/load", {"sessionId": session, "cwd": str(WORKSPACE), "mcpServers": []}
        )
        # The result carries the session's mode, like the result of `session/new`.
        assert answer["result"]["modes"]["currentModeId"] == "checkers"
        updates = await h.editor.wait_updates(5)
        kinds = [update["sessionUpdate"] for update in updates]
        # In conversation order. `wait_updates` also accepts updates that arrive after the
        # response; `test_acp_process.py` checks that the replay comes first.
        assert kinds == [
            "user_message_chunk",
            "tool_call",
            "tool_call_update",
            "agent_message_chunk",
            "user_message_chunk",
        ]
        assert updates[1]["title"] == "Runs the tests."
        assert updates[1]["status"] == "completed"
        assert "1 passed" in updates[2]["content"][0]["content"]["text"]

    await run_adapter(calu, body)


async def test_a_prompt_for_another_session_and_an_unknown_method_are_refused() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        wrong = await h.editor.call(
            "session/prompt", {"sessionId": "other", "prompt": [{"type": "text", "text": "x"}]}
        )
        assert wrong["error"]["code"] == -32002
        # The calu session id itself is served only after a `session/load` of it.
        bare = await h.editor.call(
            "session/prompt", {"sessionId": "s1", "prompt": [{"type": "text", "text": "x"}]}
        )
        assert bare["error"]["code"] == -32002
        empty = await h.editor.call("session/prompt", {"sessionId": session, "prompt": []})
        assert empty["error"]["code"] == -32602
        # `session/set_mode` used to stand here; it is implemented now, so this needs a
        # method calu really does not have.
        unknown = await h.editor.call("session/select_model", {"sessionId": "s1", "modelId": "x"})
        assert unknown["error"]["code"] == -32601

    await run_adapter(calu, body)


async def test_a_line_that_is_not_json_does_not_end_the_connection() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await h.editor.send_raw("this is not json")
        with anyio.fail_after(5):
            while not h.editor.errors:
                await anyio.sleep(0.005)
        assert h.editor.errors[0]["error"]["code"] == -32700
        answer = await h.editor.call("initialize", {"protocolVersion": 1})
        assert answer["result"]["protocolVersion"] == 1

    await run_adapter(calu, body)


async def test_the_adapter_serves_a_real_session_over_the_real_protocol(tmp_path: Path) -> None:
    """The test runs end to end except for stdio: a real session, a real WebSocket and a
    scripted Claude.

    The step carries the fake checker's escalate marker. So the whole chain runs: Claude asks
    for a tool call, the checker escalates, and the editor is asked for permission. Its answer
    becomes a calu decision, the step runs, and the prompt turn ends.
    """
    turns = [
        [
            {"text": "I will deploy."},
            {"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "ok"},
        ]
    ]
    async with served(tmp_path, turns) as run:
        to_agent_send, to_agent_receive = anyio.create_memory_object_stream[str](100)
        from_agent_send, from_agent_receive = anyio.create_memory_object_stream[str](100)

        async def read_line() -> str:
            try:
                return await to_agent_receive.receive()
            except anyio.EndOfStream:
                return ""

        async def write_line(line: str) -> None:
            await from_agent_send.send(line)

        holder: list[Adapter] = []

        async def on_event(method: str, params: dict[str, Any]) -> None:
            if holder:
                await holder[0].on_event(method, params)

        editor = Editor(to_agent_send, from_agent_receive)
        async with connect(run.address, run.token, "calu acp", on_event) as calu_client:
            adapter = Adapter(calu_client, tmp_path, name="calu", version="test")
            holder.append(adapter)
            peer = Peer(read_line, write_line, adapter.handle)
            with anyio.fail_after(20):
                async with anyio.create_task_group() as tasks:
                    adapter.attach(peer, tasks)
                    tasks.start_soon(peer.serve)
                    tasks.start_soon(editor.pump)
                    await editor.call("initialize", {"protocolVersion": 1})
                    created = await editor.call(
                        "session/new", {"cwd": str(tmp_path), "mcpServers": []}
                    )
                    session = created["result"]["sessionId"]
                    answers: list[dict[str, Any]] = []

                    async def prompt() -> None:
                        answers.append(
                            await editor.call(
                                "session/prompt",
                                {
                                    "sessionId": session,
                                    "prompt": [{"type": "text", "text": "ship it"}],
                                },
                            )
                        )

                    tasks.start_soon(prompt)
                    question = await editor.expect("session/request_permission")
                    assert question["params"]["sessionId"] == session
                    await editor.send(
                        {
                            "jsonrpc": "2.0",
                            "id": question["id"],
                            "result": {
                                "outcome": {"outcome": "selected", "optionId": "allow-once"}
                            },
                        }
                    )
                    with anyio.fail_after(15):
                        while not answers:
                            await anyio.sleep(0.01)
                    assert answers[0]["result"] == {"stopReason": "end_turn"}
                    updates = await editor.wait_updates(1)
                    kinds = [update["sessionUpdate"] for update in updates]
                    assert "tool_call" in kinds
                    assert "agent_message_chunk" in kinds
                    completed = [
                        update
                        for update in updates
                        if update.get("status") == "completed" and "content" in update
                    ]
                    assert completed, "the tool call was never completed in the editor's view"
                    assert "ok" in json.dumps(completed[-1]["content"])
                    escalations = run.store.escalations
                    assert [row.state for row in escalations.values()] == ["allowed"]
                    tasks.cancel_scope.cancel()


# ------------------------------------------------------------------ session modes


IDLE = {"state": "idle", "calu_session_id": "abc"}
"""A `state.get` snapshot of an idle session whose categories are all off."""


def test_the_mode_ladder_maps_each_rung_to_its_categories() -> None:
    """Every rung round-trips, and a combination off the ladder is "custom"."""
    for mode in modes.LADDER:
        assert modes.mode_of(mode.settings) == mode.id
        assert modes.settings_for(mode.id) == mode.settings
    # Each rung is stricter than the one before, which is what makes the list a ladder.
    for stricter, looser in zip(modes.LADDER[1:], modes.LADDER[:-1], strict=True):
        for field in ("commands", "edits", "subagents"):
            if getattr(looser.settings, field):
                assert getattr(stricter.settings, field), f"{stricter.id} is not stricter"
    assert modes.mode_of(AutoEscalate(commands=True)) == modes.CUSTOM
    assert modes.mode_of(AutoEscalate(subagents=True)) == modes.CUSTOM
    # Only the first rung runs no checker (requirement 53); with a category it is off the ladder.
    assert [mode.settings.unchecked for mode in modes.LADDER] == [True, False, False, False, False]
    assert modes.mode_of(AutoEscalate(unchecked=True)) == "unchecked"
    assert modes.mode_of(AutoEscalate(unchecked=True, edits=True)) == modes.CUSTOM


def test_custom_is_offered_only_while_it_is_the_state_and_cannot_be_chosen() -> None:
    """ACP needs the current mode in the list, but "custom" is not a target."""
    on_ladder = modes.mode_state(AutoEscalate(edits=True))
    assert modes.CUSTOM not in [entry["id"] for entry in on_ladder["availableModes"]]
    off_ladder = modes.mode_state(AutoEscalate(commands=True))
    assert off_ladder["currentModeId"] == modes.CUSTOM
    assert modes.CUSTOM in [entry["id"] for entry in off_ladder["availableModes"]]
    with pytest.raises(ValueError, match="cannot be chosen"):
        modes.settings_for(modes.CUSTOM)
    with pytest.raises(ValueError, match="unknown mode"):
        modes.settings_for("yolo")


def test_a_boolean_option_is_offered_only_to_a_client_that_takes_one() -> None:
    """An agent must not send boolean config options unless the client advertised them."""
    without = modes.config_options(AutoEscalate(), booleans=False)
    assert [option["id"] for option in without] == [modes.MODE_OPTION_ID]
    assert without[0]["type"] == "select"
    with_booleans = modes.config_options(AutoEscalate(edits=True), booleans=True)
    kinds = {option["id"]: option["type"] for option in with_booleans}
    assert kinds == {
        modes.MODE_OPTION_ID: "select",
        "auto_escalate_commands": "boolean",
        "auto_escalate_edits": "boolean",
        "auto_escalate_subagents": "boolean",
        "auto_escalate_unchecked": "boolean",
    }
    values = {option["id"]: option["currentValue"] for option in with_booleans}
    assert values["auto_escalate_edits"] is True
    assert values["auto_escalate_commands"] is False
    assert values[modes.MODE_OPTION_ID] == "edits"


def test_setting_one_option_changes_only_that_switch() -> None:
    """A boolean option is one switch; the select option replaces all four."""
    start = AutoEscalate(edits=True)
    assert modes.with_option(start, "auto_escalate_commands", True) == AutoEscalate(
        commands=True, edits=True
    )
    assert modes.with_option(start, modes.MODE_OPTION_ID, "checkers") == AutoEscalate()
    assert start == AutoEscalate(edits=True), "the switches were changed in place"
    with pytest.raises(ValueError, match="unknown config option"):
        modes.with_option(start, "nonsense", True)
    with pytest.raises(ValueError, match="takes true or false"):
        modes.with_option(start, "auto_escalate_edits", "yes")
    with pytest.raises(ValueError, match="takes a mode id"):
        modes.with_option(start, modes.MODE_OPTION_ID, True)


async def test_a_new_session_reports_the_mode_in_both_apis() -> None:
    """`session/new` carries `modes` and `configOptions`, as the transition asks."""
    calu = FakeCalu({"state.get": {**IDLE, "auto_escalate": {"edits": True}}})

    async def body(h: Harness) -> None:
        await h.editor.call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {"session": {"configOptions": {"boolean": {}}}},
            },
        )
        answer = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        result = answer["result"]
        assert result["modes"]["currentModeId"] == "edits"
        assert [entry["id"] for entry in result["modes"]["availableModes"]] == [
            mode.id for mode in modes.LADDER
        ]
        # The client advertised boolean options, so the four switches are offered as such.
        assert len(result["configOptions"]) == 5

    await run_adapter(calu, body)


async def test_a_client_that_is_silent_about_booleans_gets_only_the_mode_select() -> None:
    """The capability is the presence of an object, so saying nothing means no support."""
    calu = FakeCalu({"state.get": IDLE})

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        answer = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        options = answer["result"]["configOptions"]
        assert [option["id"] for option in options] == [modes.MODE_OPTION_ID]

    await run_adapter(calu, body)


async def test_set_mode_asks_the_session_and_refuses_an_unknown_mode() -> None:
    """A mode becomes one `auto_escalate.set`; a bad mode changes nothing."""
    calu = FakeCalu({"state.get": IDLE})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        answer = await h.editor.call(
            "session/set_mode", {"sessionId": session, "modeId": "everything"}
        )
        assert answer["result"] == {}
        assert h.calu.sent("auto_escalate.set") == [
            {"commands": True, "edits": True, "subagents": True, "unchecked": False}
        ]
        refused = await h.editor.call("session/set_mode", {"sessionId": session, "modeId": "nope"})
        assert refused["error"]["code"] == -32602
        assert "unknown mode" in refused["error"]["message"]
        wrong = await h.editor.call("session/set_mode", {"sessionId": "other", "modeId": "edits"})
        assert wrong["error"]["code"] in (-32002, -32602)
        # Neither the unknown mode nor the unknown session reached the session.
        assert len(h.calu.sent("auto_escalate.set")) == 1

    await run_adapter(calu, body)


async def test_set_config_option_answers_with_every_option_and_its_new_value() -> None:
    """ACP wants the complete state back, so a dependent change could be reported."""
    calu = FakeCalu({"state.get": IDLE})

    async def body(h: Harness) -> None:
        await h.editor.call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {"session": {"configOptions": {"boolean": {}}}},
            },
        )
        answer = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        session = answer["result"]["sessionId"]
        set_answer = await h.editor.call(
            "session/set_config_option",
            {
                "sessionId": session,
                "configId": "auto_escalate_commands",
                "type": "boolean",
                "value": True,
            },
        )
        options = set_answer["result"]["configOptions"]
        assert len(options) == 5
        values = {option["id"]: option["currentValue"] for option in options}
        assert values["auto_escalate_commands"] is True
        # Only commands are on, which is not a rung of the ladder.
        assert values[modes.MODE_OPTION_ID] == modes.CUSTOM
        assert h.calu.sent("auto_escalate.set") == [
            {"commands": True, "edits": False, "subagents": False, "unchecked": False}
        ]
        refused = await h.editor.call(
            "session/set_config_option",
            {"sessionId": session, "configId": "auto_escalate_edits", "value": "yes"},
        )
        assert refused["error"]["code"] == -32602
        assert "true or false" in refused["error"]["message"]

    await run_adapter(calu, body)


async def test_claude_codes_permission_mode_is_a_select_option_of_its_own() -> None:
    """The session modes hold the supervision level; the permission mode is a config option.

    It appears once the session reports a mode, is switched with `permission_mode.set`, and a
    change from another client reaches the editor (D247).
    """
    calu = FakeCalu({"state.get": {**IDLE, "permission_mode": "auto"}})

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        answer = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        session = answer["result"]["sessionId"]
        options = {o["id"]: o for o in answer["result"]["configOptions"]}
        permission = options[modes.PERMISSION_OPTION_ID]
        assert permission["currentValue"] == "auto"
        assert [o["value"] for o in permission["options"]] == ["default", "acceptEdits", "auto"]
        assert answer["result"]["modes"]["currentModeId"] == "checkers"  # unchanged

        set_answer = await h.editor.call(
            "session/set_config_option",
            {"sessionId": session, "configId": modes.PERMISSION_OPTION_ID, "value": "default"},
        )
        assert h.calu.sent("permission_mode.set") == [{"mode": "default"}]
        values = {o["id"]: o["currentValue"] for o in set_answer["result"]["configOptions"]}
        assert values[modes.PERMISSION_OPTION_ID] == "default"

        # Plan mode entered by a tool call is shown, as ACP wants the current value listed.
        await h.adapter.on_event("permission_mode.changed", {"mode": "plan", "client": None})
        (update,) = await h.editor.wait_updates(1)
        (shown,) = [o for o in update["configOptions"] if o["id"] == modes.PERMISSION_OPTION_ID]
        assert shown["currentValue"] == "plan" and "plan" in [o["value"] for o in shown["options"]]

    await run_adapter(calu, body)


async def test_a_mode_change_by_another_client_reaches_the_editor_in_both_apis() -> None:
    """The session announces the change, so a second editor is not left showing the old mode."""
    calu = FakeCalu({"state.get": IDLE})

    async def body(h: Harness) -> None:
        await h.editor.call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {"session": {"configOptions": {"boolean": {}}}},
            },
        )
        await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        await h.adapter.on_event(
            "auto_escalate.changed",
            {"settings": {"commands": True, "edits": True, "subagents": False}},
        )
        updates = await h.editor.wait_updates(2)
        mode_update = next(u for u in updates if u["sessionUpdate"] == "current_mode_update")
        assert mode_update["currentModeId"] == "writes"
        config = next(u for u in updates if u["sessionUpdate"] == "config_option_update")
        values = {option["id"]: option["currentValue"] for option in config["configOptions"]}
        assert values["auto_escalate_commands"] is True
        assert values["auto_escalate_subagents"] is False
        assert h.adapter.auto == AutoEscalate(commands=True, edits=True)

    await run_adapter(calu, body)


async def test_a_mode_set_in_the_editor_reaches_a_real_session_and_comes_back(
    tmp_path: Path,
) -> None:
    """The test runs end to end except for stdio: the mode travels ACP -> calu -> session ->
    event -> ACP.

    The editor sets a boolean config option. The adapter turns it into `auto_escalate.set` on
    the real WebSocket protocol. The session applies it and announces `auto_escalate.changed`
    to all its clients. The adapter turns that back into both ACP notifications. So what the
    editor shows comes from the session, not from what the adapter assumed.
    """
    async with served(tmp_path) as run:
        to_agent_send, to_agent_receive = anyio.create_memory_object_stream[str](100)
        from_agent_send, from_agent_receive = anyio.create_memory_object_stream[str](100)

        async def read_line() -> str:
            try:
                return await to_agent_receive.receive()
            except anyio.EndOfStream:
                return ""

        async def write_line(line: str) -> None:
            await from_agent_send.send(line)

        holder: list[Adapter] = []

        async def on_event(method: str, params: dict[str, Any]) -> None:
            if holder:
                await holder[0].on_event(method, params)

        editor = Editor(to_agent_send, from_agent_receive)
        async with connect(run.address, run.token, "calu acp", on_event) as calu_client:
            adapter = Adapter(calu_client, tmp_path, name="calu", version="test")
            holder.append(adapter)
            peer = Peer(read_line, write_line, adapter.handle)
            with anyio.fail_after(20):
                async with anyio.create_task_group() as tasks:
                    adapter.attach(peer, tasks)
                    tasks.start_soon(peer.serve)
                    tasks.start_soon(editor.pump)
                    await editor.call(
                        "initialize",
                        {
                            "protocolVersion": 1,
                            "clientCapabilities": {"session": {"configOptions": {"boolean": {}}}},
                        },
                    )
                    created = await editor.call(
                        "session/new", {"cwd": str(tmp_path), "mcpServers": []}
                    )
                    session = created["result"]["sessionId"]
                    assert created["result"]["modes"]["currentModeId"] == "checkers"
                    await editor.call(
                        "session/set_config_option",
                        {
                            "sessionId": session,
                            "configId": "auto_escalate_edits",
                            "type": "boolean",
                            "value": True,
                        },
                    )
                    # The session itself now escalates every edit ...
                    with anyio.fail_after(10):
                        while not run.session.config.auto_escalate.edits:
                            await anyio.sleep(0.01)
                    assert run.session.config.auto_escalate.commands is False
                    # ... and told the editor so, through the event rather than the response.
                    with anyio.fail_after(10):
                        while not any(
                            update["sessionUpdate"] == "current_mode_update"
                            for update in editor.updates()
                        ):
                            await anyio.sleep(0.01)
                    mode_update = next(
                        update
                        for update in editor.updates()
                        if update["sessionUpdate"] == "current_mode_update"
                    )
                    assert mode_update["currentModeId"] == "edits"
                    tasks.cancel_scope.cancel()


async def test_an_always_choice_is_answered_once_and_the_editor_is_told(tmp_path: Path) -> None:
    """A button labelled "remember" that silently forgets would look like a bug.

    calu answers "always" like "once", because a standing rule is a database row and a session
    client does not have calu's user login (§6.2). The person who pressed the button learns that at
    once, in the editor, instead of by being asked again.
    """
    calu = FakeCalu({"state.get": {**IDLE, "workspace": str(WORKSPACE)}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        await h.adapter.on_event(
            "escalation.request",
            {
                "escalation_id": "7",
                "reason": "deletes a directory",
                "rendered": "$ rm -rf build",
                "tool_use_id": "call-1",
                "tool_name": "Bash",
                "tool_input": {"command": "rm -rf build"},
            },
        )
        question = await h.editor.expect("session/request_permission")
        assert question["params"]["sessionId"] == session
        # The editor is offered the four ACP options, including the two "always" ones.
        kinds = [option["kind"] for option in question["params"]["options"]]
        assert kinds == ["allow_once", "allow_always", "reject_once", "reject_always"]

        await h.editor.send(
            {
                "jsonrpc": "2.0",
                "id": question["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": "allow-always"}},
            }
        )
        with anyio.fail_after(10):
            while not h.calu.sent("escalation.decide"):
                await anyio.sleep(0.005)
        decided = h.calu.sent("escalation.decide")[0]
        # Allowed once, with the intent in the note for the audit trail.
        assert decided["decision"] == "allow"
        assert "allow always" in decided["note"]

        # And the editor is told, in its own stream, what calu did with the choice.
        updates = await h.editor.wait_updates(1)
        texts = [
            update["content"]["text"]
            for update in updates
            if update["sessionUpdate"] == "agent_message_chunk"
        ]
        assert any("allowed this step only" in text for text in texts), f"not said: {texts}"
        assert any("calu rules add" in text for text in texts)

    await run_adapter(calu, body)


# ------------------------------------------------------------ escalations open at attach (pc2)

OPEN_ESCALATION = {
    "escalation_id": "7",
    "tool_use_id": "t1",
    "tool_name": "Bash",
    "tool_input": {"command": "sudo ls"},
    "reason": "the deny list matched",
    "rendered": "## Step\n\n    sudo ls",
}
"""An `escalation.request`, as an event carries it and as `state.get` lists it."""


async def test_an_escalation_that_is_open_at_session_new_is_asked() -> None:
    """The session stopped on an escalation overnight; the editor is opened in the morning."""
    calu = FakeCalu(
        {
            "state.get": {
                "state": "escalated",
                "calu_session_id": "s1",
                "escalations": [OPEN_ESCALATION],
            }
        }
    )

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        question = await h.editor.expect("session/request_permission")
        assert question["params"]["sessionId"] == session
        assert question["params"]["toolCall"]["toolCallId"] == "t1"
        assert "the deny list matched" in json.dumps(question["params"]["toolCall"]["content"])
        # The tool call the dialog refers to was announced first.
        assert [u["sessionUpdate"] for u in h.editor.updates()] == ["tool_call"]
        await h.editor.send(
            {
                "jsonrpc": "2.0",
                "id": question["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": "reject-once"}},
            }
        )
        while not h.calu.sent("escalation.decide"):
            await anyio.sleep(0.01)
        assert h.calu.sent("escalation.decide")[0]["decision"] == "deny"

    await run_adapter(calu, body)


async def test_an_escalation_that_arrives_before_session_new_is_asked_once_the_session_exists() -> (
    None
):
    """Before `session/new` there is no session id to ask under; the question must wait, not
    be sent with `sessionId: null` and lost."""
    calu = FakeCalu({"state.get": {"state": "escalated", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        await h.adapter.on_event("escalation.request", OPEN_ESCALATION)
        await anyio.sleep(0.05)
        assert h.editor.inbox == [], "asked before the editor had a session"
        answer = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        question = await h.editor.expect("session/request_permission")
        assert question["params"]["sessionId"] == answer["result"]["sessionId"]
        # The same escalation in the snapshot and in the events is one dialog, not two.
        await h.adapter.on_event("escalation.request", OPEN_ESCALATION)
        await anyio.sleep(0.05)
        assert not [m for m in h.editor.inbox if m["method"] == "session/request_permission"]

    await run_adapter(calu, body)


async def test_an_escalation_resolved_before_session_new_is_not_asked() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await h.adapter.on_event("escalation.request", OPEN_ESCALATION)
        await h.adapter.on_event("escalation.resolved", {"escalation_id": "7", "decision": "allow"})
        await handshake(h.editor, h.calu)
        await anyio.sleep(0.05)
        assert not [m for m in h.editor.inbox if m["method"] == "session/request_permission"]

    await run_adapter(calu, body)


async def test_session_load_asks_the_open_escalations_after_the_replay() -> None:
    calu = FakeCalu(
        {
            "state.get": {
                "state": "escalated",
                "calu_session_id": "s1",
                "escalations": [OPEN_ESCALATION],
            },
            "session.history": {"turns": [{"index": 1, "user_inputs": ["hello"]}], "steps": []},
        }
    )

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        await h.editor.call(
            "session/load", {"sessionId": "s1", "cwd": str(WORKSPACE), "mcpServers": []}
        )
        question = await h.editor.expect("session/request_permission")
        assert question["params"]["sessionId"] == "s1"
        kinds = [u["sessionUpdate"] for u in h.editor.updates()]
        assert kinds == ["user_message_chunk", "tool_call"]  # the replay, then the dialog's call

    await run_adapter(calu, body)


async def test_a_dialog_the_editor_closed_is_asked_again_with_the_next_prompt() -> None:
    """A prompt would wait behind the blocked step with nothing on screen that says so."""
    calu = FakeCalu({"state.get": {"state": "escalated", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        await h.adapter.on_event("escalation.request", OPEN_ESCALATION)
        question = await h.editor.expect("session/request_permission")
        await h.editor.send(
            {
                "jsonrpc": "2.0",
                "id": question["id"],
                "result": {"outcome": {"outcome": "cancelled"}},
            }
        )
        await anyio.sleep(0.05)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(
                h.editor.call,
                "session/prompt",
                {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
            )
            again = await h.editor.expect("session/request_permission")
            assert again["params"]["toolCall"]["toolCallId"] == "t1"
            await h.adapter.on_event("turn.result", {})

    await run_adapter(calu, body)


# ------------------------------------------------------------------ several prompts (pc5)


async def test_two_prompts_are_each_answered_by_their_own_turn() -> None:
    """A second prompt must not orphan the first, and a turn that ends while a prompt's
    message is still queued is not that prompt's turn."""
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        answers: dict[str, dict[str, Any]] = {}
        async with anyio.create_task_group() as tasks:

            async def prompt(text: str) -> None:
                answers[text] = await h.editor.call(
                    "session/prompt",
                    {"sessionId": session, "prompt": [{"type": "text", "text": text}]},
                )

            tasks.start_soon(prompt, "first")
            while len(h.calu.sent("chat.send")) < 1:
                await anyio.sleep(0.01)
            tasks.start_soon(prompt, "second")
            while len(h.calu.sent("chat.send")) < 2:
                await anyio.sleep(0.01)
            # Claude took "first" in; "second" still waits in the session's queue.
            await h.adapter.on_event("chat.queue", {"messages": [{"id": "q2", "text": "second"}]})
            await h.adapter.on_event("turn.result", {})
            with anyio.fail_after(5):
                while "first" not in answers:
                    await anyio.sleep(0.01)
            await anyio.sleep(0.05)
            assert "second" not in answers, "answered by the turn of another message"
            await h.adapter.on_event("chat.queue", {"messages": []})
            await h.adapter.on_event("turn.result", {})
        assert answers["first"]["result"] == {"stopReason": "end_turn"}
        assert answers["second"]["result"] == {"stopReason": "end_turn"}

    await run_adapter(calu, body)


async def test_the_turn_of_another_client_does_not_answer_a_queued_prompt() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        answers: list[dict[str, Any]] = []
        async with anyio.create_task_group() as tasks:

            async def prompt() -> None:
                answers.append(
                    await h.editor.call(
                        "session/prompt",
                        {"sessionId": session, "prompt": [{"type": "text", "text": "mine"}]},
                    )
                )

            tasks.start_soon(prompt)
            while not h.calu.sent("chat.send"):
                await anyio.sleep(0.01)
            await h.adapter.on_event("chat.queue", {"messages": [{"id": "q1", "text": "mine"}]})
            await h.adapter.on_event("turn.result", {})  # the other client's turn
            await anyio.sleep(0.05)
            assert answers == []
            await h.adapter.on_event("user.input", {"text": "mine"})
            await h.adapter.on_event("chat.queue", {"messages": []})
            await h.adapter.on_event("turn.result", {})
        assert answers[0]["result"] == {"stopReason": "end_turn"}

    await run_adapter(calu, body)


# ------------------------------------------------------------------ the bridge (pc2, pc3, pc5)


class Bridged:
    """`calu acp` without stdio: `bridge` between a real session and an in-memory editor."""

    def __init__(self, editor: Editor, adapter: Adapter) -> None:
        self.editor = editor
        self.adapter = adapter
        self.code: int | None = None


async def run_bridge(address: str, token: str, workspace: Path, body: Any) -> Bridged:
    """Run `bridge` against a served session and call `body(bridged)` next to it."""
    from calu.acp.serve import Link, bridge

    to_agent_send, to_agent_receive = anyio.create_memory_object_stream[str](100)
    from_agent_send, from_agent_receive = anyio.create_memory_object_stream[str](1000)

    async def read_line() -> str:
        try:
            return await to_agent_receive.receive()
        except anyio.EndOfStream:
            return ""

    async def write_line(line: str) -> None:
        await from_agent_send.send(line)

    link = Link()
    adapter = Adapter(link, workspace, name="calu", version="test")
    peer = Peer(read_line, write_line, adapter.handle)
    bridged = Bridged(Editor(to_agent_send, from_agent_receive), adapter)
    with anyio.fail_after(30):
        async with anyio.create_task_group() as tasks:

            async def serve() -> None:
                bridged.code = await bridge(address, token, link, adapter, peer)

            tasks.start_soon(serve)
            tasks.start_soon(bridged.editor.pump)
            await body(bridged)
            await to_agent_send.aclose()  # the editor ends its input
            while bridged.code is None:
                await anyio.sleep(0.01)
            tasks.cancel_scope.cancel()
    return bridged


async def test_an_editor_that_attaches_to_an_escalated_session_gets_the_dialog(
    tmp_path: Path,
) -> None:
    """End to end: the session waits on an escalation before any editor exists. The adapter
    that attaches then shows the dialog, and its answer lets the session go on."""
    turns = [[{"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "ok"}]]
    async with served(tmp_path, turns) as run:
        from tests.unit.test_protocol_server import Events

        events = Events()
        async with connect(run.address, run.token, "the night before", events) as first:
            await first.request("session.start", {})
            await first.request("chat.send", {"text": "ship it"})
            await events.wait_for("escalation.request")

            async def body(b: Bridged) -> None:
                await b.editor.call("initialize", {"protocolVersion": 1})
                created = await b.editor.call(
                    "session/new", {"cwd": str(tmp_path), "mcpServers": []}
                )
                question = await b.editor.expect("session/request_permission")
                assert question["params"]["sessionId"] == created["result"]["sessionId"]
                await b.editor.send(
                    {
                        "jsonrpc": "2.0",
                        "id": question["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": "allow-once"}},
                    }
                )
                await events.wait_for("turn.result")

            bridged = await run_bridge(run.address, run.token, tmp_path, body)
        assert bridged.code == 0
        assert [row.state for row in run.store.escalations.values()] == ["allowed"]


async def test_a_diff_from_before_the_attach_is_sent_with_the_absolute_path(
    tmp_path: Path,
) -> None:
    """`calu acp` learns the project directory only after the past events were replayed.

    An edit that waits for a decision then has its diff already, and the result of the call
    sends that diff to the editor.
    """
    (tmp_path / "a.py").write_text("x = 1\n")
    change = {
        "file_path": str(tmp_path / "a.py"),
        "old_string": "x = 1",
        "new_string": "x = 2  # calu:escalate",
    }
    async with served(tmp_path, [[{"tool": "Edit", "input": change, "result": "ok"}]]) as run:
        from tests.unit.test_protocol_server import Events

        events = Events()
        async with connect(run.address, run.token, "the night before", events) as first:
            await first.request("session.start", {})
            await first.request("chat.send", {"text": "change it"})
            asked = (await events.wait_for("escalation.request"))[0]
            await events.wait_for("edit.diff")

            async def body(b: Bridged) -> None:
                await b.editor.call("initialize", {"protocolVersion": 1})
                await b.editor.call("session/new", {"cwd": str(tmp_path), "mcpServers": []})
                await first.request(
                    "escalation.decide",
                    {"escalation_id": asked["escalation_id"], "decision": "allow"},
                )
                await events.wait_for("turn.result")
                paths: set[str] = set()
                while not paths:
                    sent = (await b.editor.expect("session/update"))["params"]["update"]
                    content = sent.get("content")
                    entries = content if isinstance(content, list) else []
                    paths = {entry["path"] for entry in entries if entry["type"] == "diff"}
                assert paths == {str(tmp_path / "a.py")}

            await run_bridge(run.address, run.token, Path("."), body)


async def test_the_adapter_ends_and_answers_the_prompt_when_the_session_goes_away(
    tmp_path: Path,
) -> None:
    """The session's server goes away while the editor waits on a prompt, as when the calu
    process is killed: the prompt must be answered and the adapter must end, so the editor can
    start a new one. The test plays the end of the process by stopping a second server of the
    same session, which the adapter is connected to; no process is killed."""
    from calu.protocol.server import SessionServer
    from calu.tokens import new_token, token_hash

    # The turn never ends by itself: its step waits for a decision nobody gives.
    turns = [[{"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "ok"}]]
    async with served(tmp_path, turns) as run:
        token = new_token()
        going_away = anyio.CancelScope()
        async with anyio.create_task_group() as outer:
            # A second server on the same session, which this test can take down by itself.
            server = SessionServer(run.session, run.server.bus, token_hash(token), outer)

            async def listen() -> None:
                with going_away:
                    await server.listen("127.0.0.1", 0)

            outer.start_soon(listen)
            with anyio.fail_after(10):
                await server.ready.wait()
            answers: list[dict[str, Any]] = []

            async def body(b: Bridged) -> None:
                await b.editor.call("initialize", {"protocolVersion": 1})
                created = await b.editor.call(
                    "session/new", {"cwd": str(tmp_path), "mcpServers": []}
                )
                session = created["result"]["sessionId"]

                async def prompt() -> None:
                    answers.append(
                        await b.editor.call(
                            "session/prompt",
                            {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
                        )
                    )

                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(prompt)
                    await b.editor.expect("session/request_permission")
                    going_away.cancel()  # the session's server is gone
                    with anyio.fail_after(10):
                        while b.code is None:
                            await anyio.sleep(0.01)
                assert answers[0]["result"] == {"stopReason": "end_turn"}
                texts = json.dumps(b.editor.updates())
                assert "the connection to the calu session ended" in texts

            bridged = await run_bridge(server.address, token, tmp_path, body)
            assert bridged.code == 1
            outer.cancel_scope.cancel()


async def test_the_adapter_connects_again_after_falling_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session that closes the connection because the adapter fell behind still runs: the
    adapter connects again, replays, and the editor's prompt ends with its turn."""
    from calu import bus as bus_module
    from calu.protocol.messages import Log

    async with served(tmp_path, [[{"text": "done"}]]) as run:

        async def body(b: Bridged) -> None:
            await b.editor.call("initialize", {"protocolVersion": 1})
            created = await b.editor.call("session/new", {"cwd": str(tmp_path), "mcpServers": []})
            session = created["result"]["sessionId"]
            with anyio.fail_after(5):
                while run.server.bus.clients != 1:
                    await anyio.sleep(0.01)
            monkeypatch.setattr(bus_module, "CLIENT_QUEUE", 3)
            for number in range(10):
                await run.server.bus.publish(Log(level="info", message=f"line {number}"))
            assert run.server.bus.clients == 0
            monkeypatch.setattr(bus_module, "CLIENT_QUEUE", 1000)
            with anyio.fail_after(10):  # ... and it is back
                while run.server.bus.clients != 1:
                    await anyio.sleep(0.01)
            answer = await b.editor.call(
                "session/prompt",
                {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
            )
            assert answer["result"] == {"stopReason": "end_turn"}
            assert "done" in json.dumps(b.editor.updates())

        bridged = await run_bridge(run.address, run.token, tmp_path, body)
    assert bridged.code == 0


async def test_session_list_names_the_one_session_the_adapter_serves() -> None:
    """Found with a real ACP client: JetBrains lists an agent's sessions every minute."""
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        listed = (await h.editor.call("session/list", {"cwd": str(h.adapter.workspace)}))["result"]
        (entry,) = listed["sessions"]
        # The listed id is the calu session's own: the one a later `calu acp` still loads.
        assert entry["sessionId"] == "s1" != session
        assert entry["cwd"] == str(h.adapter.workspace)
        assert entry["title"].endswith("(idle)") and entry["updatedAt"].endswith("Z")
        # Without a directory the session is listed too; for another project, nothing is.
        assert len((await h.editor.call("session/list", {}))["result"]["sessions"]) == 1
        elsewhere = await h.editor.call("session/list", {"cwd": "/somewhere/else"})
        assert elsewhere["result"] == {"sessions": []}

    await run_adapter(calu, body)


async def test_session_list_is_empty_when_the_session_does_not_answer() -> None:
    """A failing `state.get` gives an empty list, not an error the editor shows every minute."""

    class Failing(FakeCalu):
        def __init__(self, error: Exception) -> None:
            super().__init__({"state.get": {"state": "idle", "calu_session_id": "s1"}})
            self.error = error

        async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
            if method == "state.get":
                raise self.error
            return await super().request(method, params)

    for error in (ConnectionError("gone"), RequestFailed({"code": -32603, "message": "x"})):
        calu = Failing(error)

        async def body(h: Harness) -> None:
            listed = await h.editor.call("session/list", {})
            assert listed["result"] == {"sessions": []}

        await run_adapter(calu, body)


async def test_session_load_without_session_new_refuses_a_stale_id() -> None:
    """An id an editor remembered from an earlier calu run is not adopted."""
    calu = FakeCalu(
        {"state.get": {"state": "idle", "calu_session_id": "s1"}, "session.history": {}}
    )

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        stale = await h.editor.call(
            "session/load", {"sessionId": "old", "cwd": str(WORKSPACE), "mcpServers": []}
        )
        assert stale["error"]["code"] == -32002
        assert "serves session s1" in stale["error"]["message"]
        assert h.adapter.session_id is None
        assert not h.calu.sent("session.history")
        loaded = await h.editor.call(
            "session/load", {"sessionId": "s1", "cwd": str(WORKSPACE), "mcpServers": []}
        )
        assert "error" not in loaded
        assert h.adapter.session_id == "s1"

    await run_adapter(calu, body)


async def test_session_close_ends_the_served_session_and_refuses_another() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        other = await h.editor.call("session/close", {"sessionId": "other"})
        assert other["error"]["code"] == -32002
        assert not h.calu.sent("interrupt") and h.adapter.session_id == session
        closed = await h.editor.call("session/close", {"sessionId": session})
        assert closed["result"] == {}
        assert h.calu.sent("interrupt") and h.adapter.session_id is None
        # After the close, the id is no longer served until session/new or session/load.
        again = await h.editor.call("session/close", {"sessionId": session})
        assert again["error"]["code"] == -32002
        prompt = await h.editor.call(
            "session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": "x"}]}
        )
        assert prompt["error"]["code"] == -32002

    await run_adapter(calu, body)


async def test_an_image_of_a_prompt_is_sent_with_the_chat_message() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        session = await handshake(h.editor, h.calu)
        image = {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="}

        async def prompt(blocks: list[dict[str, Any]]) -> None:
            await h.editor.call("session/prompt", {"sessionId": session, "prompt": blocks})

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(prompt, [{"type": "text", "text": "what is this?"}, image])
            with anyio.fail_after(5):
                while not h.calu.sent("chat.send"):
                    await anyio.sleep(0.01)
            (sent,) = h.calu.sent("chat.send")
            assert sent["text"] == "what is this?"
            assert sent["images"] == [{"media_type": "image/png", "data": "aGVsbG8="}]
            await h.adapter.on_event("turn.result", {"subtype": "success"})
        # An image alone still needs a line of text for calu's chat.
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(prompt, [image])
            with anyio.fail_after(5):
                while len(h.calu.sent("chat.send")) < 2:
                    await anyio.sleep(0.01)
            assert h.calu.sent("chat.send")[1]["text"] == "See the attached image."
            await h.adapter.on_event("turn.result", {"subtype": "success"})

    await run_adapter(calu, body)


def test_a_windows_name_of_a_wsl_directory_is_the_path_inside_wsl() -> None:
    """JetBrains on Windows names a project in WSL as `//wsl.localhost/Ubuntu/...`."""
    from calu.acp.messages import local_path

    assert local_path("//wsl.localhost/Ubuntu/home/ada/project") == "/home/ada/project"
    assert local_path(r"\\wsl.localhost\Ubuntu\home\ada\project") == "/home/ada/project"
    assert local_path(r"\\wsl$\Ubuntu-24.04\srv") == "/srv"
    assert local_path("//wsl.localhost/Ubuntu") == "/"
    for unchanged in ("/home/ada/project", "C:\\Users\\ada", "//server/share/x", ""):
        assert local_path(unchanged) == unchanged


async def test_a_session_is_found_under_its_windows_name_too() -> None:
    calu = FakeCalu({"state.get": {"state": "idle", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        share = f"//wsl.localhost/Ubuntu{WORKSPACE}"
        new = await h.editor.call("session/new", {"cwd": share, "mcpServers": []})
        assert new["result"]["sessionId"].startswith("s1~")
        listed = await h.editor.call("session/list", {"cwd": share.replace("/", "\\")})
        assert len(listed["result"]["sessions"]) == 1

    await run_adapter(calu, body)


async def test_every_session_new_gets_a_fresh_id_for_the_one_calu_session() -> None:
    """Found in PyCharm 2026.3: "session/new reused existing ACP session id"."""
    calu = FakeCalu(
        {
            "state.get": {"state": "idle", "calu_session_id": "s1"},
            "session.history": {"turns": [{"index": 0, "user_inputs": ["earlier"]}]},
        }
    )

    async def body(h: Harness) -> None:
        await h.editor.call("initialize", {"protocolVersion": 1})
        ids = [
            (await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []}))[
                "result"
            ]["sessionId"]
            for _ in range(4)
        ]
        assert len(set(ids)) == 4 and all(one.startswith("s1~") for one in ids)
        # Every live id gets each update of the one calu session, oldest id first.
        await h.adapter.on_event("assistant.delta", {"text": "hi", "message_id": "m1"})
        with anyio.fail_after(15):
            while len(h.editor.updates()) < 4:
                await anyio.sleep(0.005)
        got = [m["params"]["sessionId"] for m in h.editor.inbox if m["method"] == "session/update"]
        assert got == ids
        h.editor.inbox.clear()
        # An id of an earlier `calu acp` process for the same calu session loads, and only
        # that id gets the replay.
        loaded = await h.editor.call(
            "session/load", {"sessionId": "s1~0000aaaa", "cwd": str(WORKSPACE), "mcpServers": []}
        )
        assert "error" not in loaded
        replay = [m for m in h.editor.inbox if m["method"] == "session/update"]
        assert [m["params"]["sessionId"] for m in replay] == ["s1~0000aaaa"]
        # The next `session/new` still differs from all of them.
        again = await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []})
        assert again["result"]["sessionId"] not in [*ids, "s1~0000aaaa", "s1"]
        # Each mapped id takes the requests of a session.
        for one in ids:
            mode = await h.editor.call("session/set_mode", {"sessionId": one, "modeId": "edits"})
            assert mode["result"] == {}

    await run_adapter(calu, body)


async def test_two_live_acp_sessions_both_see_the_turn_and_the_first_answer_decides() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        first = await handshake(h.editor, h.calu)
        second = (await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []}))[
            "result"
        ]["sessionId"]
        answers: dict[str, dict[str, Any]] = {}

        async def prompt() -> None:
            answers["prompt"] = await h.editor.call(
                "session/prompt",
                {"sessionId": first, "prompt": [{"type": "text", "text": "go"}]},
            )

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(prompt)
            with anyio.fail_after(15):
                while not h.calu.sent("chat.send"):
                    await anyio.sleep(0.005)
            # The prompt's echo goes to the other ACP session only.
            await h.adapter.on_event("user.input", {"text": "go"})
            await h.adapter.on_event(
                "escalation.request",
                {"escalation_id": "e1", "tool_use_id": "t1", "tool_name": "Bash", "reason": "r"},
            )
            asked = [await h.editor.expect("session/request_permission") for _ in range(2)]
            assert {q["params"]["sessionId"] for q in asked} == {first, second}
            echoes = [
                m["params"]["sessionId"]
                for m in h.editor.inbox
                if m["method"] == "session/update"
                and m["params"]["update"]["sessionUpdate"] == "user_message_chunk"
            ]
            assert echoes == [second]
            chosen = {"outcome": {"outcome": "selected", "optionId": "allow-once"}}
            await h.editor.send({"jsonrpc": "2.0", "id": asked[0]["id"], "result": chosen})
            with anyio.fail_after(15):
                while not h.calu.sent("escalation.decide"):
                    await anyio.sleep(0.005)
            await h.adapter.on_event("escalation.resolved", {"escalation_id": "e1"})
            # The second dialog's late answer decides nothing.
            late = {"outcome": {"outcome": "selected", "optionId": "reject-once"}}
            await h.editor.send({"jsonrpc": "2.0", "id": asked[1]["id"], "result": late})
            await anyio.sleep(0.05)
            assert len(h.calu.sent("escalation.decide")) == 1
            # A cancel named with the second id ends the first id's prompt as well: both
            # wait for the one turn the interrupt ends.
            await h.editor.notify("session/cancel", {"sessionId": second})
        assert answers["prompt"]["result"] == {"stopReason": "cancelled"}
        assert h.calu.sent("interrupt")

    await run_adapter(calu, body)


async def test_closing_a_spare_acp_session_does_not_interrupt_the_turn_of_another() -> None:
    calu = FakeCalu({"state.get": {"state": "running", "calu_session_id": "s1"}})

    async def body(h: Harness) -> None:
        first = await handshake(h.editor, h.calu)
        spare = (await h.editor.call("session/new", {"cwd": str(WORKSPACE), "mcpServers": []}))[
            "result"
        ]["sessionId"]
        closed = await h.editor.call("session/close", {"sessionId": spare})
        assert closed["result"] == {}
        assert not h.calu.sent("interrupt") and h.adapter.session_id == first
        await h.adapter.on_event("assistant.delta", {"text": "hi", "message_id": "m1"})
        await h.editor.wait_updates(1)
        got = [m["params"]["sessionId"] for m in h.editor.inbox if m["method"] == "session/update"]
        assert got == [first]

    await run_adapter(calu, body)


# ------------------------------------------------------------ what the editor is told and asked


async def test_an_escalation_resolved_in_a_gap_of_the_events_is_not_asked_again() -> None:
    """The events between two connections were lost, among them one `escalation.resolved`. The
    snapshot of the new connection lists only what is still open. An escalation that opened
    after the snapshot was taken is not in it either, and must stay open."""
    calu = FakeCalu({"state.get": {**IDLE, "workspace": str(WORKSPACE)}})
    ended = {"escalation_id": "ended", "tool_use_id": "t1", "tool_name": "Bash", "seq": 3}
    still_open = {"escalation_id": "open", "tool_use_id": "t2", "tool_name": "Bash", "seq": 4}
    newer = {"escalation_id": "newer", "tool_use_id": "t3", "tool_name": "Bash", "seq": 21}
    snapshot = {**IDLE, "last_seq": 20, "escalations": [still_open]}

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        dialogs: dict[Any, Any] = {}
        for request in (ended, still_open, newer):
            await h.adapter.on_event("escalation.request", request)
            question = await h.editor.expect("session/request_permission")
            dialogs[request["escalation_id"]] = question["id"]
        # A snapshot after a complete replay drops nothing: the event says when one ends.
        h.adapter.sync({**snapshot, "escalations": []}, complete=True)
        assert set(h.adapter._open) == {"ended", "open", "newer"}

        h.adapter.sync(snapshot, complete=False)
        assert set(h.adapter._open) == {"open", "newer"}

        # The user closes all three dialogs; only the two open escalations are asked again.
        for request_id in dialogs.values():
            closed = {"outcome": {"outcome": "cancelled"}}
            await h.editor.send({"jsonrpc": "2.0", "id": request_id, "result": closed})
        with anyio.fail_after(10):
            while h.adapter._asking:
                await anyio.sleep(0.005)
        h.adapter.sync(snapshot, complete=False)
        again = [await h.editor.expect("session/request_permission") for _ in range(2)]
        assert {q["params"]["toolCall"]["toolCallId"] for q in again} == {"t2", "t3"}
        await anyio.sleep(0.05)
        assert not [m for m in h.editor.inbox if m["method"] == "session/request_permission"]

    await run_adapter(calu, body)


async def test_an_open_dialog_of_an_escalation_resolved_in_a_gap_decides_nothing() -> None:
    """The escalation was learned from a snapshot taken before its request event was published,
    so its sequence number is still 0. It is older than the next snapshot all the same."""
    request = {"escalation_id": "e1", "tool_use_id": "t1", "tool_name": "Bash", "seq": 0}
    calu = FakeCalu({"state.get": {**IDLE, "escalations": [request]}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        question = await h.editor.expect("session/request_permission")
        h.adapter.sync({**IDLE, "last_seq": 9, "escalations": []}, complete=False)
        chosen = {"outcome": {"outcome": "selected", "optionId": "allow-once"}}
        await h.editor.send({"jsonrpc": "2.0", "id": question["id"], "result": chosen})
        with anyio.fail_after(10):
            while h.adapter._asking:
                await anyio.sleep(0.005)
        assert h.calu.sent("escalation.decide") == []

    await run_adapter(calu, body)


async def test_units_to_judge_again_are_named_as_a_reason_for_an_unclean_state() -> None:
    calu = FakeCalu({"state.get": {**IDLE}})
    mark = {"id": 1, "path": "a.py", "symbol": "f", "reason": "writes a file"}

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        state = {"mode": "enforce", "baseline": "abc", "recheck_count": 3}
        await h.adapter.on_event("honesty.update", state)
        await h.adapter.on_event("honesty.update", {**state, "marks": [mark]})
        alone, with_mark = [update["content"]["text"] for update in await h.editor.wait_updates(2)]
        reason = "3 unit(s) to judge again because code they use changed"
        assert f"code honesty: {reason}. Commands" in alone
        assert "recorded as dishonest: a.py:f; " in with_mark
        assert f"{reason}. Commands" in with_mark

    await run_adapter(calu, body)


@pytest.mark.parametrize(
    ("option", "decision", "said", "rule", "other_rule"),
    [
        ("allow-always", "allow", "calu allowed this step only", "command-allow", "command-deny"),
        ("reject-always", "deny", "calu denied this step only", "command-deny", "command-allow"),
    ],
)
async def test_the_hint_after_an_always_choice_fits_the_decision(
    option: str, decision: str, said: str, rule: str, other_rule: str
) -> None:
    request = {"escalation_id": "e1", "tool_use_id": "t1", "tool_name": "Bash"}
    calu = FakeCalu({"state.get": {**IDLE, "escalations": [request]}})

    async def body(h: Harness) -> None:
        await handshake(h.editor, h.calu)
        question = await h.editor.expect("session/request_permission")
        chosen = {"outcome": {"outcome": "selected", "optionId": option}}
        await h.editor.send({"jsonrpc": "2.0", "id": question["id"], "result": chosen})
        updates = await h.editor.wait_updates(2)  # the announced tool call, then the hint
        hint = updates[-1]["content"]["text"]
        assert h.calu.sent("escalation.decide")[0]["decision"] == decision
        assert said in hint and f"calu rules add {rule} " in hint
        assert other_rule not in hint
        assert "calu's user login" in hint

    await run_adapter(calu, body)


def test_the_mode_texts_hold_for_a_switch_set_in_the_editor_and_for_a_denial() -> None:
    """A client that takes boolean options can make a custom combination itself, and a step the
    checkers deny is denied without a question, whatever the mode."""
    state = modes.mode_state(modes.with_option(AutoEscalate(), "auto_escalate_commands", True))
    described = {entry["id"]: entry["description"] for entry in state["availableModes"]}
    assert state["currentModeId"] == modes.CUSTOM
    assert "outside the editor" not in described[modes.CUSTOM]
    assert described["writes"].endswith("even one the checkers approved.")
    with pytest.raises(ValueError, match="a combination of the switches"):
        modes.settings_for(modes.CUSTOM)


@pytest.mark.parametrize(
    ("seen", "asked"),
    [
        ([7, 0, 0], [0, 7, 7, 7]),
        ([7, 0, 9], [0, 7, 7, 9]),
        ([7, 0, 0, 0], [0, 7, 7, 7]),  # the third reconnect without an event is the last one
    ],
)
async def test_a_connection_without_an_event_does_not_restart_the_replay(
    monkeypatch: pytest.MonkeyPatch, seen: list[int], asked: list[int]
) -> None:
    """Every scripted connection closes because the adapter fell behind; `seen` is the last
    sequence number each one received, 0 for none. The next one asks for the events after the
    last one any connection received."""
    from calu.acp import serve

    after: list[int] = []

    @asynccontextmanager
    async def scripted(
        *_args: Any, after_seq: int = 0, **_options: Any
    ) -> AsyncGenerator[SimpleNamespace]:
        after.append(after_seq)
        if len(after) > len(seen):
            raise OSError("the script is over")

        async def request(_method: str) -> dict[str, Any]:
            return {**IDLE, "workspace": str(WORKSPACE)}

        closed = anyio.Event()
        closed.set()
        yield SimpleNamespace(
            request=request,
            closed=closed,
            complete=True,
            last_seq=seen[len(after) - 1],
            fell_behind=True,
            describe_close=lambda: "fell behind",
        )

    monkeypatch.setattr(serve, "connect", scripted)

    async def silent() -> str:
        await anyio.sleep_forever()
        return ""

    async def write(_line: str) -> None:
        """Drop what the adapter sends to the editor."""

    link = serve.Link()
    adapter = Adapter(link, WORKSPACE)
    with anyio.fail_after(10):
        code = await serve.bridge("ws://x", "t", link, adapter, Peer(silent, write, adapter.handle))
    assert code == 1
    assert after == asked
