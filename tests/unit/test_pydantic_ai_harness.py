"""calu's own coding agent on Pydantic AI: its tools, its sandbox, its turns and its files.

The model is a scripted `FunctionModel`, so nothing is sent anywhere. The tests write below
`tmp_path`, run git and small shell commands there, and two of them start bubblewrap.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo as PaiAgentInfo
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from calu.checkers.model import Step, SubagentResult
from calu.checkers.policy import Route, ToolPolicy
from calu.checkers.search import searched_files
from calu.config import Config
from calu.disguise import NAME
from calu.harness.adapters.pydantic_ai.archive import PydanticAiArchive
from calu.harness.adapters.pydantic_ai.config import PYDANTIC_AI_SETTINGS_BRIDGE, PydanticAiConfig
from calu.harness.adapters.pydantic_ai.harness import PYDANTIC_AI_HARNESS
from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.adapters.pydantic_ai.vocabulary import PYDANTIC_AI_VOCABULARY
from calu.harness.api import (
    NOT_FROM_USER,
    FileChange,
    Flag,
    Fork,
    ForkRefused,
    GateResult,
    HumanAnswer,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    SideQuestionFailed,
    ToolKind,
    Verdict,
)
from calu.harness.api.runner import SIDE_QUESTION
from calu.harness.pydantic_ai import loop, tools
from calu.harness.pydantic_ai.compaction import GO_ON
from calu.harness.pydantic_ai.sandbox import (
    OUTPUT_HEAD_BYTES,
    OUTPUT_TAIL_BYTES,
    _Output,
    clean_shell_env,
    run_shell_command,
    sandbox_prefix,
    sandbox_problem,
)
from calu.harness.pydantic_ai.storage import ConversationStore
from calu.harness.pydantic_ai.tools import (
    change_file,
    confine_path,
    find_files,
    find_lines,
    read_lines,
)
from calu.protocol.messages import (
    AssistantText,
    AssistantThinking,
    Event,
    Log,
    ToolResult,
    ToolUse,
    TurnResult,
    UserInput,
)

pytestmark = pytest.mark.anyio


def git(repo: Path, *arguments: str) -> None:
    """Run git in a test repository.

    Args:
        repo: The repository.
        *arguments: The command.
    """
    subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True)


# ---------------------------------------------------------------------------- Sandbox


def test_commands_get_no_key_and_no_start_file() -> None:
    """The providers' keys, `BASH_ENV` and the names in `hidden_env` are left out; the rest of
    the environment stays."""
    env = clean_shell_env(
        frozenset({"MY_SECRET"}),
        {
            "PATH": "/usr/bin:/bin",
            "ANTHROPIC_API_KEY": "a",
            "OPENAI_API_KEY": "b",
            "MISTRAL_API_KEY": "c",
            "BASH_ENV": "/tmp/evil.sh",
            "MY_SECRET": "d",
        },
    )
    assert env == {"PATH": "/usr/bin:/bin", "CALU_INSIDE_SESSION": "1"}


def test_the_project_is_mounted_after_tmp_and_the_hidden_places_last(tmp_path: Path) -> None:
    """bubblewrap applies its mounts in order. The empty /tmp comes first, so a project below
    /tmp stays; a hidden place comes last, so nothing uncovers it."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".netrc").write_text("password", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()

    argv = sandbox_prefix(project, network=False, home=home)
    text = " ".join(argv)
    places = [
        text.index(part)
        for part in (
            "--tmpfs /tmp ",
            f"--bind {project} {project}",
            f"--tmpfs {home / '.ssh'}",
        )
    ]
    assert places == sorted(places)
    assert text.index(f"--ro-bind /dev/null {home / '.netrc'}") > places[1]
    assert "--unshare-net" in argv
    assert "--unshare-net" not in sandbox_prefix(project, network=True, home=home)


async def test_a_sandboxed_command_writes_only_in_the_project(tmp_path: Path) -> None:
    """Runs bubblewrap for real; skipped where it cannot start. The project is writable, the
    directory beside it is not, and a private key cannot be read. The sandbox is started without
    network, which is not checked here."""
    project = tmp_path / "project"
    project.mkdir()
    if problem := sandbox_problem(project, network=False):
        pytest.skip(problem)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("private", encoding="utf-8")
    command = (
        f"echo in > made.txt; echo out > {tmp_path}/made.txt; "
        f"cat {home}/.ssh/id_ed25519; ls /sys/class/net"
    )
    status, output = await run_shell_command(
        command,
        project,
        env=clean_shell_env(),
        prefix=sandbox_prefix(project, network=False, home=home),
        timeout_s=20,
    )
    assert status == 0
    assert (project / "made.txt").read_text(encoding="utf-8") == "in\n"
    assert not (tmp_path / "made.txt").exists()
    assert "private" not in output


async def test_a_long_output_keeps_its_beginning_and_its_end(tmp_path: Path) -> None:
    """10 MB of output are not collected: the first and the last part stay, and a line between
    them says how much is missing. A character of several bytes is never cut in two pieces."""
    command = "echo first; yes ä | head -c 10000000; echo; echo last"
    status, output = await run_shell_command(
        command, tmp_path, env=clean_shell_env(), prefix=[], timeout_s=30
    )
    assert status == 0
    assert output.startswith("first\n") and output.endswith("last\n")
    assert len(output.encode()) < 40_000
    assert re.search(r"\[\d+ bytes of output left out\]", output)

    # Written in two pieces, with the character split between them.
    split = r"printf '\303'; sleep 0.3; printf '\244\n'"
    _, output = await run_shell_command(
        split, tmp_path, env=clean_shell_env(), prefix=[], timeout_s=30
    )
    assert output == "ä\n"


async def test_a_command_is_stopped_with_everything_it_started(tmp_path: Path) -> None:
    """When the time is up, the command's children end too, also one in the background."""
    command = "(sleep 1.5; touch late.txt) & echo begun; sleep 30"
    status, output = await run_shell_command(
        command, tmp_path, env=clean_shell_env(), prefix=[], timeout_s=0.5
    )
    assert status == 124
    assert "begun" in output and "stopped after 0.5 s" in output
    await anyio.sleep(1.5)
    assert not (tmp_path / "late.txt").exists()


# ---------------------------------------------------------------------------- Files


def test_a_path_that_leaves_the_project_is_refused(tmp_path: Path) -> None:
    """By "..", by an absolute path, and through a link, to a file or a directory."""
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    (project / "ok.txt").write_text("fine", encoding="utf-8")
    (project / "file-link").symlink_to(tmp_path / "secret.txt")
    (project / "directory-link").symlink_to(tmp_path)

    assert confine_path(project, "ok.txt") == project / "ok.txt"
    assert confine_path(project, str(project / "new" / "file.py")) == project / "new" / "file.py"
    for path in (
        "../secret.txt",
        str(tmp_path / "secret.txt"),
        "file-link",
        "directory-link/secret.txt",
    ):
        with pytest.raises(ValueError, match="outside the project"):
            confine_path(project, path)
    with pytest.raises(ValueError, match="empty"):
        confine_path(project, " ")


def test_read_lines_numbers_them_and_never_returns_more_than_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window of lines; the cut of a long read and of one huge line; a binary file."""
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    assert read_lines(tmp_path, "a.txt", 2, 2) == (True, "2: two\n3: three")
    assert read_lines(tmp_path, "a.txt", 9, 2) == (True, "(no lines there)")

    monkeypatch.setattr(tools, "MAX_READ_CHARS", 10)
    assert read_lines(tmp_path, "a.txt", 1, 9) == (
        True,
        "1: one\n2: two\n... [cut here; read on from line 3]",
    )
    (tmp_path / "huge.txt").write_text("x" * 1000, encoding="utf-8")
    assert read_lines(tmp_path, "huge.txt", 1, 9) == (
        True,
        "... [cut here; line 1 is too long]",
    )
    # The lines after a huge one keep their numbers, also if it is as long as one or two pieces.
    for length in (10, 11, 22, 1000):
        (tmp_path / "huge.txt").write_text("x" * length + "\ntwo\nthree\n", encoding="utf-8")
        assert read_lines(tmp_path, "huge.txt", 2, 1) == (True, "2: two")
        assert read_lines(tmp_path, "huge.txt", 3, 9) == (True, "3: three")
    (tmp_path / "b.bin").write_bytes(b"\0\1\2")
    assert read_lines(tmp_path, "b.bin", 1, 9) == (False, "b.bin is a binary file")
    assert read_lines(tmp_path, "none", 1, 9) == (False, "there is no file none")


def test_an_edit_keeps_the_line_ends_of_the_file(tmp_path: Path) -> None:
    """Only the replaced text changes in a file with Windows line ends. Text that is not there
    changes nothing and is an error."""
    (tmp_path / "dos.txt").write_bytes(b"a = 1\r\nb = 1\r\n")
    edit = PYDANTIC_AI_VOCABULARY.call(
        "edit_file", {"path": "dos.txt", "old_string": "a = 1", "new_string": "a = 2"}
    )
    assert edit.change is not None
    assert change_file(tmp_path, edit.change)[0]
    assert (tmp_path / "dos.txt").read_bytes() == b"a = 2\r\nb = 1\r\n"
    done, said = change_file(tmp_path, edit.change)
    assert not done and "does not occur" in said
    assert change_file(tmp_path, FileChange("new/x.py", whole="x = 1\n"))[0]
    assert (tmp_path / "new" / "x.py").read_text(encoding="utf-8") == "x = 1\n"


@pytest.fixture
def searched(tmp_path: Path) -> Path:
    """Make a repository with a git-ignored `.env`, a link that leaves it, and code.

    Args:
        tmp_path: Where it is made, in `project`.

    Returns:
        The repository.
    """
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(project))
    (tmp_path / "outside.py").write_text("TOKEN = 'outside'\n", encoding="utf-8")
    (project / ".gitignore").write_text(".env\n", encoding="utf-8")
    (project / ".env").write_text("TOKEN=ignored\n", encoding="utf-8")
    (project / "src" / "a.py").write_text("x = 1\nTOKEN = 'mine'\n", encoding="utf-8")
    (project / "src" / "b.txt").write_text("TOKEN in text\n", encoding="utf-8")
    (project / "src" / "link.py").symlink_to(tmp_path / "outside.py")
    return project


def test_a_search_reads_only_what_the_rules_were_shown(searched: Path) -> None:
    """Neither the ignored `.env` nor the file behind the link. Everything read is in the
    listing that the rules check the deny list against."""
    done, found = find_lines(searched, ".", "", "TOKEN")
    assert done
    assert found.splitlines() == ["src/a.py:2:TOKEN = 'mine'", "src/b.txt:1:TOKEN in text"]
    assert find_lines(searched, "src", "*.py", "TOKEN") == (True, "src/a.py:2:TOKEN = 'mine'")
    assert find_lines(searched, "src/b.txt", "", "TOKEN") == (True, "src/b.txt:1:TOKEN in text")
    assert find_files(searched, ".", "*.py") == (True, "src/a.py")
    shown = {Path(path).relative_to(searched).as_posix() for path in searched_files(searched).files}
    assert set(find_files(searched, ".", "")[1].splitlines()) <= shown

    done, said = find_lines(searched, ".", "", "(")
    assert not done and "not a regular expression" in said


def test_a_glob_with_a_path_starts_in_the_project(tmp_path: Path) -> None:
    """In a project below a directory `src`, `src/**/*.py` finds the project's own `src` only,
    from the project directory and from `src` itself."""
    project = tmp_path / "src" / "project"
    for name in ("src/a.py", "tests/b.py"):
        (project / name).parent.mkdir(parents=True)
        (project / name).write_text("x = 1\n", encoding="utf-8")
    assert find_files(project, ".", "src/**/*.py") == (True, "src/a.py")
    assert find_files(project, "src", "src/**/*.py") == (True, "src/a.py")
    assert find_files(project, "src", "src/*.py") == (True, "src/a.py")


def test_a_search_says_when_it_left_something_out(
    searched: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More matches than are shown, and a listing that stopped early."""
    monkeypatch.setattr(tools, "MAX_FOUND_LINES", 1)
    assert find_lines(searched, ".", "", "TOKEN")[1].splitlines() == [
        "src/a.py:2:TOKEN = 'mine'",
        "... [cut after 1; narrow the search down]",
    ]
    monkeypatch.setattr("calu.checkers.search.LIMIT", 1)
    assert "not every file was looked at" in find_files(searched, ".", "")[1]


def test_a_search_says_that_it_skipped_a_large_text_file(searched: Path) -> None:
    """The pattern is in a text file above the limit, which is counted also if it is named
    itself. A file of the size of the limit is searched, and a large binary file is not
    mentioned."""
    limit = tools.grep_child.MAX_FILE_BYTES
    needle = b"NEEDLE\n"
    (searched / "large.log").write_bytes(needle + b"x" * limit)
    (searched / "large.bin").write_bytes(b"\0" + needle + b"x" * limit)
    (searched / "just.log").write_bytes(needle + b"x" * (limit - len(needle)))
    said = "[1 files larger than 1 MiB were not searched]"
    assert find_lines(searched, ".", "", "NEEDLE") == (True, f"just.log:1:NEEDLE\n{said}")
    assert find_lines(searched, "large.log", "", "NEEDLE") == (True, said)
    assert find_lines(searched, "src", "", "NEEDLE") == (True, "(nothing found)")


def test_a_regular_expression_without_an_end_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pattern that backtracks for ever costs `GREP_TIMEOUT_S` and is an error."""
    (tmp_path / "a.txt").write_text("a" * 60 + "!\n", encoding="utf-8")
    monkeypatch.setattr(tools, "GREP_TIMEOUT_S", 1.0)
    done, said = find_lines(tmp_path, ".", "", "(a+)+$")
    assert not done and "longer than 1 s" in said


def test_the_search_process_gets_no_variable_of_this_process(
    searched: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent's commands could read them there. Among them are keys that `asuser.child` alone
    lets through: `ANTHROPIC_API_KEY` and names calu knows nothing about."""
    names = ("ANTHROPIC_API_KEY", "MISTRAL_API_KEY", "AWS_SECRET_ACCESS_KEY", "PROBE_PLAIN")
    for name in names:
        monkeypatch.setenv(name, "x")
    script = tmp_path / "names.py"
    script.write_text(
        "import json, os\n"
        f"lines = ['ran', *(n for n in {names!r} if n in os.environ)]\n"
        "print(json.dumps({'lines': lines, 'too_large': 0}))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tools.grep_child, "__file__", str(script))
    assert find_lines(searched, ".", "", "TOKEN") == (True, "ran")


def test_the_search_finds_files_whose_names_are_not_ascii(tmp_path: Path) -> None:
    """The search process has no locale variable and still opens these files."""
    (tmp_path / "gr\u00f6\u00dfe.txt").write_text("TOKEN \u00fc\n", encoding="utf-8")
    assert find_lines(tmp_path, ".", "", "\u00fc$") == (True, "gr\u00f6\u00dfe.txt:1:TOKEN \u00fc")


# ---------------------------------------------------------------------------- Adapter


def test_the_network_follows_the_projects_policy() -> None:
    """Off by default. "full" opens it; "proxy" is not possible and is said to be "none"."""
    bridge = PYDANTIC_AI_SETTINGS_BRIDGE
    config = Config(harness="pydantic_ai")
    assert config.pydantic_ai.sandbox_network is False
    full = bridge.with_network_policy(config, "full")
    assert full.pydantic_ai.sandbox_network is True and bridge.network_gap(full, "full") == ""
    for policy in ("none", "proxy"):
        assert bridge.with_network_policy(full, policy).pydantic_ai.sandbox_network is False
    assert bridge.network_gap(config, "none") == ""
    assert "no filtering proxy" in bridge.network_gap(config, "proxy")
    open_wide = Config(pydantic_ai=PydanticAiConfig(sandbox=False))
    assert "reach the whole network" in bridge.network_gap(open_wide, "none")


def test_the_seven_tools_are_decoded(tmp_path: Path) -> None:
    """The kind, flags and payload of seven of the nine tools (not of `write_todos` and
    `start_subagent`), and the sandbox line of a command."""
    v = PYDANTIC_AI_VOCABULARY

    sh = v.call("shell", {"command": "pytest -q", "description": "Run tests", "timeout_s": 30})
    assert sh.kind is ToolKind.COMMAND
    assert sh.command is not None and sh.command.line == "pytest -q"
    assert sh.command.timeout_ms == 30_000
    assert v.isolation_note(sh, Config()) == ""
    bare = Config(pydantic_ai=PydanticAiConfig(sandbox=False))
    assert v.isolation_note(sh, bare).startswith("there is none")

    rd = v.call("read_file", {"path": "a.py", "offset": 5, "limit": 20})
    assert rd.kind is ToolKind.READ
    assert Flag.UNCHECKED_BY_DEFAULT in rd.flags
    assert rd.read is not None and (rd.read.first_line, rd.read.line_count) == (5, 20)
    assert (rd.paths[0].path, rd.paths[0].write) == ("a.py", False)
    assert v.isolation_note(rd, bare) == ""

    ed = v.call(
        "edit_file",
        {"path": "a.py", "old_string": "foo", "new_string": "bar", "replace_all": True},
    )
    assert ed.kind is ToolKind.EDIT and ed.paths[0].write is True
    assert ed.change is not None and ed.change.result("foo and foo") == "bar and bar"

    wr = v.call("write_file", {"path": "b.py", "content": "x = 1\n"})
    assert wr.change is not None and wr.change.result("old") == "x = 1\n"
    assert v.whole_file("c.py", "pass\n") == ("write_file", {"path": "c.py", "content": "pass\n"})

    gl = v.call("glob_files", {"pattern": "*.py", "path": "src"})
    assert gl.kind is ToolKind.SEARCH and gl.read is not None and gl.read.pattern_is_glob
    gr = v.call("grep_files", {"pattern": "def main", "path": "src", "glob": "*.py"})
    assert gr.kind is ToolKind.SEARCH and gr.read is not None and gr.read.only_files == "*.py"

    asked = {"questions": [{"question": "Pick one?", "options": ["A", "B"]}]}
    aq = v.call("ask_user", asked)
    assert aq.kind is ToolKind.QUESTION
    assert [option.label for option in aq.questions[0].options] == ["A", "B"]


def test_a_session_that_cannot_work_is_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing key, a model that Pydantic AI does not know, and a sandbox that does not
    start are each named before the session starts. With all three in order nothing is said."""
    monkeypatch.setattr(
        "calu.harness.adapters.pydantic_ai.harness.sandbox_problem", lambda *_, **__: "no bwrap"
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def warnings(model: str, sandbox: bool, **more: Any) -> list[str]:
        """Ask the harness what a session with these settings lacks."""
        config = Config(pydantic_ai=PydanticAiConfig(model=model, sandbox=sandbox, **more))
        return PYDANTIC_AI_HARNESS.start_warnings(config, workspace=tmp_path)

    (key,) = warnings("openai:gpt-4.1", False)
    assert "OPENAI_API_KEY" in key
    (unknown,) = warnings("google-gla:gemini", False)
    assert "Unknown model" in unknown
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")
    (sandbox,) = warnings("openai:gpt-4.1", True)
    assert "no bwrap" in sandbox and "will be refused" in sandbox
    assert warnings("openai:gpt-4.1", False) == []
    # The size of the context window decides when the conversation is compacted.
    (window,) = warnings("openai:a-model-nobody-knows", False)
    assert "assumes 128000 tokens" in window and "pydantic_ai.context_window" in window
    assert warnings("openai:a-model-nobody-knows", False, context_window=64_000) == []


# ---------------------------------------------------------------------------- Conversations


def turn(prompt: str, answer: str) -> list[ModelMessage]:
    """Make the messages of a turn without tools.

    Args:
        prompt: What the user wrote.
        answer: What the model answered.

    Returns:
        A request and a response.
    """
    return [
        ModelRequest(parts=[UserPromptPart(prompt)]),
        ModelResponse(parts=[TextPart(answer)]),
    ]


def test_a_conversation_is_stored_copied_and_listed(tmp_path: Path) -> None:
    """What is appended is loaded again, for the right project and with mode 0600. A
    fork cuts before the turn with the given id, leaves the original alone, and refuses an id
    that starts no turn. A line that was cut off by a crash is left out. An id cannot name a
    file elsewhere."""
    store = ConversationStore(tmp_path / "store")
    archive = PydanticAiArchive(tmp_path / "store")
    project = tmp_path / "project"
    project.mkdir()
    cid = store.create(project)
    call = ToolCallPart("shell", {"command": "ls"}, tool_call_id="c1")
    worked: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("two")]),
        ModelResponse(parts=[ThinkingPart("hm"), TextPart("Looking."), call]),
        ModelRequest(parts=[ToolReturnPart("shell", "a.py", tool_call_id="c1")]),
        ModelResponse(parts=[TextPart("One file.")]),
    ]
    for uuid, source, text, messages in (
        ("u1", "user", "one", turn("one", "1")),
        ("u2", "user", "two", worked),
        ("u3", NOT_FROM_USER, "a note", turn("a note", "3")),
    ):
        store.append_turn(cid, prompt_uuid=uuid, source=source, user_text=text, messages=messages)

    assert len(store.load(cid)) == 2 + 4 + 2
    assert store.load(cid)[3].parts[2].tool_name == "shell"
    assert archive.user_inputs(cid, project) == ["one", "two"]
    texts = archive.turn_texts(cid, ["u2"], project)
    assert [(t.kind, t.text, t.before_tool_use_id) for t in texts] == [
        ("thinking", "hm", "c1"),
        ("text", "Looking.", "c1"),
        ("text", "One file.", None),
    ]
    (listed,) = archive.list_conversations(project)
    assert (listed.session_id, listed.first_input) == (cid, "one")
    assert archive.list_conversations(tmp_path) == []
    path = tmp_path / "store" / f"{cid}.jsonl"
    assert path.stat().st_mode & 0o777 == 0o600

    copy = store.fork(cid, project, before="u2")
    assert archive.user_inputs(copy, project) == ["one"]
    assert archive.user_inputs(store.fork(cid, project), project) == ["one", "two"]
    assert len(store.load(cid)) == 8
    with pytest.raises(ForkRefused):
        store.fork(cid, project, before="unknown")

    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"type": "turn", "prompt_uu')
    assert len(store.load(cid)) == 8
    with pytest.raises(ValueError):
        store.load("../escape")


def test_a_compacted_conversation_goes_on_from_what_the_compaction_left(tmp_path: Path) -> None:
    """The turns before it stay in the file: they can be read, and a fork before the compacted
    turn has them as they were."""
    store = ConversationStore(tmp_path)
    cid = store.create(tmp_path)

    def add(name: str, compacted: list[ModelMessage] | None = None) -> None:
        """Store a turn that is named after its prompt."""
        messages = turn(name, name.upper())
        store.append_turn(
            cid,
            prompt_uuid=name,
            source="user",
            user_text=name,
            messages=messages,
            compacted=compacted,
        )

    def prompts(conversation: str) -> list[Any]:
        """Return what the user says in what a conversation goes on from."""
        return [part.content for part in parts_of(store.load(conversation), UserPromptPart)]

    add("one")
    add("two", compacted=turn("one and two in short", "TWO"))
    add("three")
    assert prompts(cid) == ["one and two in short", "three"]
    assert store.user_inputs(cid) == ["one", "two", "three"]
    assert [text.text for text in store.turn_texts(cid, ["one", "two"])] == ["ONE", "TWO"]
    assert prompts(store.fork(cid, tmp_path, before="two")) == ["one"]
    assert prompts(store.fork(cid, tmp_path)) == ["one and two in short", "three"]


# ---------------------------------------------------------------------------- Turns


Model = Callable[[list[ModelMessage], PaiAgentInfo], ModelResponse | Awaitable[ModelResponse]]


@dataclass
class Gate:
    """A `ToolGate` that records its calls and answers as told."""

    seen: list[str] = field(default_factory=list)
    context: str = ""
    denied: set[str] = field(default_factory=set)
    asked: set[str] = field(default_factory=set)
    answer: HumanAnswer = field(default_factory=lambda: HumanAnswer(allow=True))
    write_set_note: str = ""
    during: Callable[[Step], Awaitable[None]] | None = None
    """Runs inside `pre_tool_use`, while the turn waits."""

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Record the call and decide it."""
        self.seen.append(f"pre:{step.tool_name}")
        if self.during is not None:
            await self.during(step)
        if step.tool_name in self.denied:
            return GateResult(Verdict.DENY, reason="not this one")
        if step.tool_name in self.asked:
            return GateResult(Verdict.ASK)
        return GateResult(Verdict.PASS, context=self.context)

    async def ask(self, step: Step) -> HumanAnswer:
        """Record the question and return `answer`."""
        self.seen.append(f"ask:{step.tool_name}")
        return self.answer

    async def review_write_set(self, step: Step) -> str:
        """Record the review and return `write_set_note`."""
        self.seen.append(f"review:{step.tool_name}")
        return self.write_set_note

    async def tool_succeeded(self, step: Step) -> None:
        """Record the success."""
        self.seen.append(f"succeeded:{step.tool_name}")

    async def review_subagent_result(self, result: SubagentResult) -> GateResult:
        """Fail: no test with this gate starts a subagent."""
        raise AssertionError(result)


@dataclass
class Running:
    """A started runner and what it reported."""

    runner: PydanticAiRunner
    events: list[Event]

    async def turns(self, count: int) -> None:
        """Wait until so many turns have ended.

        Args:
            count: How many, since the start.
        """
        with anyio.fail_after(10):
            while len(self.of(TurnResult)) < count:
                await anyio.sleep(0.005)

    def of[T: Event](self, kind: type[T]) -> list[T]:
        """Return the events of one kind.

        Args:
            kind: The class.

        Returns:
            Them, in order.
        """
        return [event for event in self.events if isinstance(event, kind)]


@asynccontextmanager
async def running(
    project: Path,
    model: Model,
    gate: Gate | None = None,
    *,
    resume_id: str | None = None,
    fork: Fork | None = None,
    on_event: Callable[[Event, PydanticAiRunner], Awaitable[None]] | None = None,
    **settings: Any,
) -> AsyncGenerator[Running]:
    """Run the agent with a scripted model, and stop it at the end.

    Args:
        project: The project directory; the conversations are in `.store` below it.
        model: Answers each request.
        gate: The gate; by default one that lets everything pass.
        resume_id: As for `Runner.run`.
        fork: As for `Runner.run`.
        on_event: Called with each event after it was recorded.
        **settings: Fields of `PydanticAiConfig`; the sandbox is off unless given.

    Yields:
        The running agent.
    """
    runner = PydanticAiRunner(
        project,
        PydanticAiConfig.model_validate({"sandbox": False, **settings}),
        FunctionModel(model),
        storage_root=project / ".store",
    )
    events: list[Event] = []

    async def sink(event: Event) -> None:
        """Record an event."""
        events.append(event)
        if on_event is not None:
            await on_event(event, runner)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runner.run, gate or Gate(), sink, resume_id, fork)
        await runner.wait_ready()
        try:
            yield Running(runner, events)
        finally:
            await runner.stop()


def call(name: str, call_id: str, **arguments: Any) -> ToolCallPart:
    """Make a tool call of the model.

    Args:
        name: The tool.
        call_id: Its id.
        **arguments: Its arguments.

    Returns:
        The part of a response.
    """
    return ToolCallPart(name, arguments, tool_call_id=call_id)


def parts_of(messages: list[ModelMessage], kind: type[Any]) -> list[Any]:
    """Return the parts of one kind in a history.

    Args:
        messages: The history.
        kind: The class of the parts.

    Returns:
        Them, in order.
    """
    return [part for message in messages for part in message.parts if isinstance(part, kind)]


async def test_every_tool_works_behind_the_gate(tmp_path: Path) -> None:
    """Eight of the nine tools in a row; `start_subagent` is tested in
    `test_pydantic_ai_subagents.py`. The gate is asked before each, hears of each result before
    the session does, and its remark reaches the model below the output. What the model
    thought before a call is reported before the call, and the turn's result is its answer."""
    script = [
        call("write_file", "1", path="src/demo.py", content="alpha = 1\nbeta = 2\n"),
        call("edit_file", "2", path="src/demo.py", old_string="alpha = 1", new_string="alpha = 3"),
        call("read_file", "3", path="src/demo.py"),
        call("glob_files", "4", pattern="*.py"),
        call("grep_files", "5", pattern="alpha", glob="*.py"),
        call("ask_user", "6", questions=[{"question": "Colour?", "options": ["Blue"]}]),
        call("write_todos", "8", todos=[{"content": "Look"}]),
        call("shell", "7", command="echo from the shell"),
    ]
    returned: dict[str, str] = {}

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Make one scripted call after another, then answer."""
        for part in parts_of(messages, ToolReturnPart):
            returned[part.tool_name] = str(part.content)
        if len(returned) < len(script):
            thought = ThinkingPart(f"Now {script[len(returned)].tool_name}.")
            return ModelResponse(parts=[thought, script[len(returned)]])
        return ModelResponse(parts=[TextPart("All done.")])

    gate = Gate(
        context="a remark",
        asked={"ask_user"},
        answer=HumanAnswer(allow=False, answer="Blue"),
        write_set_note="a note on the files",
    )

    async def note_result(event: Event, _runner: PydanticAiRunner) -> None:
        """Record in the gate's list when the session hears of a result."""
        if isinstance(event, ToolResult):
            gate.seen.append(f"result:{event.tool_use_id}")

    async with running(tmp_path, model, gate, on_event=note_result) as session:
        await session.runner.send("go", "later")
        await session.turns(1)

    assert (tmp_path / "src/demo.py").read_text(encoding="utf-8") == "alpha = 3\nbeta = 2\n"
    assert returned["read_file"].startswith("1: alpha = 3\n2: beta = 2")
    assert returned["read_file"].endswith(f"{tools.NOTE_HEAD}a remark")
    assert returned["glob_files"].startswith("src/demo.py\n")
    assert returned["grep_files"].startswith("src/demo.py:1:alpha = 3")
    assert returned["ask_user"] == "Blue"
    assert returned["write_todos"].startswith("<todo_list>\n1. [ ] Look\n</todo_list>")
    assert returned["shell"] == (
        f"from the shell\n\n\n{tools.NOTE_HEAD}a remark\n\na note on the files"
    )
    assert gate.seen[:3] == ["pre:write_file", "succeeded:write_file", "result:1"]
    assert gate.seen[-3:] == ["pre:shell", "review:shell", "result:7"]
    order = [
        event.text if isinstance(event, AssistantThinking) else event.name
        for event in session.events
        if isinstance(event, AssistantThinking | ToolUse)
    ]
    assert order[:4] == ["Now write_file.", "write_file", "Now edit_file.", "edit_file"]
    (result,) = session.of(TurnResult)
    assert (result.is_error, result.result) == (False, "All done.")
    assert session.of(AssistantText)[-1].uuid, "a fork needs an entry to keep"


async def test_a_refused_call_does_not_run_and_the_model_reads_why(tmp_path: Path) -> None:
    """A refusal by the checkers and one by the user; neither file is written."""
    read: list[str] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Try two writes, then answer."""
        returns = parts_of(messages, ToolReturnPart)
        if returns:
            read.extend(str(part.content) for part in returns)
            return ModelResponse(parts=[TextPart("ok")])
        return ModelResponse(
            parts=[
                call("shell", "1", command="touch one.txt"),
                call("write_file", "2", path="two.txt", content="x"),
            ]
        )

    gate = Gate(
        denied={"shell"},
        asked={"write_file"},
        answer=HumanAnswer(allow=False, message="please not"),
    )
    async with running(tmp_path, model, gate) as session:
        await session.runner.send("go", "later")
        await session.turns(1)
    assert read == [
        "The call was refused: not this one",
        "The user refused the call: please not",
    ]
    assert not (tmp_path / "one.txt").exists() and not (tmp_path / "two.txt").exists()
    assert all(result.is_error for result in session.of(ToolResult))


async def test_no_command_runs_where_the_sandbox_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings ask for a sandbox and there is none: the command is refused with the
    reason, and not run with the user's full rights."""
    monkeypatch.setattr(loop, "sandbox_problem", lambda *_, **__: "bwrap is not installed")
    read: list[str] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run a command, then answer."""
        if returns := parts_of(messages, ToolReturnPart):
            read.append(str(returns[0].content))
            return ModelResponse(parts=[TextPart("ok")])
        return ModelResponse(parts=[call("shell", "1", command="touch ran.txt")])

    async with running(tmp_path, model, sandbox=True) as session:
        await session.runner.send("go", "later")
        await session.turns(1)
    assert "bwrap is not installed" in read[0]
    assert not (tmp_path / "ran.txt").exists()


async def test_two_edits_of_one_file_in_one_answer_both_stay(tmp_path: Path) -> None:
    """The model may make several calls at once; edits run one after the other."""
    names = [f"v{n}" for n in range(8)]
    (tmp_path / "a.py").write_text("".join(f"{n} = 0\n" for n in names), encoding="utf-8")

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Edit every line in one answer."""
        if parts_of(messages, ToolReturnPart):
            return ModelResponse(parts=[TextPart("ok")])
        edits = [
            call("edit_file", n, path="a.py", old_string=f"{n} = 0", new_string=f"{n} = 1")
            for n in names
        ]
        return ModelResponse(parts=edits)

    async with running(tmp_path, model) as session:
        await session.runner.send("go", "later")
        await session.turns(1)
    assert "= 0" not in (tmp_path / "a.py").read_text(encoding="utf-8")


async def test_an_interrupt_before_the_calls_of_an_answer_leaves_a_usable_conversation(
    tmp_path: Path,
) -> None:
    """The interrupt comes when the model has asked for a command and it has not begun. The
    call gets no result then, and Pydantic AI refuses a new prompt after such a call unless
    the stored history was repaired."""
    seen: list[list[ModelMessage]] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Announce a command in the first turn; answer in every other."""
        seen.append(messages)
        if len(parts_of(messages, UserPromptPart)) > 1:
            return ModelResponse(parts=[TextPart("I see.")])
        return ModelResponse(parts=[TextPart("I run it."), call("shell", "c0", command="true")])

    async def interrupt_at_the_text(event: Event, runner: PydanticAiRunner) -> None:
        """Interrupt as soon as the announcement is reported."""
        if isinstance(event, AssistantText) and event.text == "I run it.":
            await runner.interrupt()

    async with running(tmp_path, model, on_event=interrupt_at_the_text) as session:
        await session.runner.send("work", "later")
        await session.turns(1)
        await session.runner.send("go on", "later")
        await session.turns(2)
        conversation = session.runner.session_id
    assert [turn.subtype for turn in session.of(TurnResult)] == ["interrupted", "success"]
    async with running(tmp_path, model, resume_id=conversation) as session:
        await session.runner.send("and now?", "later")
        await session.turns(1)
    assert session.of(TurnResult)[0].result == "I see."
    assert [part.tool_call_id for part in parts_of(seen[-1], ToolReturnPart)] == ["c0"]


async def test_what_an_interrupted_turn_did_stays_in_the_conversation(tmp_path: Path) -> None:
    """The user interrupts while the second command waits for the gate. The next turn's model
    sees the first command with its output and the second one as not finished, and so does the
    model of a session that resumes the conversation."""
    histories: list[list[ModelMessage]] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run two commands in the first turn; answer at once in every other."""
        histories.append(messages)
        prompts = parts_of(messages, UserPromptPart)
        if len(prompts) > 1:
            return ModelResponse(parts=[TextPart("I see.")])
        done = len(parts_of(messages, ToolReturnPart))
        return ModelResponse(parts=[call("shell", f"c{done}", command=f"echo output {done}")])

    waiting = anyio.Event()

    async def hold_the_second(step: Step) -> None:
        """Let the first command pass and never decide the second."""
        if step.tool_use_id == "c1":
            waiting.set()
            await anyio.sleep_forever()

    async with running(tmp_path, model, Gate(during=hold_the_second)) as session:
        await session.runner.send("work", "later")
        with anyio.fail_after(10):
            await waiting.wait()
        await session.runner.interrupt()
        await session.turns(1)
        assert session.of(TurnResult)[0].subtype == "interrupted"
        assert not session.of(TurnResult)[0].is_error
        assert [r.tool_use_id for r in session.of(ToolResult)] == ["c0", "c1"]
        await session.runner.send("what did you do?", "later")
        await session.turns(2)
        conversation = session.runner.session_id
    returns = {p.tool_call_id: str(p.content) for p in parts_of(histories[-1], ToolReturnPart)}
    assert returns["c0"] == "output 0\n"
    assert set(returns) == {"c0", "c1"}

    async with running(tmp_path, model, resume_id=conversation) as session:
        await session.runner.send("and now?", "later")
        await session.turns(1)
    assert str(parts_of(histories[-1], ToolReturnPart)[0].content) == "output 0\n"
    assert len(parts_of(histories[-1], UserPromptPart)) == 3


@pytest.mark.parametrize("failure", ["error", "limit"])
async def test_a_failed_turn_is_an_error_and_stays_too(tmp_path: Path, failure: str) -> None:
    """The provider fails, or the turn needs more requests than allowed: the turn ends with
    the error, and the next one knows the command that ran."""
    histories: list[list[ModelMessage]] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run a command; then fail, or go on with commands for ever."""
        histories.append(messages)
        if len(parts_of(messages, UserPromptPart)) > 1:
            return ModelResponse(parts=[TextPart("ok")])
        done = len(parts_of(messages, ToolReturnPart))
        if done and failure == "error":
            raise RuntimeError("the provider is down")
        return ModelResponse(parts=[call("shell", f"c{done}", command=f"echo output {done}")])

    async with running(tmp_path, model, max_requests_per_turn=2) as session:
        await session.runner.send("work", "later")
        await session.turns(1)
        await session.runner.send("go on", "later")
        await session.turns(2)
    first, second = session.of(TurnResult)
    assert first.is_error and not second.is_error
    assert ("the provider is down" if failure == "error" else "request_limit") in first.result
    assert str(parts_of(histories[-1], ToolReturnPart)[0].content) == "output 0\n"


async def test_a_message_sent_now_reaches_the_running_turn(tmp_path: Path) -> None:
    """While a command waits, the user sends two messages for now and one for later, and calu
    sends a note. The model's next request has the two messages and the note in the order they
    were sent; the later one starts the next turn. Each is reported once, when it arrives."""
    prompts_seen: list[list[str]] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run one command, then answer."""
        prompts: list[str] = []
        for part in parts_of(messages, UserPromptPart):
            prompts.extend(part.content if isinstance(part.content, list) else [part.content])
        prompts_seen.append(prompts)
        if parts_of(messages, ToolReturnPart):
            return ModelResponse(parts=[TextPart(f"answer {len(prompts_seen)}")])
        return ModelResponse(parts=[call("shell", "c", command="true")])

    sent = anyio.Event()

    async def write_meanwhile(_step: Step) -> None:
        """Send the messages while the call is being decided."""
        runner = session.runner
        await runner.send("first", "next")
        await runner.send("much later", "later")
        await runner.send_note("a note")
        await runner.send("second", "next")
        sent.set()

    async with running(tmp_path, model, Gate(during=write_meanwhile)) as session:
        await session.runner.send("work", "later")
        await session.turns(2)
    assert sent.is_set()
    assert prompts_seen == [
        ["work"],
        ["work", "first", "a note", "second"],
        ["work", "first", "a note", "second", "much later"],
    ]
    shown = [
        event.text if isinstance(event, UserInput | AssistantText) else "-- end --"
        for event in session.events
        if isinstance(event, UserInput | AssistantText | TurnResult)
    ]
    assert shown == [
        *("work", "first", "a note", "second", "answer 2", "-- end --"),
        *("much later", "answer 3", "-- end --"),
    ]
    sources = {event.text: event.source for event in session.of(UserInput)}
    assert sources["first"] == "user" and sources["a note"] == NOT_FROM_USER


async def test_a_message_the_interrupted_turn_did_not_take_starts_the_next(tmp_path: Path) -> None:
    """The message for now waits for a request that never comes, because the turn is
    interrupted. It is not lost: it opens the next turn, before a queued message."""

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run a command in the first turn, answer in the others."""
        if len(parts_of(messages, UserPromptPart)) > 1:
            return ModelResponse(parts=[TextPart("ok")])
        return ModelResponse(parts=[call("shell", "c", command="true")])

    async def interrupt_meanwhile(_step: Step) -> None:
        """Send two messages and interrupt the turn."""
        await session.runner.send("queued", "later")
        await session.runner.send("instead", "next")
        await session.runner.interrupt()
        await anyio.sleep_forever()

    async with running(tmp_path, model, Gate(during=interrupt_meanwhile)) as session:
        await session.runner.send("work", "later")
        await session.turns(3)
    assert [event.text for event in session.of(UserInput)] == ["work", "instead", "queued"]
    assert [event.subtype for event in session.of(TurnResult)] == [
        *("interrupted", "success", "success")
    ]


async def test_a_note_of_calus_does_not_start_the_agent_the_user_interrupted(
    tmp_path: Path,
) -> None:
    """A note waited for the next request when the user interrupted a long command. It opened a
    turn, and the agent ran the command again while the user's next message waited (2026-12-27).
    The note comes with the user's next message, and it comes once."""
    asked: list[str] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run a command in the first turn, answer in the others."""
        asked.append(" | ".join(str(p.content) for p in parts_of(messages, UserPromptPart)))
        if len(asked) == 1:
            return ModelResponse(parts=[call("shell", "c", command="true")])
        return ModelResponse(parts=[TextPart("ok")])

    async def interrupt_meanwhile(_step: Step) -> None:
        """Let calu send a note, then interrupt the turn."""
        await session.runner.send_note("a finding")
        await session.runner.interrupt()
        await anyio.sleep_forever()

    async with running(tmp_path, model, Gate(during=interrupt_meanwhile)) as session:
        await session.runner.send("work", "later")
        await session.turns(1)
        await anyio.sleep(0.2)
        assert len(asked) == 1 and len(session.of(UserInput)) == 1, "the agent was set to work"
        await session.runner.send("go on without it", "later")
        await session.turns(2)
        await session.runner.send("and now?", "later")
        await session.turns(3)
    assert sum("a finding" in one for one in asked) >= 1
    assert asked[-1].count("a finding") == 1
    assert [event.text for event in session.of(UserInput)] == [
        *("work", "go on without it", "a finding", "and now?")
    ]
    assert [event.subtype for event in session.of(TurnResult)] == [
        *("interrupted", "success", "success")
    ]


async def test_an_interrupt_right_after_the_message_is_not_lost(tmp_path: Path) -> None:
    """The user interrupts while the session still stores the message: the model is not asked."""
    asked: list[int] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Record the request."""
        asked.append(len(messages))
        return ModelResponse(parts=[TextPart("ok")])

    async def interrupt_first(event: Event, runner: PydanticAiRunner) -> None:
        """Interrupt while the first message is being taken in."""
        if isinstance(event, UserInput) and event.text == "stop me":
            await runner.interrupt()

    async with running(tmp_path, model, on_event=interrupt_first) as session:
        await session.runner.send("stop me", "later")
        await session.turns(1)
        assert asked == []
        assert session.of(TurnResult)[0].subtype == "interrupted"
        await session.runner.send("go on", "later")
        await session.turns(2)
    assert len(asked) == 1


async def test_a_fork_starts_before_the_chosen_turn(tmp_path: Path) -> None:
    """calu's database knows a turn by the id its `UserInput` had. A fork that drops the
    second turn sends the model the first one and the new message, under a new id."""
    seen: list[list[str]] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Record the prompts and answer."""
        prompts = [part.content for part in parts_of(messages, UserPromptPart)]
        seen.append([p[0] if isinstance(p, list) else p for p in prompts])
        return ModelResponse(parts=[TextPart("ok")])

    async with running(tmp_path, model) as session:
        for count, text in enumerate(("one", "two", "three"), 1):
            await session.runner.send(text, "later")
            await session.turns(count)
        conversation = session.runner.session_id
    second = session.of(UserInput)[1].uuid

    fork = Fork(resume_at="ignored", drops_turn=second, before_turn=7)
    async with running(tmp_path, model, resume_id=conversation, fork=fork) as copy:
        assert copy.runner.session_id != conversation
        await copy.runner.send("instead", "later")
        await copy.turns(1)
    assert seen[-1] == ["one", "instead"]


async def test_the_model_can_be_changed_to_one_that_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model without its key is refused, and the session keeps the one it has. None goes
    back to the first model."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Answer."""
        return ModelResponse(parts=[TextPart("from the first")])

    async with running(tmp_path, model) as session:
        with pytest.raises(ModelChangeFailed, match="OPENAI_API_KEY"):
            await session.runner.set_model("openai:gpt-4.1")
        with pytest.raises(ModelChangeFailed, match="Unknown model"):
            await session.runner.set_model("nonsense")
        await session.runner.set_model("test")
        await session.runner.set_model(None)
        await session.runner.send("hello", "later")
        await session.turns(1)
        assert session.of(TurnResult)[0].result == "from the first"

        with pytest.raises(PermissionModeChangeFailed):
            await session.runner.set_mode("auto")
        assert (await session.runner.usage_report()).problem


# ---------------------------------------------------------------------------- Side questions


async def test_a_side_question_is_answered_beside_a_running_tool_call(tmp_path: Path) -> None:
    """It is asked while a call runs, on the prompt and the tools of the turn, so the provider can
    read them from its cache. The turn and the stored conversation never see it."""
    requests: list[tuple[list[ModelMessage], PaiAgentInfo]] = []
    answers: list[str] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Read a file and finish; answer whatever is asked beside that."""
        requests.append((list(messages), info))
        if SIDE_QUESTION in str(messages[-1].parts[-1]):
            return ModelResponse(parts=[ThinkingPart("A question."), TextPart("I am reading.")])
        if parts_of(messages, ToolReturnPart):
            return ModelResponse(parts=[TextPart("Done.")])
        return ModelResponse(parts=[call("read_file", "1", path="a.txt")])

    async def ask(event: Event, runner: PydanticAiRunner) -> None:
        """Ask as soon as the call has begun."""
        if isinstance(event, ToolUse):
            answers.append(await runner.side_question("And now?", [("What is it?", "A test.")]))

    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    async with running(tmp_path, model, on_event=ask) as session:
        await session.runner.send("Read it.", "later")
        await session.turns(1)
        assert answers == ["I am reading."]
        assert session.of(TurnResult)[0].result == "Done."
        assert "I am reading." not in str(session.events)
        cid = session.runner.session_id or ""

    (first, first_info), (side, side_info), (last, _) = requests
    assert side[: len(first)] == first
    assert side_info.function_tools == first_info.function_tools
    assert side_info.instructions == first_info.instructions
    asked = str(side[-1].parts[-1])
    (unfinished,) = parts_of(side, ToolReturnPart)
    assert unfinished.content == "This call is still running."
    assert asked.index("What is it?") < asked.index("A test.") < asked.index("And now?")
    assert "And now?" not in str(last)
    assert "And now?" not in (tmp_path / ".store" / f"{cid}.jsonl").read_text(encoding="utf-8")


async def test_a_side_question_never_runs_a_tool(tmp_path: Path) -> None:
    """A model that calls one all the same gets no result: the gate is not even asked."""

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Try to write a file."""
        return ModelResponse(parts=[call("write_file", "1", path="a.txt", content="x")])

    gate = Gate()
    async with running(tmp_path, model, gate) as session:
        with pytest.raises(SideQuestionFailed, match="gave no answer"):
            await session.runner.side_question("Will you write?")
        assert session.events == []
    assert gate.seen == [] and not (tmp_path / "a.txt").exists()


async def test_a_side_question_that_fails_says_why(tmp_path: Path) -> None:
    """The provider refuses the request; the session goes on."""

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Fail."""
        raise ModelHTTPError(529, "scripted", "overloaded")

    async with running(tmp_path, model) as session:
        with pytest.raises(SideQuestionFailed, match="overloaded"):
            await session.runner.side_question("status?")


# ---------------------------------------------------------------------------- The todo list


STEPS = [
    {"content": "Read the files", "status": "completed"},
    {"content": "Write  the\nreport", "status": "in_progress"},
    {"content": "Check it"},
]
SHOWN = "<todo_list>\n1. [x] Read the files\n2. [>] Write the report\n3. [ ] Check it\n</todo_list>"


@pytest.mark.parametrize("record", ["THE RECORD", ""])
async def test_the_todo_list_survives_a_compaction(tmp_path: Path, record: str) -> None:
    """Behind a summary, and where only old results are emptied. A second compaction, long after
    the list was written, still has it, and so has the conversation when it is resumed."""
    write_files(tmp_path, 40, 6_000)
    model = Reader(reads=40, record=record, summary="A SUMMARY")
    model.first = [call("write_todos", "t", todos=STEPS)]
    async with running(tmp_path, model, compact_at_tokens=20_000) as session:
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
        told = [event for event in session.of(AssistantText) if loop.COMPACTED in event.text]
        assert len(told) >= 2
        assert str(model.seen[-1]).count(repr(SHOWN)[1:-1]) == 1
        cid = session.runner.session_id or ""
    again = Reader(reads=0)
    async with running(tmp_path, again, compact_at_tokens=20_000, resume_id=cid) as session:
        await session.runner.send("Go on.", "later")
        await session.turns(1)
    assert repr(SHOWN)[1:-1] in str(again.seen[0])


async def test_only_the_newest_todo_list_counts_and_a_finished_one_goes(tmp_path: Path) -> None:
    """Once every step is done, a compaction leaves the list out, also an older unfinished one."""
    write_files(tmp_path, 12, 12_000)
    model = Reader(reads=12)
    done = [{"content": step["content"], "status": "completed"} for step in STEPS]
    model.first = [call("write_todos", "1", todos=STEPS), call("write_todos", "2", todos=done)]
    async with running(tmp_path, model, compact_at_tokens=20_000) as session:
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
    assert model.records >= 1 and "<todo_list>" not in str(model.seen[-1])


def test_the_todo_list_is_judged_by_nobody(tmp_path: Path) -> None:
    """It is the agent's own plan, so a checker would only cost time. A project can still route
    it to one, as every tool."""
    todos = PYDANTIC_AI_VOCABULARY.call("write_todos", {"todos": STEPS})
    assert todos.subject == "1 of 3 steps done"
    assert ToolPolicy().route_call(todos) is Route.ALLOW
    assert ToolPolicy(overrides={"write_todos": Route.COMMAND}).route_call(todos) is Route.COMMAND
    broken = PYDANTIC_AI_VOCABULARY.call("write_todos", {"todos": "nonsense"})
    assert broken.subject == "0 of 0 steps done"


# ---------------------------------------------------------------------------- Long conversations


class Reader:
    """A model that reads files until it has done so often enough, then says "Done."; it also
    writes the summary when it is asked for one."""

    def __init__(self, reads: int, record: str = "THE RECORD", summary: str = "") -> None:
        """Prepare the model.

        Args:
            reads: How many files it reads in the first turn: `0.txt`, `1.txt` and so on.
            record: Its summary when it is asked for one within the conversation; "" makes it
                go on with its work instead, as a small model may do.
            summary: Its summary when it is asked in a request of its own; "" makes that fail.
        """
        self.record = record
        self.records = 0
        self.first: list[ToolCallPart] = []
        """Calls it makes before it reads, one per request."""
        self.left = list(range(reads))
        self.summary = summary
        self.summaries = 0
        self.seen: list[list[ModelMessage]] = []
        """What each request but those for a summary was sent."""

    def __call__(self, messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Answer one request.

        Args:
            messages: The conversation.
            info: The request's tools: one for a summary has none.

        Returns:
            The next call, the summary or the end of the turn.
        """
        usage = RequestUsage(input_tokens=size(messages) // 4 + 1, output_tokens=10)
        if not info.function_tools:
            self.summaries += 1
            if not self.summary:
                raise ModelHTTPError(500, "scripted", "no summary today")
            return ModelResponse(parts=[TextPart(self.summary)], usage=usage)
        if "<compaction>" in str(messages[-1].parts[-1]):
            self.records += 1
            text = f"<compaction><summary>{self.record}</summary></compaction>"
            said = TextPart(text if self.record else "I would rather go on.")
            return ModelResponse(parts=[said], usage=usage)
        self.seen.append(messages)
        if self.first:
            return ModelResponse(parts=[self.first.pop(0)], usage=usage)
        if self.left:
            number = self.left.pop(0)
            part = call("read_file", f"r{number}", path=f"{number}.txt")
            return ModelResponse(parts=[part], usage=usage)
        return ModelResponse(parts=[TextPart("Done.")], usage=usage)


async def test_another_providers_model_does_not_read_what_the_first_one_thought(
    tmp_path: Path,
) -> None:
    """Pydantic AI would hand it over as text, and Anthropic refuses that as copied reasoning. An
    answer that was only thinking goes away as a whole. The model's own thinking stays."""
    seen: list[list[ModelMessage]] = []
    answers = [
        ModelResponse([ThinkingPart("secret plan"), TextPart("Hello.")], provider_name="mistral"),
        ModelResponse([ThinkingPart("own plan"), TextPart("Done.")]),
        ModelResponse([TextPart("Bye.")]),
    ]

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Give the next answer."""
        seen.append(list(messages))
        return answers[min(len(seen), len(answers)) - 1]

    async with running(tmp_path, model) as session:
        for turn in (1, 2, 3):
            await session.runner.send(f"message {turn}", "later")
            await session.turns(turn)
        assert "Hello." in str(seen[1]) and "secret plan" not in str(seen[1])
        assert "own plan" in str(seen[2]) and "secret plan" not in str(seen[2])
        # A side question goes out on the same conversation.
        await session.runner.side_question("status?")
        assert "Hello." in str(seen[3]) and "secret plan" not in str(seen[3])

    only = ModelResponse([ThinkingPart("secret plan")], provider_name="mistral")
    assert loop.without_foreign_thinking([only], FunctionModel(model)) == []


async def test_a_turn_that_fails_says_why(tmp_path: Path) -> None:
    """A client shows of a failed turn only that it failed, so the reason has a line of its own."""

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Fail."""
        raise ModelHTTPError(400, "scripted", "the request was refused")

    async with running(tmp_path, model) as session:
        await session.runner.send("Hello", "later")
        await session.turns(1)
        (said,) = [event for event in session.of(Log) if event.level == "error"]
        assert "the request was refused" in said.message
        assert session.of(TurnResult)[0].is_error


def size(messages: list[ModelMessage]) -> int:
    """Return the length of a conversation's texts and tool results in characters."""
    parts = [part for message in messages for part in message.parts]
    return sum(len(str(getattr(part, "content", ""))) for part in parts)


def write_files(project: Path, count: int, length: int) -> None:
    """Write `0.txt`, `1.txt` and so on, each with its number and so many characters."""
    for number in range(count):
        text = f"file {number} " + "x" * length
        (project / f"{number}.txt").write_text(text, encoding="utf-8")


async def test_a_turn_that_grows_too_long_is_summed_up_while_it_runs(tmp_path: Path) -> None:
    """Our own trimming left out whole turns between two turns, so one long turn could fill the
    context window. The summary replaces what is old for the model only: the file keeps every
    call, and the next turn and a resumed conversation go on from the summary. Behind it stands
    the message that started the turn, or the model takes its work for done."""
    write_files(tmp_path, 6, 12_000)
    model = Reader(reads=6)
    async with running(tmp_path, model, compact_at_tokens=10_000) as session:
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
        assert session.of(TurnResult)[0].result == "Done."
        assert model.records >= 1 and model.summaries == 0
        assert max(map(size, model.seen)) < 45_000 < 6 * 12_000
        last = model.seen[-1]
        assert "file 0" not in str(last) and "file 5" in str(last)
        summary, task = last[0].parts
        assert isinstance(summary, CompactionPart) and "THE RECORD" in (summary.content or "")
        assert (summary.content or "").endswith(GO_ON)
        assert isinstance(task, UserPromptPart) and task.content == ["Read them all."]
        told = [event for event in session.of(AssistantText) if loop.COMPACTED in event.text]
        assert len(told) == model.records

        await session.runner.send("And now?", "later")
        await session.turns(2)
        assert "THE RECORD" in str(model.seen[-1]) and "file 0" not in str(model.seen[-1])
        cid = session.runner.session_id or ""

    stored = ConversationStore(tmp_path / ".store")._turns(cid)
    calls = [p["tool_call_id"] for m in stored[0]["messages"] for p in m["parts"] if "args" in p]
    assert calls == [f"r{number}" for number in range(6)]
    whole = str(stored[0]["messages"])
    assert "file 0" in whole and "THE RECORD" not in whole
    assert "compacted" in stored[0] and "compacted" not in stored[1]

    again = Reader(reads=0)
    async with running(tmp_path, again, compact_at_tokens=10_000, resume_id=cid) as session:
        await session.runner.send("Go on.", "later")
        await session.turns(1)
    assert "THE RECORD" in str(again.seen[0]) and "file 0" not in str(again.seen[0])
    assert "And now?" in str(again.seen[0])


async def test_the_summary_reads_the_conversation_from_the_cache(tmp_path: Path) -> None:
    """The request for it is the last request with one part more at its end: a change before
    that would make the provider read, and bill, the whole conversation anew."""
    write_files(tmp_path, 4, 12_000)
    requests: list[tuple[list[ModelMessage], list[str], str | None]] = []
    reader = Reader(reads=4)

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Note the request and pass it on."""
        tools = [str(tool) for tool in info.function_tools]
        requests.append((list(messages), tools, info.instructions))
        return reader(messages, info)

    async with running(tmp_path, model, compact_at_tokens=10_000) as session:
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
    asked = next(n for n, one in enumerate(requests) if "<compaction>" in str(one[0][-1].parts[-1]))
    before, tools, instructions = requests[asked - 1]
    record, record_tools, record_instructions = requests[asked]
    assert (record_tools, record_instructions) == (tools, instructions)
    assert record[:-1] == before[:-1]
    assert record[-1].parts[:-1] == before[-1].parts


async def test_old_results_are_emptied_when_the_model_writes_no_summary(tmp_path: Path) -> None:
    """Many small results: emptying the older ones is enough then, and costs no request. The
    newest ones stay, and so does what the user answered."""
    write_files(tmp_path, 40, 2_400)
    model = Reader(reads=40, record="")
    model.first = [call("ask_user", "q", questions=[{"question": "Tabs or spaces?"}])]
    gate = Gate(asked={"ask_user"}, answer=HumanAnswer(allow=True, answer="Tabs, please."))
    async with running(tmp_path, model, gate, compact_at_tokens=20_000) as session:
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
        assert session.of(TurnResult)[0].result == "Done."
    assert model.records >= 1 and model.summaries == 0
    last = str(model.seen[-1])
    assert "file 1 " not in last and "file 39 " in last and "Tabs, please." in last


@pytest.mark.parametrize("summary", ["THE SUMMARY", ""])
async def test_a_turn_survives_a_model_that_writes_no_summary(tmp_path: Path, summary: str) -> None:
    """It is asked once more, in a request of its own. If that fails too, the oldest messages
    are left out. The turn goes on either way, and the user's message stays."""
    write_files(tmp_path, 6, 12_000)
    model = Reader(reads=6, record="", summary=summary)
    async with running(tmp_path, model, compact_at_tokens=10_000) as session:
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
        assert session.of(TurnResult)[0].result == "Done."
    assert model.summaries >= 1
    last = str(model.seen[-1])
    assert "Read them all." in last and "file 0" not in last and "file 5" in last
    assert (summary in last) if summary else ("THE SUMMARY" not in last)


async def test_the_session_knows_how_full_the_context_window_is(tmp_path: Path) -> None:
    """Counted by the provider for the newest answer. A limit above 85 % of the window has no
    effect, because the provider would refuse the request."""
    (tmp_path / "0.txt").write_text("x" * 8_000, encoding="utf-8")
    model = Reader(reads=1)
    async with running(tmp_path, model, context_window=20_000, compact_at_tokens=50_000) as session:
        assert await session.runner.context_usage() is None
        await session.runner.send("Read it.", "later")
        await session.turns(1)
        usage = await session.runner.context_usage()
        assert usage is not None and usage.max_tokens == 20_000
        assert 1_000 < usage.tokens < 8_000
        assert usage.percent == pytest.approx(usage.tokens / 200)
        assert session.runner._agent._limit(FunctionModel(model)) == 17_000


async def test_the_agent_reads_the_projects_rules_and_never_calus_name(tmp_path: Path) -> None:
    """The system prompt has the project's `AGENTS.md`, cut if it is long, and the guide to
    honest code. Neither it nor a tool's description names calu (requirement 82)."""
    (tmp_path / "AGENTS.md").write_text("Keep functions small.\n" + "x" * 500_000, encoding="utf-8")
    prompts: list[str] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Record what the model is told."""
        prompts.append(info.instructions or "")
        for tool in info.function_tools:
            prompts.append(f"{tool.description} {tool.parameters_json_schema}")
        return ModelResponse(parts=[TextPart("ok")])

    async with running(tmp_path, model) as session:
        await session.runner.send("hello", "later")
        await session.turns(1)
    assert "Keep functions small." in prompts[0]
    assert "[cut here; read the rest in AGENTS.md]" in prompts[0]
    assert "# Honest code" in prompts[0] and "name: honest-code" not in prompts[0]
    assert len(prompts) == 10, "the system prompt and the nine tools"
    assert not any(NAME.search(prompt) for prompt in prompts)
    assert os.sep + "calu" not in prompts[0]


@pytest.mark.parametrize("failure", ["interrupt", "error"])
async def test_a_message_the_cut_off_request_took_in_is_not_sent_again(
    tmp_path: Path, failure: str
) -> None:
    """The second request has the message in it and does not come to its end. The message stays
    in the conversation, is reported once, and starts no turn of its own."""
    seen: list[list[str]] = []

    async def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Run one command, then be interrupted or fail, then answer."""
        prompts: list[str] = []
        for part in parts_of(messages, UserPromptPart):
            prompts.extend(part.content if isinstance(part.content, list) else [part.content])
        seen.append(prompts)
        if len(seen) == 1:
            return ModelResponse(parts=[call("shell", "c", command="true")])
        if len(seen) == 2:
            if failure == "error":
                raise ModelHTTPError(500, "scripted", "the provider is down")
            await session.runner.interrupt()
            await anyio.sleep_forever()
        return ModelResponse(parts=[TextPart("ok")])

    async def write_meanwhile(_step: Step) -> None:
        """Send a message for now while the call is being decided."""
        await session.runner.send("steer", "next")

    async with running(tmp_path, model, Gate(during=write_meanwhile)) as session:
        await session.runner.send("work", "later")
        await session.turns(1)
        await session.runner.send("go on", "later")
        await session.turns(2)
    assert seen == [["work"], ["work", "steer"], ["work", "steer", "go on"]]
    assert [event.text for event in session.of(UserInput)] == ["work", "steer", "go on"]
    first, second = session.of(TurnResult)
    assert first.subtype == ("interrupted" if failure == "interrupt" else "error")
    assert second.subtype == "success"


async def test_a_linked_hidden_place_is_hidden_where_the_link_leads(tmp_path: Path) -> None:
    """bubblewrap cannot mount over a link. A link to a directory, one to a file and a place
    below a linked directory are hidden under their real names, and a command that uses the
    links reads nothing. They are in the project here, because the sandbox has its own /tmp."""
    project = tmp_path / "project"
    home, dotfiles = project / "home", project / "dotfiles"
    for directory in (home, dotfiles / "aws", dotfiles / "config" / "gcloud"):
        directory.mkdir(parents=True)
    (dotfiles / "netrc").write_text("password", encoding="utf-8")
    for place in ("aws", "config/gcloud"):
        (dotfiles / place / "key").write_text("secret", encoding="utf-8")
    (home / ".aws").symlink_to(dotfiles / "aws")
    (home / ".netrc").symlink_to(dotfiles / "netrc")
    (home / ".config").symlink_to(dotfiles / "config")

    argv = sandbox_prefix(project, network=False, home=home)
    text = " ".join(argv)
    assert f"--tmpfs {dotfiles / 'aws'} " in text
    assert f"--ro-bind /dev/null {dotfiles / 'netrc'} " in text
    assert f"--tmpfs {dotfiles / 'config' / 'gcloud'} " in text
    assert str(home) not in text

    if problem := sandbox_problem(project, network=False):
        pytest.skip(problem)
    command = f"cat {home}/.netrc; ls -A {home}/.aws {home}/.config/gcloud && echo listed"
    status, output = await run_shell_command(
        command, project, env=clean_shell_env(), prefix=argv, timeout_s=10
    )
    assert status == 0 and "listed" in output, output
    assert "password" not in output and "key" not in output


@pytest.mark.parametrize("extra", [0, 40_000])
def test_a_character_between_the_kept_parts_is_whole_if_nothing_is_missing(extra: int) -> None:
    """The output is kept in two parts. A character across them is cut only when bytes between
    them were left out."""
    output = _Output()
    output.add(b"a" * (OUTPUT_HEAD_BYTES - 1) + "ä".encode() + b"b" * (extra + 1))
    text = output.text()
    if extra:
        assert text.startswith("a" * (OUTPUT_HEAD_BYTES - 1) + "\ufffd\n... [")
        assert text.endswith("] ...\n" + "b" * OUTPUT_TAIL_BYTES)
    else:
        assert text == "a" * (OUTPUT_HEAD_BYTES - 1) + "äb"


@pytest.mark.parametrize("fragment", ['{"type": "turn", "prompt_uu', '{"type": "goal", "cond'])
def test_what_follows_a_cut_off_line_is_kept(tmp_path: Path, fragment: str) -> None:
    """A full disk or a crash leaves the beginning of a line. The next record gets its own."""
    store = ConversationStore(tmp_path)
    path = tmp_path / f"{(cid := store.create(tmp_path))}.jsonl"

    def cut_off() -> None:
        """Leave a fragment at the end of the file."""
        with path.open("a", encoding="utf-8") as handle:
            handle.write(fragment)

    cut_off()
    store.append_turn(
        cid, prompt_uuid="u1", source="user", user_text="one", messages=turn("one", "1")
    )
    cut_off()
    store.append_goal(cid, "g")
    store.append_goal(cid, "h")
    assert store.user_inputs(cid) == ["one"] and len(store.load(cid)) == 2
    assert store.goal(cid) == "h"
    assert b"\n\n" not in path.read_bytes()


def texts_of(messages: list[ModelMessage]) -> list[tuple[str, str]]:
    """Write down what a conversation says, without times and ids of requests.

    Args:
        messages: The conversation.

    Returns:
        The kind and the content or the arguments of each part.
    """
    return [
        (part.part_kind, str(getattr(part, "content", None) or getattr(part, "args", "")))
        for message in messages
        for part in message.parts
    ]


@pytest.mark.parametrize(("compact_at", "complete"), [(600_000, 5), (10_000, 2)])
async def test_a_process_that_dies_in_a_turn_loses_none_of_its_steps(
    tmp_path: Path, compact_at: int, complete: int
) -> None:
    """A turn was written at its end only: when calu was killed during a long one, the resumed
    agent did not even know what it had been asked. At every request to the model and before
    every call, the file is read here as a new process would read it. A message sent while the
    turn runs is in it one step after the model got it, and a compaction within the turn takes
    nothing away. `complete` counts the requests before the first compaction."""
    write_files(tmp_path, 4, 12_000)
    store = ConversationStore(tmp_path / ".store")
    reader = Reader(reads=4)
    ids: list[str] = []
    lacks: list[list[tuple[str, str]]] = []
    calls: list[str] = []

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Compare the file with the request, then answer it."""
        stored = texts_of(store.load(ids[0]))
        lacks.append([part for part in texts_of(messages) if part not in stored])
        return reader(messages, info)

    class Watching(Gate):
        """Reads the file before each call."""

        async def pre_tool_use(self, *args: Any, **kwargs: Any) -> Any:
            """Note the last call of the file and what stands for its result."""
            *_, call, result = store.load(ids[0])[-2:]
            calls.append(call.parts[-1].tool_call_id)
            assert result.parts[0].tool_call_id == calls[-1]
            assert (result.parts[0].metadata or {}).get("pydantic_ai_synthesized_tool_return")
            if len(calls) == 2:
                await session.runner.send("And look twice.", "next")
            return await super().pre_tool_use(*args, **kwargs)

    async with running(tmp_path, model, Watching(), compact_at_tokens=compact_at) as session:
        ids.append(session.runner.session_id or "")
        await session.runner.send("Read them all.", "later")
        await session.turns(1)
        assert calls == ["r0", "r1", "r2", "r3"]
        sent = [("user-prompt", "And look twice.")]
        assert lacks[:complete] == [[], [], sent, [], []][:complete]
        assert store.user_inputs(ids[0]) == ["Read them all."]
        lines = list(store._records(ids[0]))
    # The same file without the line that closes the turn: the process died just before.
    assert [line["type"] for line in lines].count("turn") == 1 and lines[-1]["type"] == "turn"
    path = tmp_path / ".store" / f"{ids[0]}.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines[:-1]), encoding="utf-8")
    (cut_off,) = store._turns(ids[0])
    whole = ModelMessagesTypeAdapter.validate_python(lines[-1]["messages"])
    assert texts_of(store.load(ids[0])) == texts_of(whole)
    assert "And look twice." in str(cut_off["messages"])

    again = Reader(reads=0)
    async with running(tmp_path, again, resume_id=ids[0]) as session:
        await session.runner.send("Go on.", "later")
        await session.turns(1)
    known = str(again.seen[0])
    assert all(text in known for text in ("Read them all.", "file 0", "file 3", "And look twice."))
    assert store.user_inputs(ids[0]) == ["Read them all.", "Go on."]


def test_a_turn_without_an_end_is_put_together_from_its_parts(tmp_path: Path) -> None:
    """A later part replaces what an earlier one said about the same messages. The line of a
    whole turn counts more than its parts, wherever other turns stand, and a fork can cut
    before a turn that has parts only."""
    store = ConversationStore(tmp_path)
    cid = store.create(tmp_path)

    def part(uuid: str, start: int, messages: list[ModelMessage]) -> None:
        """Append a part of a turn."""
        store.append_part(
            cid, prompt_uuid=uuid, source="user", user_text=uuid, start=start, messages=messages
        )

    part("u1", 0, turn("one", "old"))
    store.append_turn(
        cid, prompt_uuid="u1", source="user", user_text="u1", messages=turn("one", "new")
    )
    part("u2", 0, turn("two", "x")[:1])
    part("u2", 0, turn("two, and more", "y"))
    part("u2", 2, turn("three", "z"))
    store.append_goal(cid, "g")
    part("u4", 0, turn("four", "4")[:1])
    said = [text for _, text in texts_of(store.load(cid))]
    assert said == ["one", "new", "two, and more", "y", "three", "z", "four"]
    assert store.user_inputs(cid) == ["u1", "u2", "u4"] and store.goal(cid) == "g"
    copy = store.fork(cid, tmp_path, before="u2")
    assert [text for _, text in texts_of(store.load(copy))] == ["one", "new"]
    assert store.load(store.fork(cid, tmp_path)) == store.load(cid)


def test_an_unknown_context_window_does_not_count_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session works with an assumed window, so `missing` does not name it, and a caller such
    as `calu doctor` does not call the harness unready. A sandbox that does not start is named
    for the same model."""
    problems = [""]
    monkeypatch.setattr(
        "calu.harness.adapters.pydantic_ai.harness.sandbox_problem", lambda *_, **__: problems[0]
    )
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-key")
    config = Config(pydantic_ai=PydanticAiConfig(model="openai:a-model-nobody-knows", sandbox=True))
    assert PYDANTIC_AI_HARNESS.missing(config) == []
    problems[0] = "no bwrap"
    (sandbox,) = PYDANTIC_AI_HARNESS.missing(config)
    assert "no bwrap" in sandbox


def test_subq_savant_has_known_window_and_requires_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SubQ Savant resolves with its 4M window when SUBQ_API_KEY is set, warns on unknown
    windows for other SubQ models, and reports missing when SUBQ_API_KEY is absent."""
    monkeypatch.setattr(
        "calu.harness.adapters.pydantic_ai.harness.sandbox_problem", lambda *_, **__: ""
    )
    savant = Config(pydantic_ai=PydanticAiConfig(model="subq:subq-savant-latest", sandbox=True))
    monkeypatch.delenv("SUBQ_API_KEY", raising=False)
    missing = PYDANTIC_AI_HARNESS.missing(savant)
    assert len(missing) == 1 and "subq:subq-savant-latest" in missing[0]

    monkeypatch.setenv("SUBQ_API_KEY", "test-subq-key")
    assert PYDANTIC_AI_HARNESS.missing(savant) == []
    assert PYDANTIC_AI_HARNESS.start_warnings(savant, workspace=tmp_path) == []

    snap = Config(pydantic_ai=PydanticAiConfig(model="subq:subq-snap-latest", sandbox=True))
    warnings = PYDANTIC_AI_HARNESS.start_warnings(snap, workspace=tmp_path)
    assert len(warnings) == 1 and "context window" in warnings[0]
