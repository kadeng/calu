"""The full-screen client against a real session, and how `calu attach` starts and ends it.

In the first test everything between the keys and the scripted Claude is the real code:
`protocol_connector` opens a WebSocket to a `SessionServer`, the session checks the scripted
tool call with the fake checkers, escalates it and waits, and the side question goes through
the runner's side channel. The other tests check which client `calu attach` starts and the
lines it prints at the end. None of them connects to a real session.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

pytest.importorskip("textual")

from textual.pilot import Pilot

from calu.harness.adapters.fake.runner import FakeRunner
from calu.tui.app import CaluApp, TuiOptions
from calu.tui.connection import protocol_connector
from calu.tui.start import TuiExit, exit_lines, wants_full_screen
from tests.unit.test_protocol_server import served

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the tests of this file on asyncio, the loop Textual uses."""
    return "asyncio"


async def until(pilot: Pilot[None], condition: Callable[[], bool], what: str) -> None:
    """Let the app run until a condition holds.

    Args:
        pilot: The pilot of the running app.
        condition: Checked after every short pause.
        what: Named in the failure if it does not hold within ten seconds.
    """
    for _ in range(500):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError(f"timed out waiting for: {what}")


async def test_a_turn_with_an_escalation_and_a_side_question_through_a_real_session(
    tmp_path: Path,
) -> None:
    turns = [
        [
            {"thinking": "The user wants a deployment."},
            {"text": "I deploy now."},
            {"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "deployed"},
            {"text": "Deployed."},
        ]
    ]
    async with served(tmp_path, turns) as run:
        app = CaluApp(
            protocol_connector(run.address, run.token), TuiOptions(bell=False), live=False
        )
        async with app.run_test(size=(120, 36), notifications=False) as pilot:
            model = app.model
            await until(pilot, lambda: model.connection.status == "attached", "the attach")
            assert model.state == "stopped" and app.capabilities.has("side_question")

            await pilot.press(*"/start", "enter")
            await until(pilot, lambda: model.state == "idle", "the session to start")
            await pilot.press(*"deploy", "space", *"it", "enter")
            await until(pilot, lambda: bool(model.decisions), "the escalation")
            card = app.query_one("#card").text  # type: ignore[attr-defined]
            assert card.startswith("DECISION 1 of 1  ·  main  ·  Bash")
            assert "deploy # calu:escalate" in card
            text = app.transcript.all_text()
            assert text[0].startswith("▌ you  deploy it")
            assert "  ┊ The user wants a deployment." in text and "  I deploy now." in text

            # A side question while the step waits: answered, and nothing else changes.
            await pilot.press("f3", *"why", "enter")
            await until(pilot, lambda: bool(model.side) and not model.side[0].pending, "the answer")
            assert model.side[0].answer == "Side answer to: why"
            runner = run.session.runner
            assert isinstance(runner, FakeRunner) and runner.side_questions == [("why", [])]
            assert len(model.decisions) == 1 and model.state == "escalated"
            assert [entry.text for entry in model.queue] == []

            await pilot.press("escape", "w", "w")
            await until(pilot, lambda: type(app.screen).__name__ == "DetailScreen", "the detail")
            await until(
                pilot,
                lambda: "the conversation as the checker saw it" in app.screen.text,  # type: ignore[attr-defined]
                "the checker's context",
            )
            assert "deploy it" in app.screen.text  # type: ignore[attr-defined]
            await pilot.press("a", "a")
            await until(pilot, lambda: model.state == "idle" and model.usage.turns == 1, "the end")
            text = app.transcript.all_text()
            assert any(row.startswith("  ALLOWED   Bash") for row in text)
            assert "  Deployed." in text and any("── turn 1" in row for row in text)
            assert not model.decisions and type(app.screen).__name__ != "DetailScreen"
            await until(pilot, lambda: model.usage.context is not None, "the usage figures")
            assert "ctx 21%" in app.query_one("#status").text  # type: ignore[attr-defined]

            await pilot.press(*"/model", "space", *"opus", "enter")
            await until(pilot, lambda: runner.model == "opus", "the model change")
            await pilot.press("ctrl+d")
        assert run.session.state == "idle", "detaching leaves the session running"


def test_calu_attach_uses_the_line_client_unless_a_terminal_is_there(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    from calu.tui import start

    def terminal(stdin: bool, stdout: bool) -> None:
        """Pretend that standard input and output are (not) terminals."""
        monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout, raising=False)

    monkeypatch.delenv("CALU_ATTACH", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    terminal(True, True)
    assert wants_full_screen(plain=False)
    assert not wants_full_screen(plain=True)
    terminal(False, True)
    assert not wants_full_screen(plain=False), "a pipe into calu attach"
    terminal(True, False)
    assert not wants_full_screen(plain=False), "calu attach into a pipe"
    terminal(True, True)
    monkeypatch.setenv("TERM", "dumb")
    assert not wants_full_screen(plain=False)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("CALU_ATTACH", "plain")
    assert not wants_full_screen(plain=False)
    monkeypatch.delenv("CALU_ATTACH")
    monkeypatch.setattr(start, "problem", lambda: start.NOT_INSTALLED)
    assert capsys.readouterr().err == ""
    assert not wants_full_screen(plain=False)
    assert "uv tool install --reinstall calu" in capsys.readouterr().err


def test_cmd_attach_starts_the_chosen_client_and_prints_what_is_left(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from calu import cli
    from calu.cli import build_parser

    started: list[tuple[str, str, int]] = []
    problems: list[str | None] = []

    def run_tui(
        address: str,
        token: str,
        after_seq: int = 0,
        database=None,
        admin_problem=None,
        relay=None,
        gone=None,
        carry=None,
    ) -> TuiExit:
        """Stand in for the full-screen client."""
        started.append((address, token, after_seq))
        problems.append(admin_problem)
        return TuiExit(0, "escalated", "abc", 2)

    async def attach(address: str, token: str, after_seq: int, thinking: bool, **_kw) -> int:
        """Stand in for the line client."""
        started.append(("line", address, after_seq))
        return 0

    async def probe(address: str, token: str, client: str, timeout_s: float = 3.0) -> dict:
        """Stand in for the check of the address and its token."""
        return {}

    monkeypatch.setattr(cli.tui_start, "run_tui", run_tui)
    monkeypatch.setattr(cli, "attach", attach)
    monkeypatch.setattr(cli, "probe", probe)
    arguments = ["attach", "ws://127.0.0.1:1", "--token", "t", "--after-seq", "7"]
    args: argparse.Namespace = build_parser().parse_args(arguments)
    monkeypatch.setattr(cli.tui_start, "wants_full_screen", lambda plain: not plain)
    cli.cmd_attach(args, store=None)  # type: ignore[arg-type]
    assert started == [("ws://127.0.0.1:1", "t", 7)]
    # No database on this machine: the client says where /new and the like work instead.
    assert problems == [cli.REMOTE_CLIENT]
    assert capsys.readouterr().out.splitlines() == [
        "detached; the session keeps running",
        "session abc: escalated",
        "2 steps wait for a decision",
        "attach again with: CALU_TOKEN=<the same token> calu attach ws://127.0.0.1:1   "
        "(the line client: add --plain)",
    ]
    args = build_parser().parse_args([*arguments, "--plain"])
    cli.cmd_attach(args, store=None)  # type: ignore[arg-type]
    assert started[-1] == ("line", "ws://127.0.0.1:1", 7)


def test_the_lines_after_a_lost_connection_say_that_the_session_may_still_run() -> None:
    ended = TuiExit(1, "running", "abc", 0, "the connection broke", lost=True)
    lines = exit_lines(ended)
    assert lines[0] == "the connection to the session was lost: the connection broke"
    assert "may still run" in lines[1]
    assert lines[-1] == "attach again with: calu attach   (the line client: add --plain)"


def test_the_lines_after_the_client_name_the_relay_that_closed_the_connection() -> None:
    from calu.attach import closer
    from calu.protocol.messages import CLOSE_SERVER_TOKEN_REVOKED, CLOSE_TOKEN_REVOKED

    assert closer(CLOSE_TOKEN_REVOKED) == "the session"
    assert closer(None) == "the session"
    by = closer(CLOSE_SERVER_TOKEN_REVOKED)
    ended = TuiExit(1, "idle", None, 0, "the server token was revoked", closed_by=by)
    assert exit_lines(ended)[0] == (
        "the relay of the `calu serve` closed the connection: the server token was revoked"
    )


def test_the_lines_after_a_refused_server_token_do_not_offer_the_same_token_again() -> None:
    # The relay refuses that token for good (revoked, or its server ended): "attach again
    # with CALU_TOKEN=<the same token> ..." would only be refused again.
    from calu.attach import closer
    from calu.protocol.messages import CLOSE_SERVER_TOKEN_REVOKED

    by = closer(CLOSE_SERVER_TOKEN_REVOKED)
    ended = TuiExit(1, "idle", None, 0, "the server token was revoked", closed_by=by)
    again = "CALU_TOKEN=<the same token> calu attach ws://127.0.0.1:8826 --session 83f3"
    lines = exit_lines(ended, again)
    assert "<the same token>" not in "\n".join(lines)
    assert lines[-1].startswith(
        "attach again with: CALU_TOKEN=<a new token> calu attach ws://127.0.0.1:8826 --session 83f3"
    )
    assert any("calu token mint --server" in line for line in lines)


def test_the_lines_after_the_client_say_why_a_connection_ended() -> None:
    lines = exit_lines(TuiExit(1, "idle", None, 1, "the client token was revoked"))
    assert lines[:3] == [
        "the session closed the connection: the client token was revoked",
        "session no Claude session yet: idle",
        "1 step waits for a decision",
    ]


@pytest.mark.parametrize("restarted", [False, True])
def test_the_line_after_the_client_names_the_row_the_session_runs_at_the_end(
    restarted: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A session stopped and started in the client runs a new row. A client without a token,
    as on a local socket, stays connected meanwhile, so its endpoint names the ended row."""
    from calu import cli
    from calu.tui import connection
    from calu.tui.fake import FakeSession, fake_connector

    session = FakeSession()
    first = session.calu_session_id
    assert first is not None

    async def use(pilot: Pilot[None]) -> None:
        """Stop and start the session if the case asks for it, then detach."""
        app = pilot.app
        assert isinstance(app, CaluApp)
        await until(pilot, lambda: app.model.calu_session_id == first, "the first snapshot")
        if restarted:
            await session.emit("session.state", {"state": "stopped"})
            session.calu_session_id = "eeee5555"
            await session.emit("session.state", {"state": "starting"})
            await session.emit("session.state", {"state": "idle"})
            await until(pilot, lambda: app.model.calu_session_id == "eeee5555", "the new row")
        await pilot.press("ctrl+d")

    run = CaluApp.run
    monkeypatch.setattr(
        CaluApp,
        "run",
        lambda app: run(app, headless=True, auto_pilot=use),  # type: ignore[arg-type]
    )
    monkeypatch.setattr(connection, "protocol_connector", lambda *_: fake_connector(session))
    monkeypatch.setattr(cli.tui_start, "wants_full_screen", lambda plain: True)
    endpoint = cli.Endpoint("unix:/run/calu/sessions/1.sock", "", None, first)
    store = cli.CredentialStore(tmp_path / "credentials")
    cli._attach(endpoint, store, False, 0, False)
    said = capsys.readouterr().out.splitlines()
    assert said[-1] == (
        f"attach again with: calu attach --session {'eeee5555' if restarted else first}   "
        "(the line client: add --plain)"
    )
