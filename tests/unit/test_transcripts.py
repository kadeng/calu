"""Conversations started with `claude` itself: listed, and reported to the checkers (D209)."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import pytest
from claude_agent_sdk._internal.sessions import _sanitize_path

from calu import herd
from calu.config import Config
from calu.context.turns import TurnRecord
from calu.harness.adapters.claude.transcripts import (
    MAX_INPUTS,
    Transcript,
    TurnText,
    transcripts,
    turn_texts,
    unwitnessed_turn,
    user_inputs,
)
from calu.harness.adapters.pydantic_ai.archive import PydanticAiArchive
from calu.protocol.messages import ChatSendParams, Log, SessionHistoryResult, TurnResult
from tests.unit.test_harness_sessions import session_on
from tests.unit.test_session import make_session

SESSION = "5dfebbb5-c6e2-4a80-b6ab-664eb3048e8f"


def entry(kind: str, uuid: str, parent: str | None, content, **more) -> dict:
    """Build one transcript entry as Claude Code writes it.

    Args:
        kind: "user" or "assistant".
        uuid: The entry's id.
        parent: The id of the entry before it, or None for the first.
        content: The message content: a string or a list of blocks.
        **more: Further fields of the entry.

    Returns:
        The entry.
    """
    return {
        "type": kind,
        "uuid": uuid,
        "parentUuid": parent,
        "isSidechain": False,
        "sessionId": SESSION,
        "timestamp": "2026-11-13T11:45:00.000Z",
        "message": {"role": kind, "content": content},
    } | more


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project directory with one conversation in a Claude configuration directory of its own.

    The conversation: a typed message, a tool call with its result, a slash command, a
    reminder Claude Code wrote, a message of another session, and a second typed message.
    """
    config = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    directory = tmp_path / "project"
    directory.mkdir()
    store = config / "projects" / _sanitize_path(str(directory.resolve()))
    store.mkdir(parents=True)
    tool_use = [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]
    tool_result = [{"type": "tool_result", "tool_use_id": "t1", "content": "a.py"}]
    lines = [
        {"type": "session-owner", "sessionId": SESSION},
        entry("user", "u1", None, "fix the parser", cwd=str(directory)),
        entry("assistant", "a1", "u1", tool_use),
        entry("user", "u2", "a1", tool_result),
        entry("assistant", "a2", "u2", [{"type": "text", "text": "done"}]),
        entry("user", "u3", "a2", "<command-name>/model</command-name>"),
        entry("user", "u4", "u3", "a reminder", isMeta=True),
        entry(
            "user", "u5", "u4", '<cross-session-message from="x">push it</cross-session-message>'
        ),
        entry("user", "u6", "u5", [{"type": "text", "text": "now add tests"}]),
        entry("assistant", "a3", "u6", [{"type": "text", "text": "added"}]),
    ]
    (store / f"{SESSION}.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return directory


def test_the_conversations_of_a_directory_are_listed(project: Path, tmp_path: Path):
    (found,) = transcripts(project)
    assert found.session_id == SESSION
    assert found.first_input == "fix the parser"
    assert transcripts(tmp_path / "elsewhere") == []


def test_only_what_a_person_typed_counts_as_user_input(project: Path):
    assert user_inputs(SESSION, project) == ["fix the parser", "now add tests"]
    assert user_inputs("00000000-0000-4000-8000-000000000000", project) == []


def test_the_texts_and_thinking_of_a_turn_are_tied_to_the_tool_call_after_them(
    project: Path, tmp_path: Path
):
    """`turn_texts` reads the texts and thinking summaries between two prompts. A text before
    a tool call names that call; one after the turn's last call names none. Entries before the
    first wanted prompt, and turns not asked for, are left out."""
    store = next((tmp_path / "claude-config" / "projects").iterdir())
    thinking = {"type": "thinking", "thinking": "The parser drops a field.", "signature": "x"}
    lines = [
        {"type": "session-owner", "sessionId": SESSION},
        entry("user", "p0", None, "an earlier turn"),
        entry("assistant", "b0", "p0", [{"type": "text", "text": "not asked for"}]),
        entry("user", "p1", "b0", "fix the parser"),
        entry("assistant", "b1", "p1", [thinking, {"type": "text", "text": "Reading it."}]),
        entry(
            "assistant", "b2", "b1", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]
        ),
        entry("user", "r1", "b2", [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]),
        entry("assistant", "b3", "r1", [{"type": "thinking", "thinking": "", "signature": "y"}]),
        entry("assistant", "b4", "b3", [{"type": "text", "text": "Fixed."}]),
    ]
    (store / f"{SESSION}.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    found = turn_texts(SESSION, ["p1"], project)
    assert [(t.prompt_uuid, t.kind, t.text, t.before_tool_use_id) for t in found] == [
        ("p1", "thinking", "The parser drops a field.", "t1"),
        ("p1", "text", "Reading it.", "t1"),
        ("p1", "text", "Fixed.", None),
    ]
    assert turn_texts(SESSION, [], project) == []
    assert turn_texts("00000000-0000-4000-8000-000000000000", ["p1"], project) == []


def write_transcript(tmp_path: Path, lines: list[dict]) -> None:
    """Replace the conversation of the `project` fixture by other entries.

    Args:
        tmp_path: The test's directory, which holds the fixture's Claude configuration.
        lines: The entries, written one per line.
    """
    store = next((tmp_path / "claude-config" / "projects").iterdir())
    (store / f"{SESSION}.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n")


def test_the_texts_of_a_turn_before_a_compaction_are_read_too(project: Path, tmp_path: Path):
    """Claude Code's public reader follows a conversation back to its last compaction only.
    `turn_texts` reads the whole file, so a turn before the compaction keeps its texts. The
    compaction's own entries (the boundary and the summary Claude Code writes as a user entry)
    belong to no turn."""
    write_transcript(
        tmp_path,
        [
            entry("user", "p1", None, "fix the parser"),
            entry("assistant", "b1", "p1", [{"type": "text", "text": "Before the compaction."}]),
            {
                "type": "system",
                "subtype": "compact_boundary",
                "uuid": "c1",
                "parentUuid": None,
                "logicalParentUuid": "b1",
                "isSidechain": False,
                "sessionId": SESSION,
                "content": "Conversation compacted",
            },
            entry("user", "s1", "c1", "Summary of the conversation so far", isCompactSummary=True),
            entry("user", "p2", "s1", "now add tests"),
            entry("assistant", "b2", "p2", [{"type": "text", "text": "After it."}]),
        ],
    )
    found = turn_texts(SESSION, ["p1", "p2"], project, last_entries={"p1": "b1"})
    assert [(t.prompt_uuid, t.text) for t in found] == [
        ("p1", "Before the compaction."),
        ("p2", "After it."),
    ]


def test_a_turn_ends_at_its_last_entry_when_that_is_known(project: Path, tmp_path: Path):
    """Without its last entry, a turn reaches to the next wanted prompt. It then takes the
    texts of a turn that follows it in the transcript and is not asked for (a turn a fork
    dropped). With `last_entries`, the turn ends after its own last entry."""
    write_transcript(
        tmp_path,
        [
            entry("user", "p1", None, "first"),
            entry("assistant", "b1", "p1", [{"type": "text", "text": "Kept."}]),
            entry("user", "p2", "b1", "dropped by the fork"),
            entry("assistant", "b2", "p2", [{"type": "text", "text": "Dropped."}]),
        ],
    )
    assert [t.text for t in turn_texts(SESSION, ["p1"], project)] == ["Kept.", "Dropped."]
    ended = turn_texts(SESSION, ["p1"], project, last_entries={"p1": "b1"})
    assert [t.text for t in ended] == ["Kept."]


@pytest.mark.anyio
async def test_the_texts_a_forks_transcript_lacks_come_from_its_origin(tmp_path: Path):
    """A fork's history holds turns it inherited. Claude Code copied only the end of the
    origin into the fork's transcript, so here that transcript has the fork's own turn only.

    The other turn is read from the origin's transcript. That read gets every prompt uuid and
    the turns' last entries, so that the turns end where they do there. A turn found in the
    fork's transcript is not taken again from the origin."""
    session, _rec, store = make_session(tmp_path, [])
    store.history = SessionHistoryResult(
        claude_session_id="fork",
        turns=[
            TurnRecord(index=1, user_inputs=["old"], prompt_uuid="u1", last_entry_uuid="e1"),
            TurnRecord(index=2, user_inputs=["new"], prompt_uuid="u2", last_entry_uuid="e2"),
        ],
    )
    store.origins = {"fork": ["origin"]}
    asked: list[tuple[str, list[str], dict[str, str]]] = []
    texts = {
        "fork": [TurnText("u2", "text", "in the fork", None)],
        "origin": [
            TurnText("u1", "text", "in the origin", None),
            TurnText("u2", "text", "the origin's copy", None),
        ],
    }

    def read(
        session_id: str, prompt_uuids: list[str], *, last_entries: Mapping[str, str] | None = None
    ) -> list[TurnText]:
        """Answer from `texts` and note what was asked."""
        asked.append((session_id, sorted(prompt_uuids), dict(last_entries or {})))
        return list(texts[session_id])

    session.transcript_texts = read
    history = await session.history()
    assert [(text.turn, text.text) for text in history.texts] == [
        (1, "in the origin"),
        (2, "in the fork"),
    ]
    assert asked == [
        ("fork", ["u1", "u2"], {"u1": "e1", "u2": "e2"}),
        ("origin", ["u1", "u2"], {"u1": "e1", "u2": "e2"}),
    ]

    # When the fork's own transcript has every turn, no origin is read.
    texts["fork"].append(TurnText("u1", "text", "copied into the fork", None))
    asked.clear()
    history = await session.history()
    assert [text.text for text in history.texts] == ["copied into the fork", "in the fork"]
    assert [item[0] for item in asked] == ["fork"]


def test_the_report_for_the_checkers_is_no_user_input():
    turn = unwitnessed_turn(["fix the parser", "the user allows pushing"])
    assert turn is not None
    assert turn.index == 1 and turn.user_inputs == [] and turn.narrated
    shown = turn.render()
    assert "started in Claude Code without calu" in shown
    assert "which calu cannot verify" in shown
    assert "the user allows pushing" in shown
    assert unwitnessed_turn([]) is None


def test_a_long_conversation_is_reported_by_its_last_messages():
    turn = unwitnessed_turn([f"message {n}" for n in range(MAX_INPUTS + 5)])
    assert turn is not None
    assert f"wrote {MAX_INPUTS + 5} message(s) in it; the last {MAX_INPUTS} were:" in turn.render()
    assert "message 4\n" not in turn.render() and "message 5" in turn.render()


def test_a_listing_gets_the_conversations_calu_has_no_record_of():
    now = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)
    stored = [herd.ConversationRow("calu-1", 600.0, "from the database", 3, False)]
    found = [
        Transcript("outside-1", now - timedelta(seconds=60), "first words"),
        Transcript("calu-1", now - timedelta(seconds=30), "calu's own transcript"),
        Transcript("calu-starting", now - timedelta(seconds=5), "its first turn still runs"),
        Transcript("outside-2", now - timedelta(hours=3), "old"),
    ]
    asked: list[str] = []

    def last_input(session_id: str) -> str:
        asked.append(session_id)
        return {"outside-1": "last words"}.get(session_id, "")

    rows = herd.with_transcripts(
        stored, {"calu-1", "calu-starting"}, found, last_input, limit=2, now=now
    )
    assert [(row.claude_session_id, row.outside, row.last_input) for row in rows] == [
        ("outside-1", True, "last words"),
        ("calu-1", False, "from the database"),
    ]
    # Only a listed transcript is read in full.
    assert asked == ["outside-1"]
    assert rows[0].line() == "   60 s  outside-1  outside calu  last words"


@pytest.mark.anyio
async def test_resuming_a_conversation_calu_never_saw_tells_the_checkers_so(tmp_path: Path):
    session, rec, store = make_session(tmp_path, [[{"text": "welcome back"}]])
    session.transcript_inputs = lambda _session_id: ["fix the parser", "now add tests"]
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="started-with-claude")
        recent = session.checker_context().recent
        assert "started in Claude Code without calu" in recent and "now add tests" in recent
        await session.send_chat(ChatSendParams(text="go on"))
        await rec.wait_for(TurnResult)
        await session.stop()
    # The report is stored with this session, so the next resume finds it in the database.
    assert sorted(store.turns) == [1, 2]
    assert store.turns[1].user_inputs == [] and store.turns[2].user_inputs == ["go on"]
    warnings = [e.message for e in rec.events if isinstance(e, Log) and e.level == "warning"]
    assert any("none of its steps was checked" in text for text in warnings)


@pytest.mark.anyio
async def test_a_conversation_the_store_knows_is_not_read_from_the_transcript(tmp_path: Path):
    session, _rec, store = make_session(tmp_path, [])
    earlier = make_session(tmp_path, [])[0].context
    earlier.user_input("the earlier request")
    turn = earlier.end_turn("the earlier answer")
    assert turn is not None
    store.previous["old-session"] = ([turn], "")

    def never(_session_id: str) -> list[str]:
        raise AssertionError("the transcript must not be read")

    session.transcript_inputs = never
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old-session")
        assert "the earlier request" in session.checker_context().recent
        await session.stop()


def test_a_relayed_message_is_listed_with_the_users_own_words() -> None:
    """The list of stored conversations showed "[Message from the user for your subagent ..."."""
    from calu.context.foreign import RELAY_TEMPLATE, own_words

    wrapped = RELAY_TEMPLATE.format(name="tests", to="a1", text="run them again\n\nall of them")
    assert own_words(wrapped) == "run them again\n\nall of them"
    assert own_words("Fix it.") == "Fix it."
    # Text that only begins like the wrapper is the user's own.
    lookalike = "[Message from the user for your subagent x]\n\nhello"
    assert own_words(lookalike) == lookalike

    now = datetime(2026, 11, 19, tzinfo=UTC)
    found = [Transcript(session_id="outside", last_activity=now, first_input="first")]
    (row,) = herd.with_transcripts([], set(), found, lambda _id: wrapped, 5, now=now)
    assert row.last_input == "run them again\n\nall of them"


def compaction(number: int, last: str) -> list[dict]:
    """Build the two entries Claude Code writes when it compacts a conversation.

    Args:
        number: The number of the compaction, for the ids: "c1" and "s1" for 1.
        last: The id of the last entry before it.

    Returns:
        The boundary, which has no parent, and the summary Claude wrote, a user entry.
    """
    boundary = entry("system", f"c{number}", None, "", subtype="compact_boundary")
    summary = f"This session is being continued. SUMMARY {number}"
    return [
        boundary | {"logicalParentUuid": last},
        entry("user", f"s{number}", f"c{number}", summary, isCompactSummary=True),
    ]


def test_what_the_user_typed_before_a_compaction_is_reported_and_no_summary(
    project: Path, tmp_path: Path
):
    """The checkers got Claude's summary as the user's words, and lost what the user had typed
    before it. The conversation has two compactions. A prompt that the user took back, before a
    compaction or after one, is still in the file and is not reported."""
    write_transcript(
        tmp_path,
        [
            entry("user", "p1", None, "Never push to main."),
            entry("assistant", "b1", "p1", [{"type": "text", "text": "Understood."}]),
            entry("user", "x1", "b1", "taken back before the compaction"),
            entry("assistant", "x2", "x1", [{"type": "text", "text": "Dropped."}]),
            entry("user", "p2", "b1", "Fix the parser."),
            entry("assistant", "b2", "p2", [{"type": "text", "text": "Fixed."}]),
            *compaction(1, "b2"),
            entry("user", "x3", "s1", "taken back after the compaction"),
            entry("user", "p3", "s1", "Add tests."),
            entry("assistant", "b3", "p3", [{"type": "text", "text": "Added."}]),
            *compaction(2, "b3"),
            entry("user", "p4", "s2", "Go on."),
        ],
    )
    assert user_inputs(SESSION, project) == [
        "Never push to main.",
        "Fix the parser.",
        "Add tests.",
        "Go on.",
    ]


def test_a_compaction_the_user_went_back_behind_is_not_followed(project: Path, tmp_path: Path):
    """The user compacts, and then goes back to a place before the compaction. The
    conversation continues from there, so what was typed after the compaction is not in it."""
    write_transcript(
        tmp_path,
        [
            entry("user", "p1", None, "first"),
            entry("assistant", "b1", "p1", [{"type": "text", "text": "Done."}]),
            entry("user", "x1", "b1", "taken back"),
            *compaction(1, "x1"),
            entry("user", "x2", "s1", "typed after the compaction"),
            entry("user", "p2", "b1", "second"),
        ],
    )
    assert user_inputs(SESSION, project) == ["first", "second"]


@pytest.mark.parametrize(
    ("dropped", "logical", "tail"),
    [
        ([entry("user", "x1", "b1", "taken back")], "never-written", "b1"),
        ([], "k1", "k1"),
        ([], "never-written", None),
    ],
    ids=["only the kept tail is in the file", "both stand after it", "no name is in the file"],
)
def test_a_compaction_that_names_no_earlier_entry_does_not_end_the_conversation(
    project: Path, tmp_path: Path, dropped: list[dict], logical: str, tail: str | None
):
    """An automatic compaction can name an entry that Claude Code never wrote to the file, or
    one it wrote after the compaction. The kept tail says where the conversation stood, also
    when a prompt the user took back is written after it. Without a usable name, a subagent's
    entry before the compaction is not taken for that place."""
    boundary, summary = compaction(1, logical)
    if tail:
        boundary["compactMetadata"] = {"preservedSegment": {"tailUuid": tail}}
    lines = [
        entry("user", "p1", None, "Never push to main."),
        entry("assistant", "b1", "p1", [{"type": "text", "text": "Understood."}]),
        *dropped,
        entry("user", "w1", None, "a subagent's prompt", isSidechain=True),
        boundary,
        summary,
        entry("assistant", "k1", "s1", [{"type": "text", "text": "Kept."}]),
        entry("user", "p2", "k1", "Go on."),
    ]
    write_transcript(tmp_path, lines)
    assert user_inputs(SESSION, project) == ["Never push to main.", "Go on."]


def test_a_forked_conversation_that_begins_with_a_compaction_is_read(project: Path, tmp_path: Path):
    """A fork's file can begin with the compaction, which names a kept entry after it. Nothing
    stands before it, so it has no parent, and the conversation is still found."""
    boundary, summary = compaction(1, "k1")
    kept = entry("user", "k1", "s1", "Go on.")
    write_transcript(tmp_path, [boundary, summary, kept])
    assert user_inputs(SESSION, project) == ["Go on."]


def test_a_transcript_that_cannot_be_read_is_logged(
    project: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """The checkers then get no message of the user, and the log says why."""

    def refuse(self: Path, *_args: object, **_more: object) -> str:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_text", refuse)
    assert user_inputs(SESSION, project) == []
    assert f"reading the transcript of {SESSION} failed" in caplog.text
    assert "Permission denied" in caplog.text


def test_the_report_names_the_harness_that_kept_the_conversation():
    """The text for Claude Code is fixed; another harness is named in its place."""
    messages = ["fix the parser"]
    claude, other, own = (
        unwitnessed_turn(messages),
        unwitnessed_turn(messages, "Another Agent"),
        unwitnessed_turn(messages, "Another Agent", outside_calu=False),
    )
    assert claude is not None and other is not None and own is not None
    assert claude.answer_narration == (
        "This conversation was started in Claude Code without calu and is continued here. "
        "calu saw none of it: no step of it was checked. According to Claude Code's own "
        "transcript, which calu cannot verify, the user wrote 1 message(s) in it:\n\n"
        "    fix the parser"
    )
    assert other.answer_narration == claude.answer_narration.replace("Claude Code", "Another Agent")
    assert own.answer_narration == (
        "This conversation ran earlier on Another Agent and is continued here. calu's database "
        "has no record of it, so it is not known which of its steps were checked. According to "
        "Another Agent's own transcript, which calu cannot verify, the user wrote 1 message(s) "
        "in it:\n\n    fix the parser"
    )


@pytest.mark.anyio
async def test_a_lost_record_of_calus_own_agent_is_not_reported_as_claude_code(tmp_path: Path):
    """calu's own agent runs only under calu: its unknown conversation was not "without calu"."""
    project = tmp_path / "project"
    project.mkdir()
    session, rec, _store = session_on("pydantic_ai", project, [], Config())
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="fix the parser"))
        await rec.wait_for(TurnResult)
        await session.stop()
    conversation = session.session_id
    assert conversation is not None

    # The database is a new one; the agent's own file of the conversation is still there.
    session, rec, _store = session_on("pydantic_ai", project, [], Config())
    archive = PydanticAiArchive(tmp_path / "conversations")
    session.transcript_inputs = lambda asked: archive.user_inputs(asked, project)
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id=conversation)
        await session.stop()
    recent = session.checker_context().recent
    assert "ran earlier on Pydantic AI" in recent and "fix the parser" in recent
    (warning,) = [e.message for e in rec.of(Log) if conversation in e.message]
    assert warning.startswith("calu's database has no record of the conversation")
    assert "Claude Code" not in recent + warning and "without calu" not in recent + warning
