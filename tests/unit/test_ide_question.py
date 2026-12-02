"""Code questions of `calu ide` (`calu.ide.question`, `calu.ide.question_engine`).

No test starts Claude Code: the desk runs scripted engines, and the engine's own tests feed
it hand-built SDK messages. The tests write into `tmp_path` only; one reads no file outside
it (the subscription check is pointed at a home below `tmp_path`).
"""

import json
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, StreamEvent, ToolUseBlock
from claude_agent_sdk.types import PermissionResultDeny

from calu.config import PROVIDER_KEYS
from calu.credentials import CredentialStore
from calu.ide import question as q
from calu.ide.question import (
    LOOKUPS,
    Answer,
    Engine,
    Lookup,
    LookupFailed,
    Place,
    QuestionDesk,
    QuestionFailed,
    QuestionStopped,
    Tell,
    first_prompt,
    inside,
    lookup_params,
    lookup_tool,
    question_env,
    refusal,
    render_lookup,
    status_of,
)
from calu.ide.question_engine import ClaudeEngine, lookup_tools, question_options
from tests.unit.ide_helpers import Editor, Failed, bridged

pytestmark = pytest.mark.anyio


# ------------------------------------------------------------ what a session may do


def project(tmp_path: Path) -> Path:
    """Build a project with a source file, a decoy folder and a link that leaves it.

    Args:
        tmp_path: The test's directory.

    Returns:
        The project directory `tmp_path/project`; `tmp_path/secret.txt` is outside it.
    """
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("def plant():\n    return 1\n", encoding="utf-8")
    (root / ".caro").mkdir()
    (root / ".caro" / "settings.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret\n", encoding="utf-8")
    (root / "way-out").symlink_to(tmp_path / "secret.txt")
    return root


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "src/a.py"}),
        ("Grep", {"pattern": "plant"}),
        ("Grep", {"pattern": r"\.\./etc", "path": "src", "glob": "**/*.py"}),
        ("Glob", {"pattern": "**/*.py"}),
        ("Glob", {"pattern": "*.py", "path": "src"}),
        (lookup_tool("references"), {"path": "src/a.py", "line": 1, "symbol": "plant"}),
        (lookup_tool("workspace_symbols"), {"query": "plant"}),
    ],
)
def test_reading_inside_the_project_is_allowed(
    tmp_path: Path, tool: str, tool_input: dict[str, Any]
) -> None:
    """The three read tools and the lookups may run on paths inside the project; a regular
    expression may hold "..", since it is no path."""
    root = project(tmp_path)
    assert refusal(tool, tool_input, root, lookups=True) is None
    absolute = {**tool_input, "path": str(root / "src")} if "path" in tool_input else tool_input
    assert refusal(tool, absolute, root, lookups=True) is None


@pytest.mark.parametrize(
    "tool",
    [
        "Bash",
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "WebFetch",
        "WebSearch",
        "Agent",
        "Task",
        "Skill",
        "TodoWrite",
        "mcp__other__read",
        "mcp__editor__rename",
        "",
    ],
)
def test_every_other_tool_is_refused(tmp_path: Path, tool: str) -> None:
    """A tool that writes, runs, reaches the network or is unknown is refused, also with an
    input that names a file inside the project."""
    root = project(tmp_path)
    reason = refusal(tool, {"file_path": "src/a.py", "command": "ls"}, root, lookups=True)
    assert reason == q.READ_ONLY


def test_a_lookup_is_refused_in_a_session_without_lookups(tmp_path: Path) -> None:
    """The lookup tools exist only for a session that was given them."""
    root = project(tmp_path)
    call = {"path": "src/a.py", "line": 1, "symbol": "plant"}
    assert refusal(lookup_tool("definition"), call, root, lookups=False) == q.READ_ONLY


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "/etc/passwd"}),
        ("Read", {"file_path": "../secret.txt"}),
        ("Read", {"file_path": "~/.ssh/id_ed25519"}),
        ("Read", {"file_path": "way-out"}),
        ("Read", {"file_path": 7}),
        ("Grep", {"pattern": "x", "path": ".."}),
        ("Glob", {"pattern": "*", "path": "/"}),
        (lookup_tool("hover"), {"path": "/etc/passwd", "line": 1, "symbol": "root"}),
    ],
)
def test_a_path_outside_the_project_is_refused(
    tmp_path: Path, tool: str, tool_input: dict[str, Any]
) -> None:
    """An absolute path elsewhere, a climb with "..", a home path and a link that leaves the
    project are all outside."""
    reason = refusal(tool, tool_input, project(tmp_path), lookups=True)
    assert reason is not None and "not inside the project directory" in reason


@pytest.mark.parametrize(
    ("tool", "tool_input", "reason"),
    [
        ("Read", {}, q.NO_FILE),
        ("Read", {"file_path": ".caro/settings.json"}, q.NO_DECOY),
        ("Grep", {"pattern": "token", "path": ".caro"}, q.NO_DECOY),
        ("Glob", {"pattern": ".caro/*"}, q.NO_DECOY),
        ("Glob", {"pattern": "/etc/*"}, q.LEAVES.format(pattern="/etc/*")),
        ("Glob", {"pattern": "../*"}, q.LEAVES.format(pattern="../*")),
        ("Glob", {"pattern": "~/*"}, q.LEAVES.format(pattern="~/*")),
        ("Grep", {"pattern": "x", "glob": "../../*"}, q.LEAVES.format(pattern="../../*")),
    ],
)
def test_decoys_patterns_that_leave_and_a_read_without_a_path_are_refused(
    tmp_path: Path, tool: str, tool_input: dict[str, Any], reason: str
) -> None:
    """Each refusal says why."""
    assert refusal(tool, tool_input, project(tmp_path), lookups=True) == reason


def test_inside_gives_the_resolved_path_or_nothing(tmp_path: Path) -> None:
    """The project itself and what is below it are inside; a link is followed first."""
    root = project(tmp_path)
    assert inside(root, "src/a.py") == (root / "src" / "a.py").resolve()
    assert inside(root, ".") == root.resolve()
    assert inside(root, "way-out") is None
    assert inside(root, "") is None


# ------------------------------------------------------------------ the environment


def test_a_subscription_login_hides_the_anthropic_key(tmp_path: Path) -> None:
    """With a Claude account's login in the credentials file the session gets no Anthropic
    key, so Claude Code uses the subscription. The checkers' keys are hidden either way."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    without = question_env({}, home)
    assert "ANTHROPIC_API_KEY" not in without
    assert set(PROVIDER_KEYS) <= set(without) and set(without.values()) == {""}
    login = {"claudeAiOauth": {"accessToken": "made-up", "refreshToken": "made-up"}}
    (home / ".claude" / ".credentials.json").write_text(json.dumps(login), encoding="utf-8")
    with_login = question_env({}, home)
    assert with_login["ANTHROPIC_API_KEY"] == "" and with_login["ANTHROPIC_AUTH_TOKEN"] == ""


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"claudeAiOauth": {}}', "{}"])
def test_a_credentials_file_without_a_login_is_no_subscription(
    tmp_path: Path, content: str
) -> None:
    """A missing, broken or empty credentials file leaves the Anthropic key in place."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    assert not q.has_subscription({}, home)
    (home / ".claude" / ".credentials.json").write_text(content, encoding="utf-8")
    assert not q.has_subscription({}, home)


def test_the_login_is_also_found_through_the_environment(tmp_path: Path) -> None:
    """An OAuth token in the environment counts, and so does a credentials file in
    `CLAUDE_CONFIG_DIR`."""
    assert q.has_subscription({"CLAUDE_CODE_OAUTH_TOKEN": "made-up"}, tmp_path)
    other = tmp_path / "config"
    other.mkdir()
    login = {"claudeAiOauth": {"refreshToken": "made-up"}}
    (other / ".credentials.json").write_text(json.dumps(login), encoding="utf-8")
    assert q.has_subscription({"CLAUDE_CONFIG_DIR": str(other)}, tmp_path)


# ------------------------------------------------------------------ prompt and texts


def test_the_first_prompt_names_the_place_and_quotes_the_selection() -> None:
    """File, lines and the selected text in a fence the text cannot close, then the
    question."""
    place = Place("src/a.py", 3, 5, "x = 1\n```\ny = 2")
    prompt = first_prompt(place, "What does this do?", [])
    assert "src/a.py, lines 3-5." in prompt
    assert "````\nx = 1\n```\ny = 2\n````" in prompt
    assert prompt.endswith("Question: What does this do?")
    assert "src/a.py, line 3." in first_prompt(Place("src/a.py", 3, 3, "x"), "Why?", [])


def test_a_long_selection_is_named_and_the_history_comes_first() -> None:
    """A selection beyond the limit is not quoted; a new session of an old thread is told
    the earlier exchanges."""
    place = Place("src/a.py", 1, 900, "x" * (q.MAX_PLACE_CHARS + 1))
    prompt = first_prompt(place, "And this?", [("What is A?", "A is a class.")])
    assert "x" * 100 not in prompt and "read it in the file" in prompt
    assert prompt.index("Question: What is A?") < prompt.index("Question: And this?")
    assert "Answer: A is a class." in prompt
    assert first_prompt(None, "Where is the entry point?", []) == (
        "Question: Where is the entry point?"
    )


def test_the_status_says_what_a_tool_call_does() -> None:
    """One short line per tool call, for the editor."""
    assert status_of("Read", {"file_path": "src/a.py"}) == "Reading src/a.py"
    assert status_of("Grep", {"pattern": "plant"}) == "Searching for 'plant'"
    assert status_of("Glob", {"pattern": "**/*.py"}) == "Listing **/*.py"
    lookup = status_of(lookup_tool("references"), {"path": "a.py", "line": 1, "symbol": "plant"})
    assert lookup == "Looking up references of plant"
    assert status_of("Grep", {"pattern": "x" * 200}).endswith("…'")


def test_a_lookups_input_is_checked_and_its_path_made_relative(tmp_path: Path) -> None:
    """The editor is asked with a path relative to the project; a path outside, a missing
    name and a line that is no line number are refused."""
    root = project(tmp_path)
    at = next(kind for kind in LOOKUPS if kind.name == "references")
    asked = lookup_params(
        at, {"path": str(root / "src/a.py"), "line": 1, "symbol": " plant "}, root
    )
    assert asked == {"path": "src/a.py", "line": 1, "symbol": "plant"}
    for bad in (
        {"path": "/etc/passwd", "line": 1, "symbol": "x"},
        {"path": "src/a.py", "line": 0, "symbol": "x"},
        {"path": "src/a.py", "line": True, "symbol": "x"},
        {"path": "src/a.py", "line": 1, "symbol": ""},
        {"line": 1, "symbol": "x"},
    ):
        with pytest.raises(LookupFailed):
            lookup_params(at, bad, root)


def test_a_lookups_result_is_written_as_lines() -> None:
    """Locations, symbols and hover text each have their form; an empty result says so."""
    locations = {"locations": [{"path": "a.py", "line": 3, "text": " plant() "}], "truncated": True}
    assert render_lookup(locations) == "a.py:3: plant()\n(There are more; the list was cut.)"
    assert render_lookup({"locations": []}) == "Nothing found."
    symbols = {"symbols": [{"name": "plant", "kind": "method", "path": "a.py", "line": 9}]}
    assert render_lookup(symbols) == "method plant a.py:9"
    held = {
        "symbols": [{"name": "p", "kind": "method", "path": "a.py", "line": 9, "container": "D"}]
    }
    assert render_lookup(held) == "method p (D) a.py:9"
    assert render_lookup({"text": " def plant() -> int "}) == "def plant() -> int"
    assert render_lookup({"text": ""}) == "The editor shows nothing there."
    assert render_lookup(["odd"]) == '["odd"]'
    assert render_lookup({"text": "x" * (q.MAX_LOOKUP_CHARS + 5)}).endswith("(The result was cut.)")


# --------------------------------------------------------------------- the desk


class FakeEngine:
    """A scripted session: it answers with the prompt it got."""

    def __init__(self, engines: Engines, lookup: Lookup | None) -> None:
        """Create the engine of one opened session.

        Args:
            engines: The factory that opened it; its switches say how to answer.
            lookup: The editor's lookups the session was given.
        """
        self.engines = engines
        self.lookup = lookup
        self.prompts: list[str] = []
        self.stopped = False
        self.release = anyio.Event()

    async def ask(self, prompt: str, tell: Tell) -> Answer:
        """Answer as the factory's switches say (`Engines`).

        Args:
            prompt: The question.
            tell: Receives one status and one text.

        Returns:
            "answer to: <prompt>", or the result of the scripted lookup.

        Raises:
            QuestionFailed: With `Engines.fail_answer`.
            QuestionStopped: After `interrupt`.
        """
        self.prompts.append(prompt)
        await tell("status", "Reading src/a.py")
        await tell("text", "The answer so")
        if self.engines.hold:
            await self.release.wait()
        if self.stopped:
            self.stopped = False
            raise QuestionStopped()
        if self.engines.fail_answer:
            raise QuestionFailed(self.engines.fail_answer)
        if self.engines.look_up is not None and self.lookup is not None:
            kind, params = self.engines.look_up
            try:
                found = await self.lookup(kind, params)
            except LookupFailed as failed:
                return Answer(f"lookup failed: {failed}", "fake", 1, None)
            return Answer(render_lookup(found), "fake", 1, None)
        return Answer(f"answer to: {prompt}", "fake", 7, 0.01)

    async def interrupt(self) -> None:
        """Make the held answer end as stopped."""
        self.stopped = True
        self.release.set()


class Engines:
    """Opens `FakeEngine`s for a desk and counts them."""

    def __init__(self) -> None:
        """Create the factory with every switch off."""
        self.opened: list[FakeEngine] = []
        self.calls: list[tuple[Path, str, str | None, bool]] = []
        """(project, model, effort, whether lookups were given) per opened session."""
        self.closed = 0
        self.fail_start = ""
        """A reason: the next session does not start."""
        self.fail_answer = ""
        """A reason: answers fail."""
        self.hold = False
        """Whether an answer waits for `FakeEngine.release`."""
        self.look_up: tuple[str, dict[str, Any]] | None = None
        """A lookup every answer asks the editor for."""

    def __call__(
        self, project: Path, model: str, effort: str | None, lookup: Lookup | None
    ) -> AbstractAsyncContextManager[Engine]:
        """Open a session, as `calu.ide.question.OpenEngine` asks.

        Args:
            project: The project directory.
            model: The model.
            effort: The effort.
            lookup: The editor's lookups.

        Returns:
            The context manager of a `FakeEngine`; entering it raises `QuestionFailed` while
            `fail_start` is set.
        """

        @asynccontextmanager
        async def session() -> AsyncGenerator[Engine]:
            """Run one scripted session."""
            if self.fail_start:
                raise QuestionFailed(self.fail_start)
            self.calls.append((project, model, effort, lookup is not None))
            engine = FakeEngine(self, lookup)
            self.opened.append(engine)
            try:
                yield engine
            finally:
                self.closed += 1

        return session()


def question_events(editor: Editor) -> list[dict[str, Any]]:
    """Return the `ide.question.event` notifications an editor got.

    Args:
        editor: The editor.

    Returns:
        Their params, in order.
    """
    return [params for name, params in editor.notifications if name == "ide.question.event"]


async def until(condition: Any, timeout: float = 10) -> None:
    """Wait until a condition holds.

    Args:
        condition: Called without arguments; the wait ends when it returns something true.
        timeout: Seconds before the wait fails.
    """
    with anyio.fail_after(timeout):
        while not condition():
            await anyio.sleep(0.01)


async def test_a_question_gets_its_answer_and_a_follow_up_the_same_session(
    tmp_path: Path, store: CredentialStore
) -> None:
    """The first question opens a session with the place in its prompt; the progress comes
    as notifications; a follow-up goes to the same session as the bare question."""
    engines = Engines()
    async with bridged(tmp_path, store, question_engine=engines) as editor:
        first = await editor.request(
            "ide.question.ask",
            {
                "question": " What does plant do? ",
                "path": "src/a.py",
                "start_line": 3,
                "end_line": 4,
                "text": "def plant():\n    return 1",
                "model": "sonnet",
                "effort": "low",
            },
        )
        thread = first["question_id"]
        assert first["answer"].endswith("Question: What does plant do?")
        assert "src/a.py, lines 3-4." in first["answer"]
        assert (first["model"], first["duration_ms"], first["cost_usd"]) == ("fake", 7, 0.01)
        assert engines.calls == [(tmp_path.resolve(), "sonnet", "low", True)]
        assert question_events(editor) == [
            {"question_id": thread, "type": "status", "text": "Reading src/a.py"},
            {"question_id": thread, "type": "text", "text": "The answer so"},
        ]
        second = await editor.request(
            "ide.question.ask", {"question_id": thread, "question": "And why?"}
        )
        assert second == {**first, "answer": "answer to: And why?"}
        assert len(engines.opened) == 1 and engines.opened[0].prompts[1] == "And why?"
    assert engines.closed == 1, "the bridge's end ends the session"


async def test_the_defaults_are_opus_and_lookups(tmp_path: Path, store: CredentialStore) -> None:
    """Without a model the session runs on the default; `lookups: false` gives none."""
    engines = Engines()
    async with bridged(tmp_path, store, question_engine=engines) as editor:
        await editor.request("ide.question.ask", {"question": "Where is main?"})
        await editor.request("ide.question.ask", {"question": "Where?", "lookups": False})
        assert [call[1:] for call in engines.calls] == [("opus", None, True), ("opus", None, False)]


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"question": "   "},
        {"question": 5},
        {"question": "x", "path": "a.py", "start_line": 0},
        {"question": "x", "path": "a.py", "end_line": "4"},
        {"question": "x", "history": "none"},
        {"question": "x", "history": [{"question": "a"}]},
        {"question": "x", "model": 5},
    ],
)
async def test_a_malformed_question_is_refused(
    tmp_path: Path, store: CredentialStore, params: dict[str, Any]
) -> None:
    """Bad params are `INVALID_PARAMS`, and no session starts for them."""
    engines = Engines()
    async with bridged(tmp_path, store, question_engine=engines) as editor:
        with pytest.raises(Failed) as refused:
            await editor.request("ide.question.ask", params)
        assert refused.value.code == -32602
        assert engines.opened == []


async def test_a_session_that_does_not_start_fails_the_question_with_the_reason(
    tmp_path: Path, store: CredentialStore
) -> None:
    """The reason reaches the editor, and the next question starts a new session."""
    engines = Engines()
    engines.fail_start = "Claude Code was not found."
    async with bridged(tmp_path, store, question_engine=engines) as editor:
        with pytest.raises(Failed) as failed:
            await editor.request("ide.question.ask", {"question": "x", "question_id": "t1"})
        assert (failed.value.code, failed.value.message) == (-32020, "Claude Code was not found.")
        engines.fail_start = ""
        again = await editor.request("ide.question.ask", {"question": "x", "question_id": "t1"})
        assert again["question_id"] == "t1" and len(engines.opened) == 1


async def test_a_failed_answer_ends_the_session_and_the_history_starts_the_next(
    tmp_path: Path, store: CredentialStore
) -> None:
    """After a failure the thread has no session; its next question opens one and tells it
    the earlier exchange."""
    engines = Engines()
    async with bridged(tmp_path, store, question_engine=engines) as editor:
        await editor.request("ide.question.ask", {"question": "What is A?", "question_id": "t1"})
        engines.fail_answer = "Not logged in · Please run /login"
        with pytest.raises(Failed) as failed:
            await editor.request("ide.question.ask", {"question": "And B?", "question_id": "t1"})
        assert (failed.value.code, failed.value.message) == (-32020, engines.fail_answer)
        await until(lambda: engines.closed == 1)
        engines.fail_answer = ""
        history = [{"question": "What is A?", "answer": "A is a class."}]
        revived = await editor.request(
            "ide.question.ask", {"question": "And B?", "question_id": "t1", "history": history}
        )
        assert len(engines.opened) == 2
        assert "Answer: A is a class." in revived["answer"]
        assert revived["answer"].endswith("Question: And B?")


async def test_a_second_question_while_one_runs_is_refused_and_stop_ends_the_first(
    tmp_path: Path, store: CredentialStore
) -> None:
    """A thread answers one question at a time. Stopping ends the answer with its own code
    and leaves the session for the next question."""
    engines = Engines()
    engines.hold = True
    answers: list[Failed] = []

    async def ask_first(editor: Editor) -> None:
        """Ask the question that is held, and keep how it ended.

        Args:
            editor: The editor.
        """
        try:
            await editor.request("ide.question.ask", {"question": "x", "question_id": "t1"})
        except Failed as failed:
            answers.append(failed)

    async with bridged(tmp_path, store, question_engine=engines) as editor:
        async with anyio.create_task_group() as asking:
            asking.start_soon(ask_first, editor)
            await until(lambda: engines.opened and engines.opened[0].prompts)
            with pytest.raises(Failed) as busy:
                await editor.request("ide.question.ask", {"question": "y", "question_id": "t1"})
            assert busy.value.code == -32022
            assert await editor.request("ide.question.stop", {"question_id": "t1"}) == {}
        assert [failed.code for failed in answers] == [-32021]
        engines.hold = False
        after = await editor.request("ide.question.ask", {"question": "z", "question_id": "t1"})
        assert after["answer"] == "answer to: z" and len(engines.opened) == 1
        assert await editor.request("ide.question.stop", {"question_id": "t1"}) == {}
        with pytest.raises(Failed) as missing:
            await editor.request("ide.question.stop", {})
        assert missing.value.code == -32602


async def test_closing_a_thread_ends_its_session_and_a_running_answer(
    tmp_path: Path, store: CredentialStore
) -> None:
    """`ide.question.close` ends the session; a question that waited is told it was
    stopped. Closing a thread without a session is no error."""
    engines = Engines()
    engines.hold = True
    ended: list[int] = []

    async def ask(editor: Editor) -> None:
        """Ask the question that is held, and keep the code it ended with.

        Args:
            editor: The editor.
        """
        try:
            await editor.request("ide.question.ask", {"question": "x", "question_id": "t1"})
        except Failed as failed:
            ended.append(failed.code)

    async with bridged(tmp_path, store, question_engine=engines) as editor:
        async with anyio.create_task_group() as asking:
            asking.start_soon(ask, editor)
            await until(lambda: engines.opened and engines.opened[0].prompts)
            assert await editor.request("ide.question.close", {"question_id": "t1"}) == {}
        assert ended == [-32021] and engines.closed == 1
        assert await editor.request("ide.question.close", {"question_id": "t1"}) == {}


async def test_a_lookup_goes_to_the_editor_and_its_result_to_the_session(
    tmp_path: Path, store: CredentialStore
) -> None:
    """The session's lookup arrives as a notification; the editor's answer, sent as a
    request, becomes the lookup's result. An error of the editor fails the lookup."""
    engines = Engines()
    engines.look_up = ("references", {"path": "src/a.py", "line": 1, "symbol": "plant"})
    answers: list[dict[str, Any]] = []

    async def ask(editor: Editor) -> None:
        """Ask one question and keep its result.

        Args:
            editor: The editor.
        """
        answers.append(
            await editor.request("ide.question.ask", {"question": "x", "question_id": "t1"})
        )

    def lookups(editor: Editor) -> list[dict[str, Any]]:
        """Return the lookups the editor was asked for.

        Args:
            editor: The editor.

        Returns:
            The params of the `ide.question.lookup` notifications.
        """
        return [p for name, p in editor.notifications if name == "ide.question.lookup"]

    async with bridged(tmp_path, store, question_engine=engines) as editor:
        async with anyio.create_task_group() as asking:
            asking.start_soon(ask, editor)
            await until(lambda: lookups(editor))
            asked = lookups(editor)[0]
            lookup_id = asked.pop("lookup_id")
            assert asked == {"question_id": "t1", "kind": "references", **engines.look_up[1]}
            found = {"locations": [{"path": "src/b.py", "line": 4, "text": "plant()"}]}
            done = await editor.request(
                "ide.question.lookup_result", {"lookup_id": lookup_id, "result": found}
            )
            assert done == {}
        assert answers[0]["answer"] == "src/b.py:4: plant()"
        async with anyio.create_task_group() as asking:
            asking.start_soon(ask, editor)
            await until(lambda: len(lookups(editor)) == 2)
            await editor.request(
                "ide.question.lookup_result",
                {"lookup_id": lookups(editor)[1]["lookup_id"], "error": "No language server."},
            )
        assert answers[1]["answer"] == "lookup failed: No language server."
        assert await editor.request("ide.question.lookup_result", {"lookup_id": "gone"}) == {}


async def desk_with(
    tasks: anyio.abc.TaskGroup, tmp_path: Path, engines: Engines, **options: Any
) -> tuple[QuestionDesk, list[tuple[str, dict[str, Any]]]]:
    """Create a desk whose notifications are collected in a list.

    Args:
        tasks: The task group its sessions run in.
        tmp_path: The project directory.
        engines: Opens its sessions.
        **options: Further arguments of `QuestionDesk`.

    Returns:
        The desk and the list of (method, params) it sent.
    """
    sent: list[tuple[str, dict[str, Any]]] = []

    async def notify(method: str, params: dict[str, Any]) -> None:
        """Keep one notification.

        Args:
            method: Its method.
            params: Its params.
        """
        sent.append((method, params))

    return QuestionDesk(tmp_path, notify, tasks, engines, **options), sent


async def test_an_idle_session_ends_and_the_editor_that_does_not_answer_fails_the_lookup(
    tmp_path: Path,
) -> None:
    """A session ends after `idle_s` without a question. A lookup the editor does not
    answer within `lookup_wait_s` fails with a sentence for the model."""
    engines = Engines()
    engines.look_up = ("hover", {"path": "a.py", "line": 1, "symbol": "x"})
    async with anyio.create_task_group() as tasks:
        desk, _sent = await desk_with(tasks, tmp_path, engines, idle_s=0.2, lookup_wait_s=0.05)
        ask = desk.handlers["ide.question.ask"]
        answer = await ask({"question": "x", "question_id": "t1"})
        assert answer["answer"] == "lookup failed: The editor did not answer the lookup in time."
        assert desk.open == ["t1"]
        await until(lambda: engines.closed == 1)
        assert desk.open == []
        tasks.cancel_scope.cancel()


async def test_one_session_more_than_the_limit_ends_the_idle_one_used_longest_ago(
    tmp_path: Path,
) -> None:
    """With two sessions allowed, a third thread ends the first; the first thread's next
    question opens a session again."""
    engines = Engines()
    async with anyio.create_task_group() as tasks:
        desk, _sent = await desk_with(tasks, tmp_path, engines, max_open=2)
        ask = desk.handlers["ide.question.ask"]
        for thread in ("t1", "t2", "t3"):
            await ask({"question": "x", "question_id": thread})
        await until(lambda: engines.closed == 1)
        assert desk.open == ["t2", "t3"]
        await ask({"question": "y", "question_id": "t1"})
        assert len(engines.opened) == 4
        await desk.close()
        await until(lambda: engines.closed == 4)
        assert desk.open == []


# ----------------------------------------------------------------- the real options


def test_the_options_leave_claude_code_nothing_but_reading(tmp_path: Path) -> None:
    """Every layer of `question_options` is set: the tool list, the disallowed tools, the
    permission mode with nothing approved in advance, no settings, no other MCP server, no
    transcript."""

    async def lookup(kind: str, params: dict[str, Any]) -> Any:
        """Stand for the editor.

        Args:
            kind: The lookup.
            params: Its parameters.
        """
        return {"locations": []}

    root = project(tmp_path)
    options = question_options(root, "opus", None, lookup)
    assert options.tools == ["Read", "Grep", "Glob"]
    assert options.allowed_tools == [], "only the hook approves a call"
    assert {"Bash", "Edit", "Write", "WebFetch", "WebSearch", "Agent"} <= set(
        options.disallowed_tools
    )
    assert options.permission_mode == "dontAsk"
    assert options.setting_sources == [] and options.strict_mcp_config is True
    assert list(options.mcp_servers) == ["editor"]  # type: ignore[arg-type]
    assert options.extra_args == {"no-session-persistence": None}
    assert (options.cwd, options.model, options.effort) == (str(root), "opus", None)
    assert set(PROVIDER_KEYS) <= set(options.env)
    plain = question_options(root, "opus", "low", None)
    assert plain.mcp_servers == {} and plain.allowed_tools == []
    assert plain.effort == "low"


async def test_the_hook_decides_every_call_and_nothing_that_asks_is_allowed(
    tmp_path: Path,
) -> None:
    """The PreToolUse hook allows a read inside the project and denies a command with the
    reason; `can_use_tool` denies whatever it is asked."""
    root = project(tmp_path)
    options = question_options(root, "opus", None, None)
    assert options.hooks is not None and options.can_use_tool is not None
    matcher = options.hooks["PreToolUse"][0]
    assert matcher.matcher is None, "the hook sees every tool"
    hook: Any = matcher.hooks[0]
    read = await hook({"tool_name": "Read", "tool_input": {"file_path": "src/a.py"}}, None, None)
    assert read["hookSpecificOutput"]["permissionDecision"] == "allow"
    for call in (
        {"tool_name": "Bash", "tool_input": {"command": "rm -rf ."}},
        {"tool_name": "Read", "tool_input": {"file_path": "/etc/passwd"}},
        {"tool_name": "Read", "tool_input": "src/a.py"},
        {"tool_name": lookup_tool("hover"), "tool_input": {"path": "src/a.py"}},
        {},
    ):
        denied = (await hook(call, None, None))["hookSpecificOutput"]
        assert denied["permissionDecision"] == "deny" and denied["permissionDecisionReason"]
    asked: Any = options.can_use_tool
    answer = await asked("Read", {"file_path": "src/a.py"}, None)
    assert isinstance(answer, PermissionResultDeny) and answer.message == q.READ_ONLY


async def test_a_lookup_tool_asks_the_editor_and_refuses_a_path_outside(tmp_path: Path) -> None:
    """The MCP tool sends checked parameters and returns the result as text; a path outside
    the project is an error result and the editor is not asked."""
    root = project(tmp_path)
    asked: list[tuple[str, dict[str, Any]]] = []

    async def lookup(kind: str, params: dict[str, Any]) -> Any:
        """Stand for the editor and keep what it was asked.

        Args:
            kind: The lookup.
            params: Its parameters.
        """
        asked.append((kind, params))
        return {"locations": [{"path": "src/a.py", "line": 1, "text": "def plant():"}]}

    tools = {tool.name: tool for tool in lookup_tools(root, lookup)}
    assert list(tools) == [kind.name for kind in LOOKUPS]
    found = await tools["definition"].handler({"path": "src/a.py", "line": 2, "symbol": "plant"})
    assert found == {"content": [{"type": "text", "text": "src/a.py:1: def plant():"}]}
    assert asked == [("definition", {"path": "src/a.py", "line": 2, "symbol": "plant"})]
    refused = await tools["definition"].handler({"path": "/etc/passwd", "line": 1, "symbol": "x"})
    assert refused["is_error"] is True and len(asked) == 1


# ------------------------------------------------------------------- the engine


class FakeClient:
    """Stands for `ClaudeSDKClient`: it replays messages for each question."""

    def __init__(self, messages: list[Any]) -> None:
        """Keep the messages of one answer.

        Args:
            messages: What `receive_response` yields.
        """
        self.messages = messages
        self.queries: list[str] = []
        self.interrupted = False

    async def query(self, prompt: str) -> None:
        """Take a question.

        Args:
            prompt: The question.
        """
        self.queries.append(prompt)

    async def receive_response(self) -> AsyncGenerator[Any]:
        """Yield the scripted messages."""
        for message in self.messages:
            yield message

    async def interrupt(self) -> None:
        """Note the interrupt."""
        self.interrupted = True


def delta(text: str, parent: str | None = None) -> StreamEvent:
    """Build a partial-message event that adds text.

    Args:
        text: The added text.
        parent: The tool call of a subagent the event belongs to, or None.
    """
    event = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}
    return StreamEvent(uuid="u", session_id="s", event=event, parent_tool_use_id=parent)


def result(text: str | None, is_error: bool = False, subtype: str = "success") -> ResultMessage:
    """Build the result message that ends an answer.

    Args:
        text: The result text.
        is_error: Whether Claude Code reports an error.
        subtype: The result's subtype.
    """
    return ResultMessage(
        subtype=subtype,
        duration_ms=1200,
        duration_api_ms=900,
        is_error=is_error,
        num_turns=2,
        session_id="s",
        total_cost_usd=0.02,
        result=text,
    )


async def answer_of(messages: list[Any]) -> tuple[Answer, list[tuple[str, str]], FakeClient]:
    """Run `ClaudeEngine.ask` over scripted messages.

    Args:
        messages: What the client yields.

    Returns:
        The answer, the progress that was told, and the client.
    """
    told: list[tuple[str, str]] = []

    async def tell(kind: str, text: str) -> None:
        """Keep one progress event.

        Args:
            kind: "status" or "text".
            text: Its text.
        """
        told.append((kind, text))

    client = FakeClient(messages)
    engine = ClaudeEngine(client)  # type: ignore[arg-type]
    return await engine.ask("What does plant do?", tell), told, client


async def test_the_engine_reports_tool_calls_and_the_growing_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each tool call is a status; the text of the message being written is told as it
    grows and starts anew with each message; the answer is Claude Code's result."""
    monkeypatch.setattr("calu.ide.question_engine.TEXT_INTERVAL_S", 0.0)
    start = StreamEvent(uuid="u", session_id="s", event={"type": "message_start"})
    reading = AssistantMessage(
        content=[ToolUseBlock(id="t", name="Read", input={"file_path": "src/a.py"})],
        model="claude-opus",
    )
    messages = [
        start,
        delta("Let me look."),
        delta("inside a subagent", parent="tool-1"),
        reading,
        start,
        delta("It returns "),
        delta("1."),
        result("It returns 1."),
    ]
    answer, told, client = await answer_of(messages)
    assert client.queries == ["What does plant do?"]
    assert answer == Answer("It returns 1.", "claude-opus", 1200, 0.02)
    assert told == [
        ("text", "Let me look."),
        ("status", "Reading src/a.py"),
        ("text", "It returns "),
        ("text", "It returns 1."),
    ]


async def test_an_error_result_fails_the_question_with_claude_codes_words() -> None:
    """Claude Code's own message reaches the user, e.g. that nobody is logged in; a stream
    that ends without a result fails too."""
    with pytest.raises(QuestionFailed, match="Please run /login"):
        await answer_of([result("Not logged in · Please run /login", is_error=True)])
    with pytest.raises(QuestionFailed, match="error_max_turns"):
        await answer_of([result(None, is_error=True, subtype="error_max_turns")])
    with pytest.raises(QuestionFailed, match="without an answer"):
        await answer_of([delta("half")])


async def test_an_interrupted_answer_is_stopped_not_failed() -> None:
    """After `interrupt` the result of the turn counts as stopped."""
    told: list[str] = []
    client = FakeClient([result("partial", is_error=True, subtype="error_during_execution")])
    engine = ClaudeEngine(client)  # type: ignore[arg-type]

    async def tell(kind: str, text: str) -> None:
        """Keep the text of one progress event.

        Args:
            kind: "status" or "text".
            text: Its text.
        """
        told.append(text)

    real = client.receive_response

    async def interrupted_first() -> AsyncGenerator[Any]:
        """Interrupt the engine, then yield the scripted messages."""
        await engine.interrupt()
        async for message in real():
            yield message

    client.receive_response = interrupted_first  # type: ignore[method-assign]
    with pytest.raises(QuestionStopped):
        await engine.ask("x", tell)
    assert client.interrupted
