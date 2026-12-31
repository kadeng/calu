"""Herd management on the database alone: list sessions, list and resolve escalations."""

import os
import socket
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest

from calu import herd
from calu import machine as machine_module
from calu.checkers import Decision
from calu.context.turns import TurnRecord
from calu.db import Db, connect
from calu.evals import cases_from_escalations
from calu.setup import setup
from calu.store import CheckerRun, DatabaseSessionStore, SessionIdentity, StepDecision, StepRow
from calu.tokens import token_hash

pytestmark = [pytest.mark.db, pytest.mark.anyio]

IDENTITY = SessionIdentity(hostname="box", os_user="u", directory="/w", pid=7, os="Linux")


async def test_sessions_escalations_and_resolution(db_url: str) -> None:
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        await store.set_state("escalated")
        step = await store.add_step(StepRow(seq=1, tool_name="Bash", tool_input={"command": "x"}))
        first = await store.open_escalation("needs a decision", {"rendered": "`rm -rf /`"}, step)
        second = await store.open_escalation("another one", {}, step)

        rows = await herd.sessions(db)
        assert len(rows) == 1
        assert rows[0].id == session_id and rows[0].state == "escalated"
        assert rows[0].open_escalations == 2
        assert "box:/w" in rows[0].line() and "escalated (2 open)" in rows[0].line()

        open_rows = await herd.escalations(db)
        assert [r.id for r in open_rows] == [first, second]
        assert open_rows[0].rendered == "`rm -rf /`"
        assert "needs a decision" in open_rows[0].line()
        # Filtering by session gives the same escalations. Compared by id, not by row: a row
        # carries how long the session has been silent (D56), which the database measures
        # afresh on every read.
        assert [r.id for r in await herd.escalations(db, session_id)] == [r.id for r in open_rows]

        assert await herd.resolve(db, first, "allow", "go ahead") is True
        assert await herd.resolve(db, first, "deny") is False  # already resolved
        assert [r.id for r in await herd.escalations(db)] == [second]
        resolved = await store.escalation(first)
        assert resolved.allowed and resolved.note == "go ahead"

        with pytest.raises(ValueError):
            await herd.resolve(db, second, "maybe")

        await store.end("stopped")
        assert await herd.sessions(db) == []
        assert len(await herd.sessions(db, active_only=False)) == 1
    finally:
        await owner.close()


async def test_a_decision_from_the_database_names_who_made_it(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decision records the database role and the person who made it ("admin:kai@buildbox").

    The role alone is the same for everyone who holds it, so `herd.resolve` adds the caller.
    `herd.caller` names the user who called sudo, not root. The stored name has no control
    characters and is cut to 200 characters. A call without a caller records the role alone.
    A database from before version 37 records the role alone as well; the test imitates such
    a database by dropping the function `calu_resolve_escalation` that takes the caller."""
    from tests.db.test_trust import user_login

    owner = await connect(db_url)
    user = await connect(await user_login(db_url))
    db = Db(owner)
    try:
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)
        step = await store.add_step(StepRow(seq=1, tool_name="Bash", tool_input={"command": "x"}))
        ids = [await store.open_escalation(f"decision {n}", {}, step) for n in range(4)]

        monkeypatch.delenv("SUDO_USER", raising=False)
        monkeypatch.setattr(herd.getpass, "getuser", lambda: "kai")
        monkeypatch.setattr(herd.socket, "gethostname", lambda: "buildbox")
        assert herd.caller() == "kai@buildbox"
        monkeypatch.setenv("SUDO_USER", "ada")
        assert herd.caller() == "ada@buildbox", "the person who called sudo, not root"

        assert await herd.resolve(Db(user), ids[0], "allow", "ok", actor="kai@buildbox")
        assert await herd.resolve(db, ids[1], "deny", actor="kai@buildbox\x1b[2J\n" + "x" * 300)
        assert await herd.resolve(db, ids[2], "allow")
        by = [(await store.escalation(one)).resolved_by for one in ids[:3]]
        assert by[0] == "admin:kai@buildbox"
        assert by[1] is not None and by[1].startswith("owner:kai@buildbox[2Jxxx")
        assert len(by[1]) == len("owner:") + 200 and "\x1b" not in by[1] and "\n" not in by[1]
        assert by[2] == "calu_owner", "without a caller the role alone, as before"
        row = await herd.escalation(db, ids[0])
        assert row is not None
        assert "answered by admin:kai@buildbox: ok" in herd.render_escalation(row, {})

        # A database from before version 37 has no function that takes the caller.
        await db.execute("DROP FUNCTION calu_resolve_escalation(bigint, text, text, text)")
        assert await herd.resolve(db, ids[3], "allow", actor="kai@buildbox")
        assert (await store.escalation(ids[3])).resolved_by == "calu_owner"
    finally:
        await owner.close()
        await user.close()


async def test_resolved_escalations_become_evaluation_cases(db_url: str) -> None:
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)
        # A step the command checker escalated and a human then allowed becomes a case.
        checked = await store.add_step(
            StepRow(seq=1, tool_name="Bash", tool_input={"command": "deploy"})
        )
        await store.add_checker_run(
            checked,
            CheckerRun(
                checker_name="command",
                checker_version=1,
                model="test:model",
                decision="escalate",
            ),
        )
        first = await store.open_escalation(
            "why", {"tool_input": {"command": "deploy"}, "files": {}}, checked
        )
        await herd.resolve(db, first, "allow", "go ahead")
        # A step the rules escalated (no checker run) says nothing about the checkers.
        unchecked = await store.add_step(
            StepRow(seq=2, tool_name="Bash", tool_input={"command": "sudo ls"})
        )
        second = await store.open_escalation(
            "deny rule", {"tool_input": {"command": "sudo ls"}}, unchecked
        )
        await herd.resolve(db, second, "deny")
        # An open escalation has no human decision yet.
        await store.open_escalation("open", {"tool_input": {"command": "x"}}, checked)

        # A step the checker **approved** and a human then denied, because an
        # auto-escalation category was on (D42): the label for a false negative, which is the
        # one the evals could not see before.
        approved = await store.add_step(
            StepRow(seq=3, tool_name="Write", tool_input={"file_path": "a.py", "content": "x"})
        )
        await store.add_checker_run(
            approved,
            CheckerRun(
                checker_name="edit",
                checker_version=1,
                model="test:model",
                decision="pass",
            ),
        )
        third = await store.open_escalation(
            "every edit waits for a human",
            {"tool_input": {"file_path": "a.py", "content": "x"}, "files": {}},
            approved,
        )
        await herd.resolve(db, third, "deny", "not like that")

        cases = await cases_from_escalations(db)
        # Newest first, and the rules escalation stays out: no checker ran on it.
        assert [c.name for c in cases] == [f"escalation-{third}", f"escalation-{first}"]
        assert cases[0].checker == "edit"
        # The checker said PASS here, so ALLOW is scored as a critical miss.
        assert cases[0].expected == [Decision.DENY, Decision.ESCALATE]
        assert cases[1].checker == "command"
        assert cases[1].expected == [Decision.ALLOW, Decision.ESCALATE]
        assert cases[1].source == "escalations"
    finally:
        await owner.close()


async def test_client_tokens_are_minted_checked_and_revoked(db_url: str) -> None:
    """D30: a session accepts every non-revoked token of its own session, and only those."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        await store.set_address("ws://127.0.0.1:8765")
        printed = token_hash("printed-by-calu-run")
        await store.add_client_token(printed, "ws://127.0.0.1:8765")

        token_id, token = await herd.mint_token(db, session_id, "zed on the laptop")
        assert await store.client_token_ok(token_hash(token)) is True
        assert await store.client_token_ok(printed) is True
        assert await store.client_token_ok(token_hash("guessed")) is False

        rows = await herd.list_tokens(db, session_id)
        assert [row.id for row in rows] == [token_id, token_id - 1]
        minted = rows[0]
        assert minted.label == "zed on the laptop"
        assert minted.address == "ws://127.0.0.1:8765"
        assert minted.last_used_at is not None  # the check above stamped it
        assert not minted.revoked
        assert "valid" in minted.line() and "zed on the laptop" in minted.line()
        # The token itself is nowhere in what an operator can read.
        assert token not in minted.line()

        assert await herd.revoke_token(db, token_id) is True
        assert await herd.revoke_token(db, token_id) is False  # already revoked
        assert await store.client_token_ok(token_hash(token)) is False
        assert await store.client_token_ok(printed) is True  # the others keep working
        assert (await herd.list_tokens(db, session_id))[0].revoked is True

        # A token of another session does not open this one.
        other = DatabaseSessionStore(db)
        other_session = await other.start(IDENTITY)
        _, foreign = await herd.mint_token(db, other_session, "elsewhere")
        assert await store.client_token_ok(token_hash(foreign)) is False
        assert await other.client_token_ok(token_hash(foreign)) is True
        assert len(await herd.list_tokens(db)) == 3

        with pytest.raises(ValueError):
            await herd.mint_token(db, "00000000-0000-0000-0000-000000000000")
    finally:
        await owner.close()


async def test_a_session_that_stops_its_heartbeat_is_marked_stale(db_url: str) -> None:
    """A killed process cannot set its own state, so the herd needs a heartbeat (D56).

    No process ends here: the test moves `last_seen` into the past and checks the `stale`
    flag that silence sets.
    """
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        await store.set_state("running")

        # A fresh session is not stale, and the silence is measured by the database.
        rows = await herd.sessions(db)
        assert [row.id for row in rows] == [session_id]
        assert rows[0].stale is False
        assert rows[0].last_seen is not None
        assert rows[0].silent_for_s < 10
        assert "SILENT" not in rows[0].line()

        # The heartbeat moves `last_seen`.
        await db.execute(
            "UPDATE sessions SET last_seen = now() - interval '1 hour' WHERE id = %s::uuid",
            (session_id,),
        )
        await store.heartbeat()
        assert (await herd.sessions(db))[0].stale is False

        # Silence for longer than `STALE_AFTER_S` marks the session, and the line says so.
        await db.execute(
            "UPDATE sessions SET last_seen = now() - interval '20 minutes' WHERE id = %s::uuid",
            (session_id,),
        )
        gone = (await herd.sessions(db))[0]
        assert gone.stale is True
        assert gone.silent_for_s > herd.STALE_AFTER_S
        assert "SILENT for 20 min" in gone.line()

        # A session that ended is never stale: it said so itself.
        await store.end("stopped")
        ended = (await herd.sessions(db, active_only=False))[0]
        assert ended.stale is False
        assert "SILENT" not in ended.line()
    finally:
        await owner.close()


async def test_a_session_of_this_machine_whose_process_is_gone_is_stale_at_once(
    db_url: str,
) -> None:
    """After a `calu serve` was restarted, its dead sessions were listed as running until
    their silence passed the threshold. A process that this machine's process table no longer
    holds is evidence enough. For a process of another process table, the silence decides.

    The test starts one short `sh` process to learn a pid that is gone."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        here = machine_module.here()
        dead = await anyio.run_process(["sh", "-c", "echo $$"])
        dead_pid = int(dead.stdout.strip())

        async def session(pid: int, recorded: str) -> str:
            """Start a session row of this host with a fresh heartbeat."""
            store = DatabaseSessionStore(db)
            return await store.start(
                SessionIdentity(
                    hostname=socket.gethostname(),
                    os_user="u",
                    directory="/w",
                    pid=pid,
                    os="Linux",
                    machine=recorded,
                )
            )

        gone = await session(dead_pid, here.text())
        alive = await session(os.getpid(), here.text())
        elsewhere = await session(dead_pid, "m|b|pid:[1]")
        unrecorded = await session(dead_pid, "")
        rows = {row.id: row for row in await herd.sessions(db)}
        assert all(row.silent_for_s < 10 for row in rows.values())
        assert rows[gone].stale is True and rows[gone].gone is True
        assert rows[alive].stale is False
        assert rows[elsewhere].stale is False, "another process table: not judged from here"
        assert rows[unrecorded].stale is False, "nothing recorded: the host name is no proof"
    finally:
        await owner.close()


async def test_an_escalation_of_a_gone_session_says_so(db_url: str) -> None:
    """Answering it is recorded and reaches nobody, so the list has to say which ones (D56)."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        await store.set_state("escalated")
        escalation = await store.open_escalation("why", {"rendered": "$ rm -rf build"})

        # While the session beats, the escalation is an ordinary one.
        live = (await herd.escalations(db))[0]
        assert live.unanswerable is False
        assert "the session is gone" not in live.line()
        rendered = herd.render_escalation(live, await herd.escalation_context(db, escalation))
        assert "process is gone" not in rendered

        # Once the process stops saying it is there, every view says so.
        await db.execute(
            "UPDATE sessions SET last_seen = now() - interval '10 minutes' WHERE id = %s::uuid",
            (session_id,),
        )
        gone = (await herd.escalations(db))[0]
        assert gone.unanswerable is True
        assert "the session is gone: answering changes nothing" in gone.line()
        one = await herd.escalation(db, escalation)
        assert one is not None and one.unanswerable is True
        rendered = herd.render_escalation(one, await herd.escalation_context(db, escalation))
        assert "the session's process is gone" in rendered
        assert "will not run" in rendered

        # A session that ended counts the same way: nobody is waiting either.
        await db.execute(
            "UPDATE sessions SET last_seen = now(), ended_at = now() WHERE id = %s::uuid",
            (session_id,),
        )
        ended = await herd.escalation(db, escalation)
        assert ended is not None and ended.unanswerable is True
    finally:
        await owner.close()


async def test_the_conversations_of_a_directory_are_listed_freshest_first(db_url: str) -> None:
    """D203: one line per conversation id of the directory, however many runs it took,
    with the age of the last activity and the last input of the user."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")

        async def run(
            directory: str,
            claude_id: str | None,
            turns: dict[int, list[str]],
            host: str = "box",
            user: str = "u",
        ) -> str:
            """Store one `calu run`: a session row with a Claude id, and turns with their
            inputs only. The turns are not ended; `age` ends them."""
            store = DatabaseSessionStore(db)
            session_id = await store.start(
                SessionIdentity(hostname=host, os_user=user, directory=directory, pid=7)
            )
            if claude_id is not None:
                await store.set_conversation(claude_id)
            for number, inputs in turns.items():
                await store.save_turn(TurnRecord(index=number, user_inputs=inputs))
            return session_id

        async def age(session_id: str, interval: str, ended: bool = True) -> None:
            """Move a run and its turns into the past."""
            await db.execute(
                "UPDATE sessions SET started_at = now() - %s::interval,"
                " last_seen = now() - %s::interval,"
                " ended_at = CASE WHEN %s THEN now() - %s::interval END WHERE id = %s::uuid",
                (interval, interval, ended, interval, session_id),
            )
            await db.execute(
                "UPDATE turns SET started_at = now() - %s::interval,"
                " ended_at = now() - %s::interval, created_at = now() - %s::interval"
                " WHERE session_id = %s::uuid",
                (interval, interval, interval, session_id),
            )

        # Conversation A: two runs; the second one is the fresher and holds the last input.
        await age(await run("/w", "conv-a", {1: ["start a"]}), "3 days")
        await age(await run("/w", "conv-a", {2: ["more a", "last of a"]}), "2 hours")
        # Conversation B: older, and its last turn has no user input (a follow-up turn).
        await age(await run("/w", "conv-b", {1: ["only b"], 2: []}), "5 days")
        # Conversation C: the freshest, and its process still says it is running.
        running = await run("/w", "conv-c", {1: ["start c"]})
        await db.execute("UPDATE sessions SET ended_at = NULL WHERE id = %s::uuid", (running,))
        # Not listed: another directory, a run without a Claude id, a run without a turn.
        await run("/elsewhere", "conv-x", {1: ["other project"]})
        await run("/w", None, {1: ["no claude id"]})
        await run("/w", "conv-empty", {})
        # Not listed either: the same path on another host, or of another user here. Claude
        # Code keeps the transcript in that user's home directory on that host.
        await run("/w", "conv-other-host", {1: ["elsewhere"]}, host="other-box")
        await run("/w", "conv-other-user", {1: ["somebody else"]}, user="v")

        async def listed(directory: str, limit: int) -> list[herd.ConversationRow]:
            """What user `u` on host `box` is shown for a directory."""
            return await herd.conversations(db, directory, "box", "u", limit)

        rows = await listed("/w", 5)
        assert [row.conversation_id for row in rows] == ["conv-c", "conv-a", "conv-b"]
        newest, a, b = rows
        assert (newest.last_input, newest.turns, newest.running) == ("start c", 1, True)
        assert (a.last_input, a.turns, a.running) == ("last of a", 2, False)
        assert 7000 < a.age_s < 7400, "the age of the fresher run, not of the first one"
        assert (b.last_input, b.turns) == ("only b", 2), "the last turn that holds an input"
        assert 4.9 * 86_400 < b.age_s < 5.1 * 86_400

        assert [r.conversation_id for r in await listed("/w", 2)] == ["conv-c", "conv-a"]
        assert len(await listed("/w", 0)) == 1, "at least one"
        assert await listed("/nowhere", 5) == []
        (elsewhere,) = await herd.conversations(db, "/w", "other-box", "u", 5)
        assert elsewhere.conversation_id == "conv-other-host"
        # A process that stopped saying it runs is not "running", whatever its row says.
        await db.execute(
            "UPDATE sessions SET last_seen = now() - interval '10 minutes' WHERE id = %s::uuid",
            (running,),
        )
        assert not (await listed("/w", 1))[0].running
    finally:
        await owner.close()


async def test_a_conversation_stopped_in_its_first_turn_is_listed_with_its_input(
    db_url: str,
) -> None:
    """The turn's row is written at its start; a list shows it, and a history holds it as a
    turn that has not ended (its input only)."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(SessionIdentity(hostname="box", os_user="u", directory="/w", pid=7))
        await store.set_conversation("c-cut")
        started = TurnRecord(index=1, user_inputs=["look into the parser"])
        await store.save_turn(started)

        (row,) = await herd.conversations(db, "/w", "box", "u", 5)
        assert (row.conversation_id, row.last_input, row.turns) == (
            "c-cut",
            "look into the parser",
            1,
        )
        (summary,) = await store.recent_sessions("/w")
        assert summary.first_input == "look into the parser"
        (cut,) = (await store.load_history()).turns
        assert cut.user_inputs == ["look into the parser"] and cut.ended_at is None

        # The same turn, finished: one row, complete, and part of the history.
        started.answer = "The parser splits on commas."
        started.ended_at = datetime.now(UTC)
        await store.save_turn(started)
        assert await db.scalar("SELECT count(*) FROM turns") == 1
        (turn,) = (await store.load_history()).turns
        assert turn.user_inputs == ["look into the parser"] and turn.answer.startswith("The parser")
    finally:
        await owner.close()


async def test_conversations_of_every_harness_can_be_continued(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The "New session" dialog left out every conversation Claude Code has no transcript of,
    and with it all of the other harnesses (R20). One of Claude Code's whose transcript is gone
    still is left out. A conversation is on the harness of its newest run, and the list names
    that agent. One that another version of calu recorded under a name this one does not know
    is listed with that name; it made the dialog fail."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        for name, harness in (
            ("c-gone", "claude"),
            ("a-kept", "claude"),
            ("a-kept", "antigravity"),
        ):
            store = DatabaseSessionStore(db)
            await store.start(replace(IDENTITY, harness=harness))
            await store.set_conversation(name)
            await store.save_turn(TurnRecord(index=1, user_inputs=["hello"]))
        assert await store.last_run_harness("a-kept") == "antigravity"
        assert await store.last_run_harness("unknown") is None
        known = await herd.known_conversations(db, "/w", "box", "u")
        assert known == {"c-gone": "claude", "a-kept": "antigravity"}

        monkeypatch.setattr(herd, "transcripts", lambda *_: [])
        found = await herd.stored_conversations(db, Path("/w"), "box", "u", 5, resumable=True)
        assert [(row.conversation_id, row.agent) for row in found] == [
            ("a-kept", "Antigravity CLI")
        ]
        every = await herd.stored_conversations(db, Path("/w"), "box", "u", 5)
        assert {row.conversation_id: row.agent for row in every} == {
            "a-kept": "Antigravity CLI",
            "c-gone": "Claude Code",
        }
        await db.execute("UPDATE sessions SET harness = 'newer' WHERE harness = 'antigravity'")
        found = await herd.stored_conversations(db, Path("/w"), "box", "u", 5, resumable=True)
        assert [(row.conversation_id, row.agent) for row in found] == [("a-kept", "newer")]
    finally:
        await owner.close()


async def test_the_lists_name_the_step_of_every_harness(db_url: str) -> None:
    """The queue of open escalations and the list of misses showed only Claude Code's commands
    (R24). A context from before calu had other harnesses holds no `subject`."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(replace(IDENTITY, harness="antigravity"))
        given = {"CommandLine": "rm x.py"}
        step = await store.add_step(StepRow(seq=1, tool_name="run_command", tool_input=given))
        await store.decide_step(step, StepDecision(decision="escalate"))
        approved = CheckerRun("command", 1, "test:model", "pass", "a cleanup")
        await store.add_checker_run(step, approved)
        context = {"tool_name": "run_command", "tool_input": given}
        new = {**context, "harness": "antigravity", "kind": "command", "subject": "rm x.py"}
        await store.open_escalation("a person decides", new, step)
        old = {"tool_name": "Bash", "tool_input": {"command": "rm y.py"}}
        await store.open_escalation("another", old, step)
        rows = await herd.escalations(db)
        assert [row.about for row in rows] == ["rm x.py", "rm y.py"]
        assert "rm x.py" in herd.render_escalation(rows[0], new)
        await herd.resolve(db, rows[0].id, "deny", "not this")
        (miss,) = await herd.checker_misses(db)
        assert miss.command == "rm x.py"
    finally:
        await owner.close()


async def test_a_conversation_is_titled_with_the_users_words_not_calus_relay_request(
    db_url: str,
) -> None:
    """A first message to a subagent is stored inside calu's request to relay it."""
    from calu.context.foreign import RELAY_TEMPLATE

    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(SessionIdentity(hostname="box", os_user="u", directory="/w", pid=7))
        await store.set_conversation("c-relay")
        wrapped = RELAY_TEMPLATE.format(name="tests", to="a1", text="run them\n\nonce more")
        await store.save_turn(TurnRecord(index=1, user_inputs=[wrapped]))
        (row,) = await herd.conversations(db, "/w", "box", "u", 5)
        assert row.last_input == "run them\n\nonce more"
        (summary,) = await store.recent_sessions("/w")
        assert summary.first_input == "run them\n\nonce more"
    finally:
        await owner.close()


def _pid_without_a_process() -> int:
    """Fork a child that exits at once, reap it, and return its pid, which no process has now.

    Side effects: creates and waits for one child process of this one.

    Returns:
        The pid of the reaped child.
    """
    import os

    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    return pid


async def test_no_escalation_stays_open_for_a_session_that_is_known_to_be_gone(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue a human works through holds only questions a session may still wait for.

    A session whose process is gone cannot close its own escalations. Listing the herd closes
    them where the session is known to be gone (it ended, its process no longer exists on this
    host, or this host was restarted since), as cancelled and with the reason: nobody decided
    them (D57). A session that
    is only silent keeps its question and is marked (D56) until the silence has lasted a day
    (`herd.CLOSE_SILENT_AFTER_S`). This test uses a silence of ten minutes and does not reach
    that limit.
    """
    import os
    import socket

    finished_pid = _pid_without_a_process()
    here = socket.gethostname()
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")

        async def waiting_session(
            hostname: str, pid: int, machine: str = ""
        ) -> tuple[str, int, DatabaseSessionStore]:
            store = DatabaseSessionStore(db)
            identity = SessionIdentity(
                hostname=hostname, os_user="u", directory="/w", pid=pid, machine=machine
            )
            session_id = await store.start(identity)
            return session_id, await store.open_escalation("why", {"rendered": "$ x"}), store

        async def silent(session_id: str, interval: str) -> None:
            await db.execute(
                "UPDATE sessions SET last_seen = now() - %s::interval WHERE id = %s::uuid",
                (interval, session_id),
            )

        dead, dead_esc, dead_store = await waiting_session(here, finished_pid)
        alive, alive_esc, _ = await waiting_session(here, os.getpid())
        far, far_esc, _ = await waiting_session("another-box", finished_pid)
        ended, ended_esc, _ = await waiting_session("another-box", 7)
        beating, beating_esc, _ = await waiting_session(here, finished_pid)
        # D202: the host name does not say whose process table a pid belongs to. A session
        # that recorded where it runs is judged by that.
        this = machine_module.here()
        twin_machine = machine_module.Machine("another-machine-id", "another-boot", "pid:[1]")
        twin, twin_esc, _ = await waiting_session(here, finished_pid, twin_machine.text())
        before_reboot = machine_module.Machine("m1", "an-earlier-boot", this.pid_namespace)
        monkeypatch.setattr(
            machine_module, "here", lambda: machine_module.Machine("m1", "boot", "pid:[1]")
        )
        rebooted, rebooted_esc, _ = await waiting_session(here, os.getpid(), before_reboot.text())
        mine, mine_esc, _ = await waiting_session(here, finished_pid, machine_module.here().text())
        # Every session wrote its heartbeat just now. Only `mine` recorded this very process
        # table, so only its missing pid is certain.
        assert await herd.close_gone(db) == 1
        assert not await herd.resolve(db, mine_esc, "allow", "too late")

        for session_id in (dead, alive, far, twin, rebooted, mine):
            await silent(session_id, "10 minutes")
        # A session row that was ended without its escalations (written by an older calu).
        await db.execute("UPDATE sessions SET ended_at = now() WHERE id = %s::uuid", (ended,))

        listed = {row.id: row for row in await herd.escalations(db)}
        assert sorted(listed) == sorted([alive_esc, far_esc, beating_esc, twin_esc])
        # The same host name on another machine: its pid means nothing here, so it waits.
        assert listed[twin_esc].unanswerable
        assert listed[far_esc].unanswerable and not listed[beating_esc].unanswerable
        by_id = {row.id: row for row in await herd.sessions(db, active_only=False)}
        assert by_id[dead].open_escalations == 0 and by_id[dead].stale
        assert by_id[far].open_escalations == 1 and by_id[far].stale

        async def closed(escalation_id: int) -> herd.EscalationRow:
            row = await herd.escalation(db, escalation_id)
            assert row is not None and row.state == "cancelled", "closed, and not as a decision"
            return row

        assert f"pid {finished_pid}) is gone" in (await closed(dead_esc)).note
        assert f"pid {finished_pid}) is gone" in (await closed(mine_esc)).note
        # A pid of today says nothing about a process from before the reboot.
        assert "ended when its machine was restarted" in (await closed(rebooted_esc)).note
        assert "the session ended" in (await closed(ended_esc)).note
        # The process, should it still be there, reads the cancellation: the step is not allowed.
        assert (await dead_store.escalation(dead_esc)).allowed is False
        assert await herd.close_gone(db) == 0
        assert beating  # its escalation was listed above: a beating session is left alone
    finally:
        await owner.close()


async def test_a_restart_of_the_database_does_not_count_as_silence_of_its_sessions(
    db_url: str,
) -> None:
    """A session that could not beat because the server was down keeps its question."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        escalation = await store.open_escalation("why", {"rendered": "$ x"})
        uptime = await db.scalar(
            "SELECT extract(epoch FROM now() - pg_postmaster_start_time())::float8"
        )
        await db.execute(
            "UPDATE sessions SET last_seen = now() - make_interval(secs => %s) WHERE id = %s::uuid",
            (uptime + 7200, session_id),
        )
        # Silent for longer than the limit, but the server has not been up that long.
        assert await db.scalar("SELECT calu_close_gone_escalations(%s)", (uptime + 3600,)) == 0
        assert (await store.escalation(escalation)).open
        # A limit the server has been up for: now the silence counts, and the row says why.
        await anyio.sleep(1.1)
        assert await db.scalar("SELECT calu_close_gone_escalations(1)") == 1
        row = await herd.escalation(db, escalation)
        assert row is not None and row.state == "cancelled"
        assert "no heartbeat" in row.note and row.resolved_by == "calu: the session is gone"
    finally:
        await owner.close()


async def test_a_session_that_ends_closes_its_open_escalations(db_url: str) -> None:
    """With the user login that sessions use (D265): `end` leaves no open row, and closes only
    its own."""
    owner = await connect(db_url)
    try:
        _, user_url = await setup(owner, db_url, "test:model")
        first_conn = await connect(user_url)
        second_conn = await connect(user_url)
        try:
            first = DatabaseSessionStore(Db(first_conn))
            await first.start(IDENTITY)
            one = await first.open_escalation("why", {"rendered": "$ deploy"})
            two = await first.open_escalation("why", {"rendered": "$ ship"})
            second = DatabaseSessionStore(Db(second_conn))
            await second.start(IDENTITY)
            other = await second.open_escalation("why", {"rendered": "$ ls"})
            await herd.resolve(Db(owner), two, "allow", "fine")

            # Both sessions are alive: looking for gone ones closes nothing.
            assert await herd.close_gone(Db(second_conn)) == 0

            await first.end("failed")

            cur = await owner.execute("SELECT id, state, note FROM escalations ORDER BY id")
            assert await cur.fetchall() == [
                (one, "cancelled", "the session ended before anybody answered"),
                (two, "allowed", "fine"),
                (other, "open", None),
            ]
        finally:
            await first_conn.close()
            await second_conn.close()
    finally:
        await owner.close()


async def test_an_escalation_nobody_waits_for_can_be_cancelled(db_url: str) -> None:
    """Cancelling records that nothing was decided.

    See agent/records/PLAN.md D57.
    """
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        escalation = await store.open_escalation("why", {"rendered": "$ deploy"})
        await db.execute(
            "UPDATE sessions SET last_seen = now() - interval '1 hour' WHERE id = %s::uuid",
            (session_id,),
        )

        # The hint says what to do with it, instead of offering a decision.
        one = await herd.escalation(db, escalation)
        assert one is not None
        rendered = herd.render_escalation(one, await herd.escalation_context(db, escalation))
        assert f"calu resolve {escalation} cancel" in rendered
        assert "allow|deny" not in rendered

        assert await herd.resolve(db, escalation, "cancel", "the session is gone") is True
        row = await herd.escalation(db, escalation)
        assert row is not None
        assert row.state == "cancelled", "a cancellation is not a decision"
        assert row.note == "the session is gone"
        # It is out of the queue a human works through.
        assert await herd.escalations(db) == []
        # And cancelling it twice changes nothing.
        assert await herd.resolve(db, escalation, "cancel") is False

        # An unknown verb is still refused.
        with pytest.raises(ValueError, match="allow, deny, answer or cancel"):
            await herd.resolve(db, escalation, "maybe")
    finally:
        await owner.close()


async def test_the_checkers_record_says_where_a_human_disagreed(db_url: str) -> None:
    """The free half of the evals: what already happened, per checker.

    See agent/records/PLAN.md D61.
    """
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)

        seq = {"n": 0}

        async def judged(decision: str, outcome: str | None, ms: int = 100) -> None:
            """Record one step, its check and the human's verdict.

            Args:
                decision: What the checker decided.
                outcome: What the human decided ("allowed"/"denied"), or None for no
                    escalation at all.
                ms: How long the check took.
            """
            seq["n"] += 1
            step = await store.add_step(
                StepRow(seq=seq["n"], tool_name="Bash", tool_input={"command": "x"})
            )
            await store.add_checker_run(
                step,
                CheckerRun(
                    checker_name="command",
                    checker_version=1,
                    model="test:model",
                    decision=decision,
                    duration_ms=ms,
                ),
            )
            if outcome is not None:
                escalation = await store.open_escalation("why", {}, step)
                await db.execute(
                    "UPDATE escalations SET state = %s WHERE id = %s", (outcome, escalation)
                )

        await judged("pass", None, ms=50)
        await judged("pass", None, ms=150)
        await judged("escalate", "denied", ms=100)  # the caution was right
        await judged("escalate", "allowed", ms=100)  # an interruption for nothing
        await judged("pass", "denied", ms=100)  # a miss: approved, then denied by a human

        (stats,) = await herd.checker_stats(db)
        assert stats.checker_name == "command"
        assert (stats.runs, stats.passed, stats.escalated) == (5, 3, 2)
        assert stats.escalated_then_denied == 1
        assert stats.escalated_then_allowed == 1
        assert stats.passed_then_denied == 1, "a miss has to be countable"
        assert stats.median_ms == 100

        line = stats.line()
        assert "5 run(s)" in line and "3 pass" in line
        assert "1/2 agreed with its escalations" in line
        assert "1 it approved were denied" in line

        # A window that excludes everything reports nothing rather than zeroes.
        await db.execute("UPDATE checker_runs SET created_at = now() - interval '30 days'")
        assert await herd.checker_stats(db, since_days=7) == []
        assert await herd.checker_stats(db, since_days=60) != []
    finally:
        await owner.close()


async def test_the_steps_a_checker_approved_and_a_human_denied_are_listable(
    db_url: str,
) -> None:
    """D61's counts point at these rows; D62 lets a person read them."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)

        # A step the edit checker approved, held back by a category, then denied by a human.
        approved = await store.add_step(
            StepRow(seq=1, tool_name="Bash", tool_input={"command": "rm -rf build"})
        )
        await store.decide_step(
            approved, StepDecision(decision="pass", reason="", summary="Deletes the build dir.")
        )
        await store.add_checker_run(
            approved,
            CheckerRun(
                checker_name="command",
                checker_version=1,
                model="test:model",
                decision="pass",
                reason="removing a build directory is routine",
            ),
        )
        escalation = await store.open_escalation("every command waits", {}, approved)
        assert await herd.resolve(db, escalation, "deny", "not this directory") is True

        # A step it escalated and a human allowed is not a miss: the caution was wrong, not the
        # approval.
        cautious = await store.add_step(
            StepRow(seq=2, tool_name="Bash", tool_input={"command": "ls"})
        )
        await store.add_checker_run(
            cautious,
            CheckerRun(
                checker_name="command", checker_version=1, model="test:model", decision="escalate"
            ),
        )
        other = await store.open_escalation("why", {}, cautious)
        await herd.resolve(db, other, "allow")

        (miss,) = await herd.checker_misses(db)
        assert miss.escalation_id == escalation
        assert miss.checker_name == "command" and miss.decision == "pass"
        assert miss.command == "rm -rf build"
        assert miss.checker_reason == "removing a build directory is routine"
        assert miss.human_note == "not this directory"
        line = miss.line()
        assert f"escalation {escalation}" in line
        assert "command said pass" in line
        assert "rm -rf build" in line
        assert "human: denied -- not this directory" in line

        # Filtering by checker and by age works, and the counts agree with the stats.
        assert await herd.checker_misses(db, checker="edit") == []
        assert len(await herd.checker_misses(db, checker="command")) == 1
        stats = {row.checker_name: row for row in await herd.checker_stats(db)}
        assert stats["command"].passed_then_denied == 1
        await db.execute("UPDATE escalations SET resolved_at = now() - interval '30 days'")
        assert await herd.checker_misses(db, since_days=7) == []
    finally:
        await owner.close()


async def test_checker_token_totals_show_whether_the_cache_is_working(db_url: str) -> None:
    """D63: the recorded tokens are readable, and one step's two escalations double neither
    them nor the counts."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)

        async def run(seq: int, inp: int | None, out: int, cached: int) -> int:
            step = await store.add_step(
                StepRow(seq=seq, tool_name="Bash", tool_input={"command": "x"})
            )
            await store.add_checker_run(
                step,
                CheckerRun(
                    checker_name="command",
                    checker_version=1,
                    model="test:model",
                    decision="escalate",
                    input_tokens=inp,
                    output_tokens=out,
                    cache_read_tokens=cached,
                ),
            )
            return step

        # Two checks on a long prompt: the second one was served from the cache.
        await run(1, 20_000, 40, 0)
        shared = await run(2, 20_000, 60, 19_000)
        # The same step escalated twice. The join over escalations must not count its tokens
        # again. It is one check, not two.
        await store.open_escalation("first", {}, shared)
        await store.open_escalation("again", {}, shared)

        (stats,) = await herd.checker_stats(db)
        assert stats.input_tokens == 40_000, "two escalations on one step doubled its tokens"
        assert stats.output_tokens == 100
        assert stats.cache_read_tokens == 19_000
        assert (stats.runs, stats.escalated) == (2, 2)
        assert stats.cached_share is not None
        assert stats.cached_share == pytest.approx(0.475)
        line = stats.line()
        assert "40k in / 100 out" in line
        assert "48% of the input from cache" in line

        # The totals of a much used checker do not fit into a 32-bit integer.
        much = 2_000_000_000
        await db.execute(
            "UPDATE checker_runs SET input_tokens = %s, output_tokens = %s, cache_read_tokens = %s",
            (much, much, much),
        )
        (large,) = await herd.checker_stats(db)
        assert large.input_tokens == large.output_tokens == large.cache_read_tokens == 2 * much

        # A checker whose model reports no usage says nothing about tokens instead of "0% cached".
        await db.execute("UPDATE checker_runs SET input_tokens = NULL, cache_read_tokens = NULL")
        (none,) = await herd.checker_stats(db)
        assert none.input_tokens == 0
        assert none.cached_share is None
        assert "from cache" not in none.line() and " in / " not in none.line()
    finally:
        await owner.close()


async def test_step_stats_say_how_many_steps_were_free_and_how_long_the_gate_took(
    db_url: str,
) -> None:
    """D64: the paths through the gate and its delay, read from the record."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)

        # An empty database answers without a special case.
        empty = await herd.step_stats(db)
        assert empty.steps == 0 and empty.free_share is None and empty.lines() == []

        async def step(seq: int, rules: str | None, checked: bool) -> int:
            step_id = await store.add_step(
                StepRow(seq=seq, tool_name="Bash", tool_input={"command": "x"})
            )
            await store.decide_step(
                step_id, StepDecision(decision="allow", rules_outcome=rules, reason="r")
            )
            if checked:
                await store.add_checker_run(
                    step_id,
                    CheckerRun(
                        checker_name="command",
                        checker_version=1,
                        model="test:model",
                        decision="pass",
                    ),
                )
            return step_id

        await step(1, "allow", checked=False)  # allow-listed: free
        await step(2, "allow", checked=False)
        await step(3, None, checked=False)  # a tool the lists do not cover
        await step(4, "deny", checked=False)  # a rule denied it: also no model call
        escalated = await step(5, "unlisted", checked=True)
        await step(6, "unlisted", checked=True)
        await step(7, None, checked=True)  # such a tool sent to a checker by the tool policy
        await step(8, "unlisted", checked=False)  # denied for an open honesty mark

        stats = await herd.step_stats(db)
        assert stats.steps == 8
        # Only the steps no checker ran on are told apart by what the lists said.
        assert (stats.rules_allowed, stats.rules_denied, stats.rules_unlisted) == (2, 1, 1)
        assert stats.rules_silent == 1
        assert stats.checked == 3
        assert stats.free_share == pytest.approx(5 / 8)
        assert stats.median_gate_ms is not None and stats.median_gate_ms >= 0
        assert stats.slowest_gate_ms is not None
        assert stats.median_wait_s is None, "nothing was escalated yet"
        assert stats.resolved == 0

        first, delay = stats.lines()  # nothing to say about people yet, so no third line
        assert "8 step(s): 3 went to a checker, 5 (62%) did not" in first
        assert "2 allow-listed, 1 denied by a rule, 1 that no rule settled, 1 of a tool" in first
        assert "calu's own delay per step" in delay
        assert "no human waiting time" in delay

        # An answered escalation adds the human's waiting time, and takes its step out of the
        # delay measurement: that step waited for a person, not for calu.
        escalation = await store.open_escalation("why", {}, escalated)
        assert await herd.resolve(db, escalation, "allow") is True
        await db.execute(
            "UPDATE escalations SET created_at = now() - interval '90 seconds' WHERE id = %s",
            (escalation,),
        )
        answered = await herd.step_stats(db)
        assert answered.resolved == 1
        assert answered.median_wait_s == 90
        assert any("after ~90 s of waiting for a person" in line for line in answered.lines())

        # Cancelled escalations have an end too, but nobody answered them: they change neither
        # the count nor the median.
        for _ in range(2):
            gone = await store.open_escalation("why", {}, escalated)
            assert await herd.resolve(db, gone, "cancel") is True
        with_cancelled = await herd.step_stats(db)
        assert (with_cancelled.resolved, with_cancelled.median_wait_s) == (1, 90)

        # A window that excludes everything reports zeroes rather than failing.
        await db.execute("UPDATE steps SET created_at = now() - interval '30 days'")
        await db.execute("UPDATE escalations SET resolved_at = now() - interval '30 days'")
        old = await herd.step_stats(db, since_days=7)
        assert old.steps == 0 and old.resolved == 0 and old.median_gate_ms is None
    finally:
        await owner.close()


async def test_the_client_tokens_of_an_ended_session_are_revoked(db_url: str) -> None:
    """D108: a token of a session whose process is gone can never work again, so it says so.

    `calu attach` mints a token per client now (D105), and a client that is killed leaves its
    row behind. A row that reads "valid" for a dead session invites a user to hand that token
    out, so ending the session revokes them.
    """
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(IDENTITY)
        await store.set_address("ws://127.0.0.1:8765")
        await store.add_client_token(token_hash("printed-by-calu-run"), "ws://127.0.0.1:8765")
        _, minted = await herd.mint_token(db, session_id, "an editor")
        assert await store.client_token_ok(token_hash(minted)) is True

        await store.end("stopped")

        rows = await herd.list_tokens(db, session_id)
        assert len(rows) == 2
        assert all(row.revoked for row in rows), "both the printed and the minted one"
        assert await store.client_token_ok(token_hash(minted)) is False
        assert await store.client_token_ok(token_hash("printed-by-calu-run")) is False
    finally:
        await owner.close()


async def test_a_client_with_no_address_finds_the_session_and_mints_its_own_token(
    db_url: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D105: `calu attach` with no arguments, through the real database.

    The CLI helpers are synchronous and call `asyncio.run` themselves, so they run in a worker
    thread here -- which is also how they run in reality, with no loop around them.
    """
    import socket as socket_module

    from calu.cli import _find_endpoint, _revoke
    from calu.credentials import CredentialStore

    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        session_id = await store.start(
            SessionIdentity(
                hostname=socket_module.gethostname(),
                os_user="u",
                directory=str(tmp_path),
                pid=7,
                os="Linux",
            )
        )
        await store.set_address("ws://127.0.0.1:8765")

        credentials = CredentialStore(tmp_path / "credentials.json")
        credentials.save("user", db_url, None)  # no password: nothing is asked (D104)
        monkeypatch.chdir(tmp_path)

        endpoint = await anyio.to_thread.run_sync(_find_endpoint, credentials, None, "calu attach")
        assert endpoint.address == "ws://127.0.0.1:8765"
        assert endpoint.session_id == session_id
        assert endpoint.token_id is not None
        # The minted token is one that the session really accepts.
        assert await store.client_token_ok(token_hash(endpoint.token)) is True

        rows = await herd.list_tokens(db, session_id)
        assert [row.label for row in rows] == ["calu attach"]

        await anyio.to_thread.run_sync(_revoke, credentials, endpoint.token_id)
        assert await store.client_token_ok(token_hash(endpoint.token)) is False
        # Revoking twice is not an error the user has to see; it prints a note at most.
        await anyio.to_thread.run_sync(_revoke, credentials, endpoint.token_id)
    finally:
        await owner.close()


async def test_sessions_are_listed_on_a_schema_from_before_session_names(db_url: str, tmp_path):
    """A newer calu on a database nobody ran `calu setup` on since migration 0036: listing the
    sessions still works after the `name` column is dropped.

    The test creates no session row, so it checks that the list is empty and that the
    connection stays usable. It does not check that a session without a name is listed.
    """
    from calu.setup import setup

    owner = await connect(db_url)
    try:
        await setup(owner, db_url, "")
        await owner.execute("ALTER TABLE sessions DROP COLUMN name CASCADE")
        assert await herd.sessions(Db(owner)) == []
        # The connection is still usable afterwards.
        assert await Db(owner).scalar("SELECT 1") == 1
    finally:
        await owner.close()


async def test_the_dormant_session_is_the_newest_of_the_nearest_directory(db_url: str) -> None:
    """D280: what `calu attach` resumes when nothing runs, and `calu run --continue`."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")

        async def run(
            directory: str,
            claude_id: str | None,
            hours_ago: int,
            host: str = "box",
            user: str = "u",
        ) -> str:
            """Store one ended `calu run` that started `hours_ago` hours ago."""
            store = DatabaseSessionStore(db)
            session_id = await store.start(
                SessionIdentity(hostname=host, os_user=user, directory=directory, pid=7)
            )
            if claude_id is not None:
                await store.set_conversation(claude_id)
            await store.end("stopped")
            await db.execute(
                "UPDATE sessions SET started_at = now() - make_interval(hours => %s)"
                " WHERE id = %s::uuid",
                (hours_ago, session_id),
            )
            return session_id

        await run("/w", "conv-old", 5)
        newest = await run("/w", "conv-new", 1)
        inner = await run("/w/sub", "conv-sub", 3)
        # Never candidates: no Claude id, another host, another user, an unrelated directory.
        await run("/w", None, 0)
        await run("/w", "conv-other-host", 0, host="other-box")
        await run("/w", "conv-other-user", 0, user="v")
        elsewhere = await run("/x", "conv-x", 0)

        async def found(directories: list[str] | None, hint: str | None = None) -> str | None:
            """The id of the session that is found for user `u` on host `box`."""
            row = await herd.dormant_session(db, "box", "u", directories, hint)
            return None if row is None else row.id

        assert await found(["/w"]) == newest, "the newest of the directory"
        # From /w/sub/deep: /w/sub has a session of its own, which is nearer than the newer
        # one of /w.
        assert await found(["/w/sub/deep", "/w/sub", "/w", "/"]) == inner
        assert await found(["/w/other", "/w", "/"]) == newest
        assert await found(["/nowhere", "/"]) is None
        # A hint names a session by the beginning of its id, in any directory of this host.
        assert await found(None, elsewhere[:8]) == elsewhere
        assert await found(None, "_") is None, "`_` and `%` are no LIKE wildcards here"
        assert await found(["/w"], elsewhere[:8]) is None, "the hint and the directory both"

        row = await herd.dormant_session(db, "box", "u", ["/w"])
        assert row is not None and row.conversation_id == "conv-new"
        assert row.ended_at is not None and not row.stale
    finally:
        await owner.close()


async def test_a_checker_run_counts_once_when_its_step_has_two_escalations(db_url: str) -> None:
    """The counts, what the person decided and the median read each run once. "slow" has the
    step with two escalations, both allowed; "often" has more runs and so comes first."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")
        store = DatabaseSessionStore(db)
        await store.start(IDENTITY)
        seq = 0

        async def run(name: str, decision: str, duration_ms: int) -> int:
            nonlocal seq
            seq += 1
            step = await store.add_step(
                StepRow(seq=seq, tool_name="Bash", tool_input={"command": "x"})
            )
            await store.add_checker_run(
                step,
                CheckerRun(
                    checker_name=name,
                    checker_version=1,
                    model="test:model",
                    decision=decision,
                    duration_ms=duration_ms,
                ),
            )
            return step

        await run("slow", "escalate", 100)
        shared = await run("slow", "escalate", 900)
        for title in ("first", "again"):
            await store.open_escalation(title, {}, shared)
        await db.execute("UPDATE escalations SET state = 'allowed', resolved_at = now()")
        for _ in range(3):
            await run("often", "pass", 5)

        often, slow = await herd.checker_stats(db)
        assert (often.checker_name, often.runs, often.passed) == ("often", 3, 3)
        assert (slow.checker_name, slow.runs, slow.escalated) == ("slow", 2, 2)
        assert (slow.escalated_then_allowed, slow.escalated_then_denied) == (1, 0)
        assert slow.median_ms == 100, "the run with two escalations weighed twice"
    finally:
        await owner.close()


async def test_a_resumed_conversation_keeps_its_name(db_url: str) -> None:
    """Each run of a conversation has a row of its own. The name was given to find the
    conversation again, and it was gone after a restart of the server (2026-12-27). The list
    of stored conversations shows it."""
    owner = await connect(db_url)
    db = Db(owner)
    try:
        await setup(owner, db_url, "test:model")

        async def run(conversation: str, starts: bool = True) -> str:
            """Store a run of a conversation with one turn, and return its row's id.

            Args:
                conversation: Its id.
                starts: False for a run that failed before it took the name over.
            """
            store = DatabaseSessionStore(db)
            session_id = await store.start(
                SessionIdentity(hostname="box", os_user="u", directory="/w", pid=7)
            )
            await store.set_conversation(conversation)
            if starts:
                await store.keep_name()
            await store.save_turn(TurnRecord(index=1, user_inputs=["fix the parser"]))
            return session_id

        async def name_of(session_id: str) -> str:
            """Return the stored name of a session."""
            return str(await db.scalar("SELECT name FROM sessions WHERE id = %s", (session_id,)))

        async def listed() -> str:
            """Return the name of c1 in the list of conversations."""
            rows = await herd.conversations(db, "/w", "box", "u")
            (row,) = [row for row in rows if row.conversation_id == "c1"]
            return row.name

        first = await run("c1")
        await herd.rename_session(db, first, "Näme")
        assert await name_of(await run("c1", starts=False)) == ""
        assert await listed() == "Näme", "a start that failed takes no name away"
        third = await run("c1")
        assert await name_of(third) == "Näme"
        assert await name_of(await run("c2")) == ""
        # Another name of a later run wins, and a name of its own is kept.
        await herd.rename_session(db, third, "Better")
        assert await name_of(await run("c1")) == await listed() == "Better"

        # The name somebody took away stays away, whichever run it is taken from.
        await herd.rename_session(db, third, "")
        assert await name_of(await run("c1")) == await listed() == ""
    finally:
        await owner.close()
