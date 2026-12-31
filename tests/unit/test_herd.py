"""The database-only view of an escalation: everything a decision needs, nothing live."""

import os
import subprocess
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from calu import herd, machine
from calu.herd import EscalationRow
from calu.ide.herdview import escalation_json


class SessionsDb:
    """A stand-in for `Db` with one session that waits for an answer.

    It gives `close_gone` the session's row and records every database function that is called.
    The SQL itself is tested in `tests/db/test_herd.py`.
    """

    def __init__(self, pid: int, recorded: str, silent: bool) -> None:
        """Create the stand-in.

        Args:
            pid: The pid the session recorded.
            recorded: The session's `sessions.machine`.
            silent: Whether its last heartbeat is older than `herd.STALE_AFTER_S`.
        """
        self.row = ("s-1", pid, recorded, silent)
        self.called: list[tuple[str, tuple[Any, ...]]] = []

    async def all(self, statement: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """Return the session.

        Args:
            statement: The query.
            params: Its parameters.
        """
        return [self.row]

    async def scalar(self, statement: str, params: Sequence[Any] = ()) -> Any:
        """Record a call of a database function; one that closes or resolves answers 1.

        Args:
            statement: `SELECT <function>(...)`.
            params: Its parameters.
        """
        name = statement.removeprefix("SELECT ").partition("(")[0]
        self.called.append((name, tuple(params)))
        return 0 if name == "calu_close_gone_escalations" else 1

    def names(self) -> list[str]:
        """Return the names of the called functions, without the one for ended sessions."""
        return [name for name, _ in self.called if name != "calu_close_gone_escalations"]


@pytest.fixture(scope="module")
def finished_pid() -> int:
    """The pid of a process that has ended, which no process has now."""
    done = subprocess.Popen(["true"])
    done.wait()
    return done.pid


HERE = machine.Machine("machine", "boot", "pid:[1]")
"""The process table the tests below pretend to run in."""


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("recorded", "alive", "silent", "closed"),
    [
        (HERE, False, False, True),
        (HERE, False, True, True),
        (HERE, True, True, False),
        (replace(HERE, boot_id="an earlier boot"), True, False, False),
        (replace(HERE, boot_id="an earlier boot"), True, True, True),
        (None, False, False, False),
        (None, False, True, True),
        (replace(HERE, pid_namespace="pid:[2]"), False, True, False),
    ],
    ids=[
        "killed a moment ago",
        "killed a while ago",
        "running, but silent",
        "before a reboot, but it still writes",
        "before a reboot",
        "only the host name is known, and it still writes",
        "only the host name is known",
        "another container of this host",
    ],
)
async def test_the_questions_of_a_killed_session_are_closed_at_once(
    monkeypatch: pytest.MonkeyPatch,
    finished_pid: int,
    recorded: machine.Machine | None,
    alive: bool,
    silent: bool,
    closed: bool,
) -> None:
    """Stabilization run: a server was killed with `kill -9`, and for a minute its escalation
    was listed and could be allowed. In this process table a missing pid is certain, so nothing
    has to wait for the silence. Weaker evidence still does."""
    monkeypatch.setattr(machine, "here", lambda: HERE)
    pid = os.getpid() if alive else finished_pid
    db = SessionsDb(pid, recorded.text() if recorded else "", silent)
    assert await herd.close_gone(db) == int(closed)  # type: ignore[arg-type]
    assert db.names() == (["calu_close_session_escalations"] if closed else [])


@pytest.mark.anyio
async def test_a_decision_first_closes_the_questions_of_gone_sessions(
    monkeypatch: pytest.MonkeyPatch, finished_pid: int
) -> None:
    """`calu resolve 1 allow` recorded a permission for a step that could not run any more. The
    list closed such questions, the decision did not look. A cancellation needs no look."""
    monkeypatch.setattr(machine, "here", lambda: HERE)
    for decision in ("allow", "deny", "answer"):
        db = SessionsDb(finished_pid, HERE.text(), silent=False)
        await herd.resolve(db, 1, decision, "x", actor="kai@box")  # type: ignore[arg-type]
        assert db.names() == ["calu_close_session_escalations", "calu_resolve_escalation"]
    db = SessionsDb(finished_pid, HERE.text(), silent=False)
    await herd.resolve(db, 1, "cancel")  # type: ignore[arg-type]
    assert db.names() == ["calu_cancel_escalation"]


def test_a_list_does_not_show_a_gone_session_as_waiting() -> None:
    """The row of a killed session keeps its last state for good: nobody can change it."""
    now = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
    row = herd.SessionRow(
        id="s-1",
        hostname="box",
        os_user="ada",
        directory="/w",
        state="escalated",
        state_since=now,
        started_at=now,
        ended_at=None,
        conversation_id=None,
        open_escalations=0,
        silent_for_s=2220,
    )
    assert "  escalated  box:/w" in row.line() and "SILENT for 37 min" in row.line()
    gone = replace(row, gone=True)
    assert "  gone, was escalated  box:/w" in gone.line()
    assert replace(gone, ended_at=now, state="stopped").shown_state() == "stopped"


def test_an_escalation_renders_everything_needed_to_decide_it() -> None:
    """D30: the database alone must carry what a decision needs: no session, no live stream."""
    row = EscalationRow(
        id=12,
        session_id="s-1",
        state="open",
        reason="the deny list matched: sudo",
        created_at=datetime(2026, 11, 10, 9, 30, tzinfo=UTC),
        rendered="## Step",
        hostname="box",
        directory="/w",
    )
    context = {
        "tool_name": "Bash",
        "tool_input": {"command": "sudo -n ls /root"},
        "rendered": "## Step\n\n    sudo -n ls /root",
        "recent": "## Turn 1\n\n**User:**\n\n    have a look",
        "chat_summary": "Nothing folded yet.",
        "files": {"a.py": "old\n"},
        "changeset": "",
    }
    shown = herd.render_escalation(row, context)
    assert "escalation 12 [open]  box:/w" in shown
    assert "the deny list matched" in shown
    assert "sudo -n ls /root" in shown  # the command line
    assert "The conversation, as the checkers see it" in shown
    assert "have a look" in shown  # the narrated context
    assert "a.py, before the change" in shown
    assert "calu resolve 12 allow|deny" in shown  # how to answer it from the database


def test_a_question_renders_its_options_and_how_to_answer() -> None:
    row = EscalationRow(
        id=13,
        session_id="s-1",
        state="open",
        reason="Claude asks: Tabs or spaces?",
        created_at=datetime(2026, 11, 10, 9, 30, tzinfo=UTC),
        rendered="",
        hostname="box",
        directory="/w",
    )
    context = {
        "tool_name": "AskUserQuestion",
        "tool_input": {
            "questions": [
                {
                    "question": "Tabs or spaces?",
                    "options": [
                        {"label": "Tabs", "description": "tab characters"},
                        {"label": "Spaces"},
                    ],
                }
            ]
        },
    }
    shown = herd.render_escalation(row, context)
    assert "Claude asks" in shown
    assert "- Tabs: tab characters" in shown and "- Spaces" in shown
    assert 'calu resolve 13 answer "your answer"' in shown


@pytest.mark.anyio
async def test_an_escalation_of_an_unknown_harness_does_not_hide_the_others() -> None:
    """A newer calu on the same database may run an agent this one does not know. Its
    escalation still renders, and the questions of the other agents are still listed."""
    asked = {
        "tool_name": "AskUserQuestion",
        "tool_input": {"questions": [{"question": "Tabs or spaces?", "options": []}]},
    }
    foreign = {**asked, "harness": "from-the-future", "rendered": "## Its step"}
    row = EscalationRow(
        id=13,
        session_id="s-1",
        state="open",
        reason="a question",
        created_at=datetime(2026, 11, 10, 9, 30, tzinfo=UTC),
        rendered="",
        hostname="box",
        directory="/w",
    )
    assert herd.escalated_call(foreign) is None
    assert "## Its step" in herd.render_escalation(row, foreign)

    class Rows:
        """Stands in for the database: one open question of each harness."""

        async def all(self, _query: str, _params: object) -> list[tuple[int, dict]]:
            """Return the two escalations, whatever is asked."""
            return [(1, foreign), (2, {**asked, "harness": "claude"})]

    found = await herd.open_questions(Rows())  # type: ignore[arg-type]
    assert [(key, [q.question for q in questions]) for key, questions in found.items()] == [
        (2, ["Tabs or spaces?"])
    ]


def test_an_escalation_for_a_client_without_a_database_carries_its_questions() -> None:
    """The phone's list tells a question from a step by the field `questions`."""
    row = EscalationRow(
        id=13,
        session_id="s-1",
        state="open",
        reason="Claude asks: Tabs or spaces?",
        created_at=datetime(2026, 11, 10, 9, 30, tzinfo=UTC),
        rendered="## Step",
        hostname="box",
        directory="/w",
        about="Tabs or spaces?",
    )
    assert escalation_json(row)["questions"] == []
    call = herd.escalated_call(
        {
            "tool_name": "AskUserQuestion",
            "tool_input": {
                "questions": [{"question": "Tabs or spaces?", "options": [{"label": "Tabs"}]}]
            },
        }
    )
    assert call is not None
    assert escalation_json(row, call.questions)["questions"] == [
        {
            "header": "",
            "question": "Tabs or spaces?",
            "options": [{"label": "Tabs", "description": ""}],
            "multiSelect": False,
        }
    ]


def test_long_sections_are_cut_unless_asked_for_in_full() -> None:
    row = EscalationRow(
        id=14,
        session_id="s-1",
        state="allowed",
        reason="r",
        created_at=datetime(2026, 11, 10, 9, 30, tzinfo=UTC),
        rendered="",
        hostname="box",
        directory="/w",
        resolved_by="operator",
        note="go ahead",
    )
    context = {"recent": "x" * (herd.MAX_SECTION_CHARS + 500)}
    cut = herd.render_escalation(row, context)
    assert "[... cut; run with --full]" in cut
    assert "answered by operator: go ahead" in cut
    assert "calu resolve" not in cut  # it is not open any more
    assert "[... cut" not in herd.render_escalation(row, context, full=True)


def test_the_parts_of_the_steps_without_a_checker_add_up() -> None:
    """The first line of `StepStats.lines` splits the steps no checker ran on into four parts,
    and each of them counts such steps only. The numbers are those of test run U5, where the
    line named three parts that did not add up."""
    stats = herd.StepStats(
        steps=448,
        rules_allowed=0,
        rules_denied=1,
        rules_unlisted=17,
        rules_silent=42,
        checked=388,
        median_gate_ms=None,
        slowest_gate_ms=None,
        median_wait_s=None,
        resolved=0,
    )
    (line,) = stats.lines()
    paths, _, parts = line.partition(" -- ")
    assert "388 went to a checker, 60 (13%) did not" in paths
    assert sum(int(part.split()[0]) for part in parts.split(", ")) == 60
    assert "17 that no rule settled" in parts
