"""The herd requests of `calu ide` (`ide.herd.*`, `calu.ide.herdview`) against the test database.

The tests write sessions, escalations and turns with the session store, as a running session
does, and read and decide them through the bridge, as the phone client does. They touch the
test database, `tmp_path`, and an empty directory in the system's temporary directory that
stands for `XDG_RUNTIME_DIR` (removed after each test).
"""

import tempfile
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest

from calu.context.turns import TurnRecord
from calu.credentials import CredentialStore
from calu.db import Db
from calu.store import DatabaseSessionStore, SessionIdentity
from tests.db.test_run import prepare
from tests.db.test_serve import owner_db
from tests.unit.ide_helpers import Editor, Failed, bridged

pytestmark = [pytest.mark.db, pytest.mark.anyio]


@pytest.fixture(autouse=True)
def own_runtime_directory(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the token-free sockets at an empty directory (see tests/unit/test_ide_bridge.py)."""
    with tempfile.TemporaryDirectory(prefix="calu-ide-") as directory:
        monkeypatch.setenv("XDG_RUNTIME_DIR", directory)
        yield Path(directory)


COMMAND = {
    "kind": "command",
    "rendered": "$ git push origin main",
    "tool_name": "Bash",
    "tool_input": {"command": "git push origin main"},
}
"""The stored context of an escalated command."""

QUESTION = {
    "kind": "question",
    "rendered": "calu has no description of this tool.",
    "tool_name": "AskUserQuestion",
    "subject": "Tabs or spaces?",
    "tool_input": {
        "questions": [
            {
                "question": "Tabs or spaces?",
                "header": "Style",
                "options": [{"label": "Tabs", "description": "wide"}, {"label": "Spaces"}],
                "multiSelect": True,
            }
        ]
    },
}
"""The stored context of a question of Claude."""


async def running_session(
    db: Db, directory: str, question: str = "", context: dict = COMMAND
) -> tuple[str, int]:
    """Store a session that runs, with one open escalation if a question is given.

    Args:
        db: The owner's connection.
        directory: The session's directory.
        question: The escalation's reason; "" for none.
        context: The escalation's stored context.

    Returns:
        (the session's id, the escalation's id or 0).
    """
    recorder = DatabaseSessionStore(db)
    identity = SessionIdentity(hostname="buildbox", os_user="u", directory=directory, pid=7)
    session_id = await recorder.start(identity)
    await recorder.set_state("running")
    escalation = 0
    if question:
        escalation = await recorder.open_escalation(question, context)
    return session_id, escalation


def changes(editor: Editor) -> list[dict]:
    """Return the `ide.herd.changed` notifications an editor got, in order.

    Args:
        editor: The editor.
    """
    return [params for name, params in editor.notifications if name == "ide.herd.changed"]


async def test_the_open_escalations_are_listed_decided_and_gone(
    db_url: str, tmp_path: Path, store: CredentialStore
):
    """The client sees the open escalation of a running session with its step and reason,
    allows it with a note, and it is recorded and no longer listed. A second decision of
    the same escalation reports that it was not open."""
    store.save("user", await prepare(db_url, tmp_path), None)
    async with owner_db(db_url) as db:
        session_id, escalation = await running_session(db, "/w/app", "a push to main")
        async with bridged(tmp_path, store) as editor:
            hello = await editor.request("ide.initialize", {"client": "test"})
            assert "herd" in hello["capabilities"]
            (entry,) = (await editor.request("ide.herd.waiting"))["escalations"]
            assert entry["id"] == escalation and entry["session_id"] == session_id
            assert entry["where"] == "buildbox:/w/app"
            assert entry["about"] == "git push origin main"
            assert entry["reason"] == "a push to main"
            assert entry["rendered"] == "$ git push origin main"
            assert entry["unanswerable"] is False
            done = await editor.request(
                "ide.herd.resolve", {"id": escalation, "decision": "allow", "note": "go on"}
            )
            assert done == {"resolved": True}
            row = await db.one("SELECT state, note FROM escalations WHERE id = %s", (escalation,))
            assert row is not None and tuple(row) == ("allowed", "go on")
            assert (await editor.request("ide.herd.waiting"))["escalations"] == []
            again = await editor.request("ide.herd.resolve", {"id": escalation, "decision": "deny"})
            assert again == {"resolved": False}


async def test_a_question_is_listed_with_its_options_and_answered(
    db_url: str, tmp_path: Path, store: CredentialStore
):
    """Among a command that waits and questions of two harnesses, the questions carry what was
    asked, each read with the names of its own harness, and the command carries none. The
    answer is recorded as one, and the answered question is listed no more."""
    antigravity = QUESTION | {
        "harness": "antigravity",
        "tool_name": "ask_question",
        "tool_input": {"questions": [{"question": "Which port?", "options": ["80", "443"]}]},
    }
    # A tool that only has such an input is no question of the agent.
    confounder = QUESTION | {"kind": "other", "tool_name": "mcp__forms__ask"}
    store.save("user", await prepare(db_url, tmp_path), None)
    async with owner_db(db_url) as db:
        _, command = await running_session(db, "/w/app", "a push to main")
        _, asked = await running_session(db, "/w/lib", "Claude asks", QUESTION)
        _, other = await running_session(db, "/w/agy", "Antigravity asks", antigravity)
        _, form = await running_session(db, "/w/form", "unknown tool", confounder)
        async with bridged(tmp_path, store) as editor:
            rows = (await editor.request("ide.herd.waiting"))["escalations"]
            entries = {row["id"]: row for row in rows}
            assert entries[command]["questions"] == entries[form]["questions"] == []
            assert entries[asked]["about"] == "Tabs or spaces?"
            assert entries[asked]["questions"] == [
                {
                    "question": "Tabs or spaces?",
                    "header": "Style",
                    "options": [
                        {"label": "Tabs", "description": "wide"},
                        {"label": "Spaces", "description": ""},
                    ],
                    "multiSelect": True,
                }
            ]
            (port,) = entries[other]["questions"]
            assert port["question"] == "Which port?"
            assert [option["label"] for option in port["options"]] == ["80", "443"]
            done = await editor.request(
                "ide.herd.resolve", {"id": asked, "decision": "answer", "note": "Tabs"}
            )
            assert done == {"resolved": True}
            row = await db.one("SELECT state, note FROM escalations WHERE id = %s", (asked,))
            assert row is not None and tuple(row) == ("answered", "Tabs")
            left = (await editor.request("ide.herd.waiting"))["escalations"]
            assert [entry["id"] for entry in left] == [command, other, form]


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"id": "7", "decision": "allow"},
        {"id": True, "decision": "allow"},
        {"id": 7},
        {"id": 7, "decision": "approve"},
        {"id": 7, "decision": "deny", "note": 5},
    ],
)
async def test_a_malformed_decision_is_refused(
    db_url: str, tmp_path: Path, store: CredentialStore, params: dict
):
    """Bad params are `INVALID_PARAMS`; nothing is decided."""
    store.save("user", await prepare(db_url, tmp_path), None)
    async with bridged(tmp_path, store) as editor:
        with pytest.raises(Failed) as refused:
            await editor.request("ide.herd.resolve", params)
        assert refused.value.code == -32602


async def test_the_sessions_of_every_host_and_the_ended_ones_on_request(
    db_url: str, tmp_path: Path, store: CredentialStore
):
    """A running session is listed with its place, state and open escalations. An ended one
    is listed only with `all`."""
    store.save("user", await prepare(db_url, tmp_path), None)
    async with owner_db(db_url) as db:
        running, _ = await running_session(db, "/w/app", "why")
        ended, _ = await running_session(db, "/w/old")
        await db.execute(
            "UPDATE sessions SET ended_at = now(), state = 'stopped' WHERE id = %s::uuid", (ended,)
        )
        async with bridged(tmp_path, store) as editor:
            (row,) = (await editor.request("ide.herd.sessions"))["sessions"]
            assert (row["id"], row["where"], row["state"]) == (
                running,
                "buildbox:/w/app",
                "running",
            )
            assert row["open_escalations"] == 1 and row["ended_at"] is None
            assert row["stale"] is False
            both = (await editor.request("ide.herd.sessions", {"all": True}))["sessions"]
            assert {entry["id"] for entry in both} == {running, ended}
            assert next(e for e in both if e["id"] == ended)["ended_at"]


async def test_the_history_of_a_session_is_its_turns_as_markdown(
    db_url: str, tmp_path: Path, store: CredentialStore
):
    """The turns come oldest first, as the checkers read them; `limit` keeps the newest, and
    `total` counts all. An id that is no session id is refused."""
    store.save("user", await prepare(db_url, tmp_path), None)
    async with owner_db(db_url) as db:
        recorder = DatabaseSessionStore(db)
        identity = SessionIdentity(hostname="buildbox", os_user="u", directory="/w/app", pid=7)
        session_id = await recorder.start(identity)
        await recorder.set_claude_session("11111111-1111-4111-8111-111111111111")
        for index, (asked, answered) in enumerate(
            [("add a test", "Added it."), ("run it", "It passes.")], start=1
        ):
            await recorder.save_turn(TurnRecord(index=index, user_inputs=[asked], answer=answered))
        async with bridged(tmp_path, store) as editor:
            history = await editor.request("ide.herd.history", {"session_id": session_id})
            assert history["total"] == 2
            assert [turn["index"] for turn in history["turns"]] == [1, 2]
            first, second = (turn["markdown"] for turn in history["turns"])
            assert "## Turn 1" in first and "add a test" in first and "Added it." in first
            assert "run it" in second and "It passes." in second
            newest = await editor.request(
                "ide.herd.history", {"session_id": session_id, "limit": 1}
            )
            assert [turn["index"] for turn in newest["turns"]] == [2] and newest["total"] == 2
            for bad in ({"session_id": "nope"}, {"session_id": session_id, "limit": 0}, {}):
                with pytest.raises(Failed) as refused:
                    await editor.request("ide.herd.history", bad)
                assert refused.value.code == -32602


async def test_the_watch_tells_what_is_open_and_each_change(
    db_url: str, tmp_path: Path, store: CredentialStore, monkeypatch: pytest.MonkeyPatch
):
    """After `ide.herd.watch` the client is told the open escalations once, then again when
    one opens and when one is decided, with the new ids. After `ide.herd.unwatch` nothing
    more comes."""
    monkeypatch.setattr("calu.ide.herdview.WATCH_S", 0.1)
    store.save("user", await prepare(db_url, tmp_path), None)

    async def told(editor: Editor, count: int) -> dict:
        """Wait for the `count`th change notification and return it.

        Args:
            editor: The editor.
            count: Which notification, from 1.
        """
        with anyio.fail_after(20):
            while len(changes(editor)) < count:
                await anyio.sleep(0.05)
        return changes(editor)[count - 1]

    async with owner_db(db_url) as db:
        _, first = await running_session(db, "/w/app", "one")
        async with bridged(tmp_path, store) as editor:
            assert await editor.request("ide.herd.watch") == {}
            start = await told(editor, 1)
            assert [e["id"] for e in start["waiting"]] == [first] and start["new"] == [first]
            assert start["waiting"][0]["rendered"] == ""
            _, second = await running_session(db, "/w/lib", "two")
            opened = await told(editor, 2)
            assert [e["id"] for e in opened["waiting"]] == [first, second]
            assert opened["new"] == [second]
            await editor.request("ide.herd.resolve", {"id": first, "decision": "deny"})
            decided = await told(editor, 3)
            assert [e["id"] for e in decided["waiting"]] == [second] and decided["new"] == []
            assert await editor.request("ide.herd.unwatch") == {}
            await running_session(db, "/w/more", "three")
            await anyio.sleep(0.5)
            assert len(changes(editor)) == 3
