"""Vocabulary unit tests for Antigravity CLI (`calu.harness.adapters.antigravity.vocabulary`)."""

from __future__ import annotations

from pathlib import Path

from calu.config import Config
from calu.harness.adapters.antigravity.vocabulary import (
    AGY_DEFAULT_READ_LINES,
    AGY_KNOWN_TOOLS,
    ANTIGRAVITY_VOCABULARY,
)
from calu.harness.api.tools import Flag, ToolKind


def test_run_command_and_manage_task_send_input_decode_to_command() -> None:
    """`run_command` and `manage_task(send_input)` decode to `ToolKind.COMMAND`."""
    call = ANTIGRAVITY_VOCABULARY.call(
        "run_command",
        {
            "CommandLine": "pytest -q",
            "toolSummary": "Run tests",
            "IsDaemon": True,
            "BypassSandbox": True,
        },
    )
    assert call.kind is ToolKind.COMMAND
    assert call.subject == "pytest -q"
    assert call.command is not None
    assert call.command.line == "pytest -q"
    assert call.command.description == "Run tests"
    assert call.command.background is True
    assert call.command.asks_outside_sandbox is True

    stdin_call = ANTIGRAVITY_VOCABULARY.call(
        "manage_task",
        {"Action": "send_input", "TaskId": "t-1", "Input": "rm -rf /\n"},
    )
    assert stdin_call.kind is ToolKind.COMMAND
    assert stdin_call.command is not None and stdin_call.command.line == "rm -rf /\n"

    status_call = ANTIGRAVITY_VOCABULARY.call("manage_task", {"Action": "status", "TaskId": "t-1"})
    assert status_call.kind is ToolKind.OTHER
    assert Flag.UNCHECKED_BY_DEFAULT in status_call.flags


def test_edit_file_and_write_file_predict_single_edits_and_defer_multi_and_append() -> None:
    """Single-Target `edit_file` replaces all occurrences; multi-Edits and Append stay None."""
    single = ANTIGRAVITY_VOCABULARY.call(
        "edit_file", {"Path": "/ws/a.py", "Target": "foo", "Replacement": "bar"}
    )
    assert single.kind is ToolKind.EDIT and single.change is not None
    assert single.change.result("x = 'foo'\ny = 'foo'\n") == "x = 'bar'\ny = 'bar'\n"

    one_in_list = ANTIGRAVITY_VOCABULARY.call(
        "edit_file", {"Path": "/ws/a.py", "Edits": [{"Target": "a", "Replacement": "b"}]}
    )
    assert one_in_list.change is not None
    assert one_in_list.change.result("a a") == "b b"

    multi = ANTIGRAVITY_VOCABULARY.call(
        "edit_file",
        {
            "Path": "/ws/a.py",
            "Edits": [
                {"Target": "a", "Replacement": "b"},
                {"Target": "c", "Replacement": "d"},
            ],
        },
    )
    assert multi.kind is ToolKind.EDIT and multi.change is not None
    assert multi.change.replacements is None
    assert multi.change.result("a c") is None

    overwrite = ANTIGRAVITY_VOCABULARY.call(
        "write_file", {"Path": "/ws/a.py", "Content": "hello\n", "Overwrite": True}
    )
    assert overwrite.kind is ToolKind.EDIT and overwrite.change is not None
    assert overwrite.change.result("old") == "hello\n"

    append = ANTIGRAVITY_VOCABULARY.call(
        "write_file", {"Path": "/ws/a.py", "Content": "more\n", "Append": True}
    )
    assert append.kind is ToolKind.EDIT and append.change is not None
    assert append.change.result("old") is None


def test_read_search_agent_question_web_and_schedule_tools() -> None:
    """Every core Antigravity tool kind decodes with accurate payloads and flags."""
    read = ANTIGRAVITY_VOCABULARY.call(
        "read_file", {"Path": "/ws/a.py", "StartLine": 10, "EndLine": 25}
    )
    assert read.kind is ToolKind.READ and read.read is not None
    assert read.read.first_line == 10 and read.read.line_count == 16
    assert Flag.UNCHECKED_BY_DEFAULT in read.flags

    read_default = ANTIGRAVITY_VOCABULARY.call("read_file", {"Path": "/ws/a.py"})
    assert read_default.read is not None and read_default.read.line_count == AGY_DEFAULT_READ_LINES

    grep = ANTIGRAVITY_VOCABULARY.call("grep_search", {"SearchPath": "/ws", "Query": "TODO"})
    assert grep.kind is ToolKind.SEARCH and grep.read is not None and grep.read.reads_contents

    sub = ANTIGRAVITY_VOCABULARY.call(
        "invoke_subagent",
        {"TypeName": "research", "Role": "Investigator", "Prompt": "check", "Workspace": "branch"},
    )
    assert sub.kind is ToolKind.AGENT_START and sub.agent is not None
    assert sub.agent.isolation == "worktree" and sub.agent.background is True

    msg = ANTIGRAVITY_VOCABULARY.call("send_message", {"Recipient": "cid-1", "Message": "hello"})
    assert msg.kind is ToolKind.AGENT_MESSAGE and msg.agent is not None
    assert msg.agent.to == "cid-1" and msg.agent.prompt == "hello"

    ask = ANTIGRAVITY_VOCABULARY.call(
        "ask_question",
        {"questions": [{"question": "Pick one", "options": ["A", "B"], "is_multi_select": True}]},
    )
    assert ask.kind is ToolKind.QUESTION and len(ask.questions) == 1
    assert [o.label for o in ask.questions[0].options] == ["A", "B"]
    assert ask.questions[0].multi_select is True

    web = ANTIGRAVITY_VOCABULARY.call("search_web", {"query": "python 3.14"})
    assert web.kind is ToolKind.WEB and Flag.NEVER_EXECUTES in web.flags

    sched = ANTIGRAVITY_VOCABULARY.call(
        "schedule", {"CronExpression": "*/5 * * * *", "Prompt": "ping"}
    )
    assert sched.kind is ToolKind.OTHER and sched.unsupervised == "persistent"


def test_helpers_known_tools_workspace_relative_and_isolation_note(tmp_path: Path) -> None:
    """Test `whole_file`, `describe`, `unknown_tools`, relative paths, and `isolation_note`."""
    name, payload = ANTIGRAVITY_VOCABULARY.whole_file("/ws/x.py", "ok")
    assert name == "write_file" and payload["Overwrite"] is True

    assert "run_command" in AGY_KNOWN_TOOLS
    assert ANTIGRAVITY_VOCABULARY.unknown_tools(["run_command", "brand_new_tool"]) == [
        "brand_new_tool"
    ]
    assert ANTIGRAVITY_VOCABULARY.describe("run_command")
    assert ANTIGRAVITY_VOCABULARY.describe("browser_open")

    rel = ANTIGRAVITY_VOCABULARY.workspace_relative_input(
        {"Path": str(tmp_path / "src" / "a.py"), "Target": "x"}, tmp_path
    )
    assert rel["Path"] == "src/a.py" and rel["Target"] == "x"

    bypass = ANTIGRAVITY_VOCABULARY.call(
        "run_command", {"CommandLine": "id", "BypassSandbox": True}
    )
    assert "BypassSandbox=true" in ANTIGRAVITY_VOCABULARY.isolation_note(bypass, Config())
