"""Vocabulary tests for `ToolCall`, `FileChange.result`, and `ClaudeVocabulary` (S4 / T6).

Verifies:
1. Every Claude Code tool (known, documented, MCP, and unknown) decodes to the expected
   `ToolCall` kind, payload, paths, flags, and unsupervised classification.
2. `FileChange.result` matches `oracle_expected_edit` across well-formed and malformed edits,
   and pins each of the seven documented rows of
   `45923e43:agent/records/notes/harness-abstraction-design.md` section 4.2
   against `oracle_edited_contents`.
3. `ToolVocabulary` helper methods (`whole_file`, `describe`, `known_tools`, `unknown_tools`,
   `workspace_relative_input`, `relay_instruction`, `isolation_note`) and `Step.call`.
"""

from pathlib import Path
from typing import Any

import pytest

from calu.checkers.model import Step
from calu.checkers.policy import Route, unknown_tools
from calu.config import ClaudeConfig, Config, SandboxConfig
from calu.context.foreign import own_words
from calu.harness.adapters.claude.tool_docs import TOOL_DOCS
from calu.harness.adapters.claude.tool_docs import describe as legacy_describe
from calu.harness.adapters.claude.vocabulary import (
    CLAUDE_EDIT_TOOLS,
    CLAUDE_KNOWN_TOOLS,
    CLAUDE_READ_ONLY_TOOLS,
    CLAUDE_SHELL_TOOLS,
    CLAUDE_VOCABULARY,
)
from calu.harness.api import (
    FileChange,
    Flag,
    PathUse,
    Replacement,
    ToolKind,
)
from tests.unit.edit_oracles import oracle_edited_contents, oracle_expected_edit


@pytest.mark.parametrize(
    ("name", "raw", "expected_kind", "expected_flags", "expected_unsupervised"),
    [
        ("Bash", {"command": "pytest"}, ToolKind.COMMAND, frozenset(), None),
        (
            "Bash",
            {"command": "echo hi", "run_in_background": True, "dangerouslyDisableSandbox": True},
            ToolKind.COMMAND,
            frozenset(),
            None,
        ),
        (
            "Monitor",
            {"command": "tail -f app.log", "timeout_ms": 60_000},
            ToolKind.COMMAND,
            frozenset(),
            None,
        ),
        (
            "Monitor",
            {"ws": {"url": "wss://example.com/events"}},
            ToolKind.COMMAND,
            frozenset(),
            None,
        ),
        (
            "Edit",
            {"file_path": "src/a.py", "old_string": "a", "new_string": "b"},
            ToolKind.EDIT,
            frozenset(),
            None,
        ),
        (
            "Write",
            {"file_path": ".claude/scheduled_tasks.json", "content": "[]"},
            ToolKind.EDIT,
            frozenset(),
            "persistent",
        ),
        (
            "MultiEdit",
            {
                "file_path": "src/a.py",
                "edits": [{"old_string": "a", "new_string": "b"}],
            },
            ToolKind.EDIT,
            frozenset(),
            None,
        ),
        (
            "NotebookEdit",
            {"notebook_path": "nb.ipynb", "cell_id": "c1", "new_source": "1+1"},
            ToolKind.EDIT,
            frozenset(),
            None,
        ),
        (
            "Read",
            {"file_path": "src/a.py", "offset": 10, "limit": 50},
            ToolKind.READ,
            frozenset(
                {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
            ),
            None,
        ),
        (
            "NotebookRead",
            {"notebook_path": "nb.ipynb"},
            ToolKind.READ,
            frozenset(
                {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
            ),
            None,
        ),
        (
            "Grep",
            {"pattern": "TODO", "path": "src", "glob": "*.py"},
            ToolKind.SEARCH,
            frozenset(
                {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
            ),
            None,
        ),
        (
            "Glob",
            {"pattern": "**/*.py", "path": "src"},
            ToolKind.SEARCH,
            frozenset(
                {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
            ),
            None,
        ),
        (
            "LS",
            {"path": "src"},
            ToolKind.SEARCH,
            frozenset(
                {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
            ),
            None,
        ),
        (
            "Agent",
            {"description": "check tests", "prompt": "run pytest"},
            ToolKind.AGENT_START,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "Task",
            {"description": "remote", "prompt": "work", "isolation": "remote"},
            ToolKind.AGENT_START,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            "remote",
        ),
        (
            "SendMessage",
            {"to": "agent-1", "message": "hello"},
            ToolKind.AGENT_MESSAGE,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "SubagentHandback",
            {"message": "finished cleanly"},
            ToolKind.AGENT_REPORT,
            frozenset({Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "AskUserQuestion",
            {
                "questions": [
                    {
                        "header": "Style",
                        "question": "Tabs or spaces?",
                        "options": [{"label": "Spaces", "description": "4 spaces"}],
                    }
                ]
            },
            ToolKind.QUESTION,
            frozenset({Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "WebFetch",
            {"url": "https://example.com", "prompt": "read"},
            ToolKind.WEB,
            frozenset({Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "WebSearch",
            {"query": "calu"},
            ToolKind.WEB,
            frozenset({Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "EnterWorktree",
            {"name": "wt-1"},
            ToolKind.OTHER,
            frozenset(
                {Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE, Flag.CREATES_WORKTREE}
            ),
            None,
        ),
        (
            "ExitWorktree",
            {"action": "keep"},
            ToolKind.OTHER,
            frozenset({Flag.WRITES_NO_PROJECT_FILE, Flag.SPECIAL_RULES}),
            None,
        ),
        (
            "ExitWorktree",
            {"action": "remove", "discard_changes": True},
            ToolKind.OTHER,
            frozenset({Flag.WRITES_NO_PROJECT_FILE, Flag.SPECIAL_RULES, Flag.DISCARDS_WORKTREE}),
            None,
        ),
        (
            "DesignSync",
            {"method": "finalize_plan", "localDir": "plans"},
            ToolKind.OTHER,
            frozenset({Flag.SPECIAL_RULES}),
            None,
        ),
        ("RemoteTrigger", {"action": "run"}, ToolKind.OTHER, frozenset(), "remote"),
        (
            "CronCreate",
            {"cron": "* * * * *", "prompt": "hi", "durable": True},
            ToolKind.OTHER,
            frozenset(),
            "persistent",
        ),
        (
            "CronCreate",
            {"cron": "* * * * *", "prompt": "hi", "durable": False},
            ToolKind.OTHER,
            frozenset(),
            None,
        ),
        (
            "TodoWrite",
            {"todos": []},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "TaskCreate",
            {"subject": "x"},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "TaskUpdate",
            {"id": "1"},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "TaskList",
            {},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "TaskGet",
            {"id": "1"},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "Skill",
            {"skill": "test"},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "ToolSearch",
            {"query": "git"},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "ExitPlanMode",
            {},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        (
            "EnterPlanMode",
            {},
            ToolKind.OTHER,
            frozenset({Flag.UNCHECKED_BY_DEFAULT, Flag.WRITES_NO_PROJECT_FILE}),
            None,
        ),
        ("CronDelete", {"id": "1"}, ToolKind.OTHER, frozenset(), None),
        ("CronList", {}, ToolKind.OTHER, frozenset(), None),
        (
            "ScheduleWakeup",
            {"delaySeconds": 60, "prompt": "next"},
            ToolKind.OTHER,
            frozenset(),
            None,
        ),
        ("Workflow", {"name": "w"}, ToolKind.OTHER, frozenset(), None),
        ("TaskStop", {"task_id": "t1"}, ToolKind.OTHER, frozenset(), None),
        ("ListAgents", {}, ToolKind.OTHER, frozenset(), None),
        ("PushNotification", {"message": "hi"}, ToolKind.OTHER, frozenset(), None),
        ("ReportFindings", {"findings": []}, ToolKind.OTHER, frozenset(), None),
        ("mcp__fs__read_file", {"path": "/etc/passwd"}, ToolKind.OTHER, frozenset(), None),
        ("BrandNewFutureTool", {"x": 1}, ToolKind.OTHER, frozenset(), None),
    ],
)
def test_claude_vocabulary_table(
    name: str,
    raw: dict[str, Any],
    expected_kind: ToolKind,
    expected_flags: frozenset[Flag],
    expected_unsupervised: str | None,
) -> None:
    call = CLAUDE_VOCABULARY.call(name, raw)
    assert call.kind is expected_kind
    assert call.name == name
    assert call.raw is raw
    assert call.flags == expected_flags
    assert call.unsupervised == expected_unsupervised


@pytest.mark.parametrize(
    ("name", "raw", "subject", "paths"),
    [
        ("Bash", {"command": "ls", "description": "List files"}, "ls", []),
        ("Edit", {"file_path": "a.py"}, "a.py", [("a.py", True)]),
        ("Write", {"file_path": "a.py"}, "a.py", [("a.py", True)]),
        ("MultiEdit", {"file_path": "a.py"}, "a.py", [("a.py", True)]),
        ("NotebookEdit", {"notebook_path": "a.ipynb"}, "a.ipynb", [("a.ipynb", True)]),
        ("Read", {"file_path": "a.py"}, "a.py", [("a.py", False)]),
        ("Grep", {"path": "src", "pattern": "x"}, "src", [("src", False)]),
    ],
)
def test_the_subject_and_the_paths_the_rules_go_by(
    name: str, raw: dict[str, Any], subject: str, paths: list[tuple[str, bool]]
) -> None:
    """The clients show the subject: a command is its command line and not Claude's words
    about it. The deny list for writing holds for a path that is written."""
    call = CLAUDE_VOCABULARY.call(name, raw)
    assert call.subject == subject
    assert [(used.path, used.write) for used in call.paths] == paths


def test_a_command_the_parser_gives_up_on_can_still_be_decoded() -> None:
    """A call is decoded in places that are not prepared for an error (R33). A command that
    names the schedule file and cannot be read counts as one that writes it."""
    nested = "(" * 2000 + "cat .claude/scheduled_tasks.json" + ")" * 2000
    assert CLAUDE_VOCABULARY.call("Bash", {"command": nested}).unsupervised == "persistent"
    assert CLAUDE_VOCABULARY.call("Bash", {"command": "(" * 2000}).unsupervised is None


def test_every_known_and_documented_tool_has_consistent_flags() -> None:
    assert CLAUDE_VOCABULARY.known_tools() == CLAUDE_KNOWN_TOOLS
    for name in CLAUDE_READ_ONLY_TOOLS:
        call = CLAUDE_VOCABULARY.call(name, {})
        assert Flag.UNCHECKED_BY_DEFAULT in call.flags, name
        assert Flag.WRITES_NO_PROJECT_FILE in call.flags, name
    for name in CLAUDE_EDIT_TOOLS:
        call = CLAUDE_VOCABULARY.call(name, {"file_path": "x.py", "notebook_path": "x.ipynb"})
        assert call.kind is ToolKind.EDIT, name
        assert call.change is not None, name
    for name in CLAUDE_SHELL_TOOLS:
        call = CLAUDE_VOCABULARY.call(name, {"command": "echo hi"})
        assert call.kind is ToolKind.COMMAND, name
        assert call.command is not None, name
        assert call.command.line == "echo hi"
    for name in TOOL_DOCS:
        assert CLAUDE_VOCABULARY.describe(name) == legacy_describe(name)
    assert CLAUDE_VOCABULARY.describe("mcp__x__y") == legacy_describe("mcp__x__y")
    assert CLAUDE_VOCABULARY.describe("UnknownTool") == legacy_describe("UnknownTool")


def test_claude_vocabulary_detailed_payloads(tmp_path: Path) -> None:
    # Bash fields and schedule-file detection
    bash = CLAUDE_VOCABULARY.call(
        "Bash",
        {
            "command": "echo '[]' > .claude/scheduled_tasks.json",
            "description": "write schedule",
            "run_in_background": True,
            "dangerouslyDisableSandbox": True,
            "timeout": 5000,
        },
        cwd=tmp_path,
    )
    assert bash.command is not None
    assert bash.command.line == "echo '[]' > .claude/scheduled_tasks.json"
    assert bash.command.description == "write schedule"
    assert bash.command.background is True
    assert bash.command.asks_outside_sandbox is True
    assert bash.command.watch is False
    assert bash.command.timeout_ms == 5000
    assert bash.unsupervised == "persistent"

    # Truthy non-bool dangerouslyDisableSandbox does NOT count as True
    bash_nonbool = CLAUDE_VOCABULARY.call("Bash", {"command": "ls", "dangerouslyDisableSandbox": 1})
    assert bash_nonbool.command is not None
    assert bash_nonbool.command.asks_outside_sandbox is False

    # Monitor with command sets watch=True and background=True
    mon = CLAUDE_VOCABULARY.call(
        "Monitor", {"command": "tail -f log", "description": "watch", "timeout_ms": 120_000}
    )
    assert mon.command is not None
    assert mon.command.watch is True
    assert mon.command.background is True
    assert mon.command.timeout_ms == 120_000

    # Read defaults
    read_default = CLAUDE_VOCABULARY.call("Read", {"file_path": "a.py"})
    assert read_default.read is not None
    assert read_default.read.paths == ("a.py",)
    assert read_default.read.first_line == 1
    assert read_default.read.line_count == 2000
    assert read_default.paths == (PathUse("a.py", write=False),)

    read_empty = CLAUDE_VOCABULARY.call("Read", {})
    assert read_empty.read is not None
    assert read_empty.read.paths == ()
    assert read_empty.paths == (PathUse(".", write=False),)

    # Grep and Glob search payloads
    grep = CLAUDE_VOCABULARY.call("Grep", {"pattern": "foo", "path": "src", "glob": "*.py"})
    assert grep.read is not None
    assert grep.read.only_files == "*.py"
    assert grep.read.reads_contents is True
    assert grep.read.pattern_is_glob is False
    assert grep.paths == (PathUse("src", write=False, recursive=True, include_ignored=False),)

    glob = CLAUDE_VOCABULARY.call("Glob", {"pattern": "/etc/*.conf"})
    assert glob.read is not None
    assert glob.read.pattern_is_glob is True
    assert glob.read.reads_contents is False
    assert glob.paths == (PathUse("/etc/*.conf", write=False, recursive=False),)

    # Agent background defaults and isolation
    ag_default = CLAUDE_VOCABULARY.call(
        "Agent",
        {"description": "d", "prompt": "p", "subagent_type": "Explore", "isolation": "worktree"},
    )
    assert ag_default.agent is not None
    assert ag_default.agent.background is True
    assert ag_default.agent.isolation == "worktree"
    assert ag_default.agent.type == "Explore"

    for falsy in (False, 0, "false", "0", "no", "FALSE"):
        ag_fg = CLAUDE_VOCABULARY.call("Agent", {"prompt": "p", "run_in_background": falsy})
        assert ag_fg.agent is not None
        assert ag_fg.agent.background is False

    # SendMessage fallback to content
    msg = CLAUDE_VOCABULARY.call("SendMessage", {"to": "a1", "content": "hi", "summary": "greet"})
    assert msg.agent is not None
    assert msg.agent.to == "a1"
    assert msg.agent.prompt == "hi"
    assert msg.agent.description == "greet"

    # DesignSync paths
    ds_plan = CLAUDE_VOCABULARY.call("DesignSync", {"method": "finalize_plan"})
    assert ds_plan.paths == (
        PathUse(
            ".",
            write=False,
            recursive=True,
            include_ignored=True,
            via="uploaded by DesignSync finalize_plan",
        ),
    )
    ds_files = CLAUDE_VOCABULARY.call(
        "DesignSync",
        {
            "method": "write_files",
            "files": [{"localPath": "a.md"}, {"localPath": 123}, "bad", {"localPath": "b.md"}],
        },
    )
    assert ds_files.paths == (
        PathUse(
            "a.md",
            write=False,
            recursive=True,
            include_ignored=True,
            via="uploaded by DesignSync write_files",
        ),
        PathUse(
            "b.md",
            write=False,
            recursive=True,
            include_ignored=True,
            via="uploaded by DesignSync write_files",
        ),
    )

    # AskUserQuestion parsing (malformed entries skipped)
    q = CLAUDE_VOCABULARY.call(
        "AskUserQuestion",
        {
            "questions": [
                "not-a-dict",
                {
                    "header": "H",
                    "question": "Pick one",
                    "multiSelect": True,
                    "options": ["bad", {"label": "A", "description": "first"}, {"label": "B"}],
                },
            ]
        },
    )
    assert len(q.questions) == 1
    assert q.questions[0].header == "H"
    assert q.questions[0].question == "Pick one"
    assert q.questions[0].multi_select is True
    assert [(o.label, o.description) for o in q.questions[0].options] == [("A", "first"), ("B", "")]


# ---------------------------------------------------------------------------
# FileChange.result vs oracles (design section 4.2 & T6)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_name", "tool_input", "before"),
    [
        # Well-formed Write / Edit / MultiEdit
        ("Write", {"file_path": "f.py", "content": "hello\n"}, None),
        ("Write", {"file_path": "f.py", "content": "new\n"}, "old\n"),
        ("Write", {"file_path": "f.py", "content": ""}, "old\n"),
        ("Edit", {"file_path": "f.py", "old_string": "a", "new_string": "b"}, "a a"),
        (
            "Edit",
            {"file_path": "f.py", "old_string": "a", "new_string": "b", "replace_all": True},
            "a a",
        ),
        ("Edit", {"file_path": "f.py", "old_string": "missing", "new_string": "b"}, "a"),
        ("Edit", {"file_path": "f.py", "old_string": "", "new_string": "init"}, None),
        ("Edit", {"file_path": "f.py", "old_string": "", "new_string": "init"}, ""),
        ("Edit", {"file_path": "f.py", "old_string": "", "new_string": "init"}, "nonempty"),
        (
            "MultiEdit",
            {
                "file_path": "f.py",
                "edits": [
                    {"old_string": "one", "new_string": "1"},
                    {"old_string": "two", "new_string": "2", "replace_all": True},
                ],
            },
            "one two two",
        ),
        # Malformed inputs
        ("Write", {"file_path": "f.py", "content": 123}, "old"),
        ("Write", {"file_path": "f.py"}, "old"),
        ("Edit", {"file_path": "f.py", "old_string": 1, "new_string": "b"}, "1"),
        ("Edit", {"file_path": "f.py", "old_string": "a", "new_string": None}, "a"),
        (
            "Edit",
            {"file_path": "f.py", "old_string": "a", "new_string": "b", "replace_all": "yes"},
            "a a",
        ),
        ("MultiEdit", {"file_path": "f.py", "edits": []}, "abc"),
        ("MultiEdit", {"file_path": "f.py", "edits": ["not-a-dict"]}, "abc"),
        ("MultiEdit", {"file_path": "f.py", "edits": "not-a-list"}, "abc"),
        ("NotebookEdit", {"notebook_path": "nb.ipynb", "new_source": "x"}, "{}"),
    ],
)
def test_file_change_result_matches_strict_oracle(
    tool_name: str, tool_input: dict[str, Any], before: str | None
) -> None:
    call = CLAUDE_VOCABULARY.call(tool_name, tool_input)
    assert call.change is not None
    actual = call.change.result(before)
    expected_bytes = oracle_expected_edit(
        tool_name, tool_input, before.encode("utf-8") if before is not None else None
    )
    expected = expected_bytes.decode("utf-8") if expected_bytes is not None else None
    assert actual == expected


def test_file_change_result_pins_all_seven_section_4_2_rows(tmp_path: Path) -> None:
    """Pin `FileChange.result` on every row of design section 4.2 against both oracles."""
    existing = tmp_path / "f.py"
    missing = tmp_path / "missing.py"

    # Row 1: old_string == "" on non-empty file -> None (lenient oracle inserted at start)
    existing.write_text("abc", encoding="utf-8")
    inp1 = {"file_path": str(existing), "old_string": "", "new_string": "X"}
    c1 = CLAUDE_VOCABULARY.call("Edit", inp1).change
    assert c1 is not None
    assert c1.result("abc") is None
    assert oracle_expected_edit("Edit", inp1, b"abc") is None
    assert oracle_edited_contents(
        Step(tool_name="Edit", tool_input=inp1, cwd=str(tmp_path)), existing
    ) == ("abc", "Xabc")

    # Row 2: old_string == "" and file missing -> new_string (lenient oracle returned None)
    inp2 = {"file_path": str(missing), "old_string": "", "new_string": "hello"}
    c2 = CLAUDE_VOCABULARY.call("Edit", inp2).change
    assert c2 is not None
    assert c2.result(None) == "hello"
    assert oracle_expected_edit("Edit", inp2, None) == b"hello"
    assert (
        oracle_edited_contents(Step(tool_name="Edit", tool_input=inp2, cwd=str(tmp_path)), missing)
        is None
    )

    # Row 3: non-string content / old_string / new_string -> None (lenient oracle called str())
    inp3 = {"file_path": str(existing), "content": 42}
    c3 = CLAUDE_VOCABULARY.call("Write", inp3).change
    assert c3 is not None
    assert c3.result("abc") is None
    assert oracle_expected_edit("Write", inp3, b"abc") is None
    assert oracle_edited_contents(
        Step(tool_name="Write", tool_input=inp3, cwd=str(tmp_path)), existing
    ) == ("abc", "42")

    # Row 4: replace_all truthy non-bool -> first occurrence only (lenient oracle replaced all)
    existing.write_text("x x", encoding="utf-8")
    inp4 = {"file_path": str(existing), "old_string": "x", "new_string": "y", "replace_all": 1}
    c4 = CLAUDE_VOCABULARY.call("Edit", inp4).change
    assert c4 is not None
    assert c4.result("x x") == "y x"
    assert oracle_expected_edit("Edit", inp4, b"x x") == b"y x"
    assert oracle_edited_contents(
        Step(tool_name="Edit", tool_input=inp4, cwd=str(tmp_path)), existing
    ) == ("x x", "y y")

    # Row 5: MultiEdit with empty edits list -> None (lenient oracle returned unchanged)
    inp5 = {"file_path": str(existing), "edits": []}
    c5 = CLAUDE_VOCABULARY.call("MultiEdit", inp5).change
    assert c5 is not None
    assert c5.result("x x") is None
    assert oracle_expected_edit("MultiEdit", inp5, b"x x") is None
    assert oracle_edited_contents(
        Step(tool_name="MultiEdit", tool_input=inp5, cwd=str(tmp_path)), existing
    ) == ("x x", "x x")

    # Row 6: MultiEdit entry not an object -> None (lenient oracle raised AttributeError)
    inp6 = {"file_path": str(existing), "edits": ["oops"]}
    c6 = CLAUDE_VOCABULARY.call("MultiEdit", inp6).change
    assert c6 is not None
    assert c6.result("x x") is None
    assert oracle_expected_edit("MultiEdit", inp6, b"x x") is None
    with pytest.raises(AttributeError):
        oracle_edited_contents(
            Step(tool_name="MultiEdit", tool_input=inp6, cwd=str(tmp_path)), existing
        )

    # Row 7: old_string occurs more than once, no replace_all -> first occurrence (both agree)
    inp7 = {"file_path": str(existing), "old_string": "x", "new_string": "y"}
    c7 = CLAUDE_VOCABULARY.call("Edit", inp7).change
    assert c7 is not None
    assert c7.result("x x") == "y x"
    assert oracle_expected_edit("Edit", inp7, b"x x") == b"y x"
    assert oracle_edited_contents(
        Step(tool_name="Edit", tool_input=inp7, cwd=str(tmp_path)), existing
    ) == ("x x", "y x")


def test_file_change_direct_api() -> None:
    assert FileChange(path="a.py", whole="hi").result(None) == "hi"
    assert FileChange(path="a.py").result("abc") is None
    assert FileChange(path="a.py", replacements=()).result("abc") is None
    assert FileChange(path="a.py", replacements=(Replacement("a", "b"),)).result("aa") == "ba"
    assert (
        FileChange(path="a.py", replacements=(Replacement("a", "b", every=True),)).result("aa")
        == "bb"
    )


def test_vocabulary_helpers_and_step_call(tmp_path: Path) -> None:
    # whole_file
    assert CLAUDE_VOCABULARY.whole_file("src/a.py", "x = 1\n") == (
        "Write",
        {"file_path": "src/a.py", "content": "x = 1\n"},
    )

    # unknown_tools matches legacy
    offered = ["Bash", "Read", "mcp__local__tool", "NewTool", "ConfiguredTool"]
    configured = {"ConfiguredTool": Route.COMMAND}
    assert CLAUDE_VOCABULARY.unknown_tools(offered, configured) == unknown_tools(
        offered, configured
    )

    # workspace_relative_input
    inside = tmp_path / "src" / "a.py"
    outside = Path("/tmp/other-outside-file.py")
    rel = CLAUDE_VOCABULARY.workspace_relative_input(
        {"file_path": str(inside), "notebook_path": str(outside), "other": 1},
        tmp_path,
    )
    assert rel == {"file_path": "src/a.py", "notebook_path": str(outside), "other": 1}

    # relay_instruction round-trips through own_words
    wrapped = CLAUDE_VOCABULARY.relay_instruction("tests", "a1", "run them again")
    assert own_words(wrapped) == "run them again"
    assert 'to: "a1"' in wrapped

    # isolation_note
    cfg = Config(
        claude=ClaudeConfig(
            sandbox=SandboxConfig(
                enabled=True,
                allow_unsandboxed_commands=True,
                excluded_commands=["scripts/db-tests.sh *"],
            )
        )
    )
    bash_unsandboxed = CLAUDE_VOCABULARY.call(
        "Bash", {"command": "pytest", "dangerouslyDisableSandbox": True}
    )
    assert "OUTSIDE" in CLAUDE_VOCABULARY.isolation_note(bash_unsandboxed, cfg)
    bash_excluded = CLAUDE_VOCABULARY.call("Bash", {"command": "scripts/db-tests.sh -q"})
    assert "may run OUTSIDE" in CLAUDE_VOCABULARY.isolation_note(bash_excluded, cfg)
    mon_cmd = CLAUDE_VOCABULARY.call("Monitor", {"command": "scripts/db-tests.sh -q"})
    assert CLAUDE_VOCABULARY.isolation_note(mon_cmd, cfg) == ""
    edit_call = CLAUDE_VOCABULARY.call(
        "Edit", {"file_path": "a.py", "old_string": "a", "new_string": "b"}
    )
    assert CLAUDE_VOCABULARY.isolation_note(edit_call, cfg) == ""

    # Step.call resolves via Step.harness and passes cwd
    step = Step(
        tool_name="Bash",
        tool_input={"command": "echo '{}' > .claude/scheduled_tasks.json"},
        cwd=str(tmp_path),
    )
    assert step.harness == "claude"
    assert step.call.kind is ToolKind.COMMAND
    assert step.call.unsupervised == "persistent"
