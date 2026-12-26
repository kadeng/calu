"""`calu attach`: rendering received events and turning typed lines into requests."""

import ast
import re
import shlex
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu import attach
from calu.attach import Console, Printer, describe_state, render
from calu.protocol.client import RelayTarget, RequestFailed

pytestmark = pytest.mark.anyio


class FakeClient:
    """Records the requests a `Console` sends and answers them from `results`."""

    def __init__(self, results: dict[str, Any] | None = None) -> None:
        """Create the client.

        Args:
            results: Result per method; a method that is missing answers `{}`.
        """
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.results = results or {}
        self.fail: str | None = None
        self.initialize: dict[str, Any] = {}
        """What the session answered to `initialize`, as `SessionClient.initialize`."""

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Record the request and return its prepared result.

        Args:
            method: The request method.
            params: Its params.
        """
        self.sent.append((method, params or {}))
        if self.fail == method:
            raise RequestFailed({"code": -32000, "message": "no"})
        return self.results.get(method, {})


def console(results: dict[str, Any] | None = None) -> tuple[Console, FakeClient]:
    """Return a console on a fake client."""
    client = FakeClient(results)
    return Console(client), client  # type: ignore[arg-type]


def test_events_are_rendered_like_the_terminal_of_calu_run():
    assert render("session.state", {"state": "idle", "seq": 1}) == "[idle]"
    assert render("assistant.text", {"text": "hi", "seq": 2}) == "hi"
    assert render("assistant.delta", {"message_id": "m", "text": "x", "seq": 3}) is None
    # An event of an unknown method or with unexpected params is shown raw, never dropped.
    assert "unknown.method" in str(render("unknown.method", {"a": 1}))
    assert "session.state" in str(render("session.state", {"state": "nonsense"}))


def test_the_state_line_names_the_open_escalations():
    line = describe_state(
        {
            "state": "escalated",
            "workspace": "/w",
            "model": "opus",
            "escalations": [{"escalation_id": "1"}],
        }
    )
    assert line == "[state] escalated · /w · model opus · 1 escalation(s) open"


async def test_plain_text_is_sent_as_a_chat_message():
    con, client = console()
    await con.line("fix the test")
    assert client.sent == [("chat.send", {"text": "fix the test"})]


async def test_commands_become_requests():
    con, client = console({"session.start": {"claude_session_id": "c1"}})
    await con.line("/start resume-me")
    await con.line("/start new")
    await con.line("/stop")
    await con.line("/interrupt")
    await con.line("/inject later")
    await con.line("/allow 7 go ahead")
    await con.line("/deny 8")
    assert client.sent == [
        ("session.start", {"resume_id": "resume-me"}),
        ("session.start", {}),
        ("session.stop", {}),
        ("interrupt", {}),
        ("chat.send", {"text": "later", "delivery": "inject"}),
        (
            "escalation.decide",
            {"escalation_id": "7", "decision": "allow", "note": "go ahead"},
        ),
        ("escalation.decide", {"escalation_id": "8", "decision": "deny", "note": None}),
    ]
    assert not con.quit.is_set()


async def test_an_argument_a_command_does_not_take_is_named_and_not_dropped_silently(capsys):
    """`/honesty enforce` printed "off", as if the line had asked for the state only."""
    con, client = console({"state.get": {"honesty": {"mode": "off"}}})
    await con.line("/honesty enforce")
    out = capsys.readouterr().out
    assert "[note] /honesty takes no argument here; ignored: enforce\n" in out
    assert "calu config set honesty.mode" in out and "code honesty" in out
    # The command itself is carried out as before, `/interrupt` and `/stop` above all.
    await con.line("/interrupt now, please")
    assert "[note] /interrupt takes no argument here; ignored: now, please\n" in (
        capsys.readouterr().out
    )
    assert client.sent == [("state.get", {}), ("interrupt", {})]
    # No note without an argument, and none for a command that takes one.
    await con.line("/interrupt  ")
    await con.line("/deny 8 not now")
    assert "[note]" not in capsys.readouterr().out


def test_the_commands_without_an_argument_are_those_the_help_shows_without_one() -> None:
    """A new command, or a new argument of one, has to be entered in both places."""
    bare = {
        word
        for word, argument in re.findall(r"(/[\w-]+)( ?[<\[]?)", attach.HELP)
        if not argument.strip()
    }
    assert bare - {"/word", "/rule", "/rule-remove"} == attach.NO_ARGUMENT


async def test_a_bare_start_takes_the_stopped_conversation_up_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`/stop`, then `/start` in the line client resumes the session's conversation, as in the
    full-screen client (test run SM5, where it began an empty one). The first `/start` of a
    session that had no conversation yet resumes nothing."""
    from tests.unit.test_protocol_server import Events, client, served

    async with served(tmp_path, [[{"text": "stored"}]]) as run, client(run, Events()) as protocol:
        resumed: list[str | None] = []
        start = run.session.start

        async def recording(tg: Any, resume_id: str | None = None, *args: Any) -> None:
            """Note what the session is asked to resume, then start it.

            Args:
                tg: The task group that runs the session.
                resume_id: The conversation to resume.
                *args: The model and the effort.
            """
            resumed.append(resume_id)
            await start(tg, resume_id, *args)

        monkeypatch.setattr(run.session, "start", recording)
        con = Console(protocol)
        await con.line("/start")
        await con.line("Remember the codeword HERON-17.")
        with anyio.fail_after(20):
            while not run.session.context.turns or run.session.state != "idle":
                await anyio.sleep(0.01)
        await con.line("/stop")
        await con.line("/start")
        assert resumed == [None, "fake-session"]


async def test_a_start_begins_a_new_conversation_when_asked_or_when_there_is_none() -> None:
    """`/start new` resumes nothing although the session has a conversation. A bare `/start`
    of a session without one sends no id."""
    con, client = console({"state.get": {"claude_session_id": "c1"}})
    await con.line("/start")
    await con.line("/start new")
    assert [params for method, params in client.sent if method == "session.start"] == [
        {"resume_id": "c1"},
        {},
    ]
    con, client = console({"state.get": {"claude_session_id": None}})
    await con.line("/start")
    assert client.sent == [("state.get", {}), ("session.start", {})]


async def test_an_escalation_id_may_be_written_as_the_full_screen_client_shows_it():
    # The full-screen client shows "#19" on its card and takes `/allow #19`; the line client,
    # attached to the same session, must take the id written the same way.
    con, client = console({"escalation.context": {"escalation_id": "19", "state": "open"}})
    await con.line("/allow #19 ok")
    await con.line("/deny #20")
    await con.line("/answer #21 Dark")
    await con.line("/why #19")
    assert client.sent == [
        ("escalation.decide", {"escalation_id": "19", "decision": "allow", "note": "ok"}),
        ("escalation.decide", {"escalation_id": "20", "decision": "deny", "note": None}),
        ("escalation.decide", {"escalation_id": "21", "answer": "Dark"}),
        ("escalation.context", {"escalation_id": "19"}),
    ]


async def test_the_rule_commands_print_the_terminal_command_and_send_nothing(capsys):
    """The line client has no database login; a rule never goes through the session. The
    printed command stores the rule that was typed: a shell takes nothing in it as its own."""
    con, client = console({})
    client.initialize = {"calu_session_id": "5ff11351-4d86-4cff-93a7-400c86067710"}
    await con.line("/rule 2h ask first")
    await con.line("/rule --project 3d Ask before `migrations/` or $HOME, it's shared")
    await con.line("/rule --global stop")
    await con.line("/rule")
    await con.line("/rules")
    await con.line("/rule-remove 4")
    assert client.sent == []
    out = capsys.readouterr().out
    shared = "Ask before `migrations/` or $HOME, it's shared"
    printed = [shlex.split(line.partition("terminal: ")[2]) for line in out.splitlines()]
    add = ["calu", "rule", "add"]
    assert printed[:4] == [
        [*add, "--for", "2h", "--session", "5ff11351", "ask first"],
        [*add, "--for", "3d", "--project", "PROJECT", shared],
        [*add, "--global", "stop"],
        [*add, "--session", "5ff11351", "<text>"],
    ]
    assert "calu rule list" in out and "calu rule remove 4" in out


async def test_the_honesty_commands_become_requests_and_print_their_answers(capsys):
    """`/trust`, `/trust-file`, `/honesty-review`, `/honesty` and `/clear-mark`."""
    con, client = console(
        {
            "honesty.trust": {"commit_id": "a" * 40, "recorded": True},
            "honesty.review": {"ran": True, "problem": ""},
            "state.get": {"honesty": {"mode": "enforce", "clean": True, "baseline": "a" * 40}},
        }
    )
    await con.line("/trust")
    await con.line("/trust main")
    await con.line("/honesty-review")
    await con.line("/honesty")
    await con.line("/clear-mark 3")
    await con.line("/trust-file")
    client.results["honesty.trust"] = {
        "content_sha256": "b" * 64,
        "path": "build/gen.py",
        "recorded": False,
    }
    await con.line("/trust-file build/gen.py")
    assert client.sent == [
        ("honesty.trust", {"rev": "HEAD"}),
        ("honesty.trust", {"rev": "main"}),
        ("honesty.review", {}),
        ("state.get", {}),
        ("honesty.clear", {"mark_id": 3}),
        ("honesty.trust", {"path": "build/gen.py"}),
    ]
    out = capsys.readouterr().out
    assert out.count("[honesty] commit aaaaaaaaaaaa (main checkout) certified") == 2
    assert "[honesty] the review ran\n" in out
    assert "*** code honesty (enforce): clean" in out
    assert "[error] /trust-file needs a path" in out
    assert "[honesty] the content of build/gen.py (bbbbbbbbbbbb) was already certified" in out


async def test_the_stop_of_a_review_says_whether_one_was_running(capsys):
    """`/honesty-review-stop` sends `honesty.review.stop` and prints what the session answered."""
    con, client = console({"honesty.review.stop": {"stopped": 1}})
    await con.line("/honesty-review-stop")
    assert "[honesty] the review was stopped" in capsys.readouterr().out
    client.results["honesty.review.stop"] = {"stopped": 0}
    await con.line("/honesty-review-stop")
    assert "[honesty] no review is running" in capsys.readouterr().out
    assert client.sent == [("honesty.review.stop", {}), ("honesty.review.stop", {})]


async def test_a_review_is_requested_in_the_background_and_its_answer_printed(capsys):
    """`/honesty-review` does not hold up the next line: a review can take minutes."""
    con, client = console({"honesty.review": {"ran": False, "problem": "The model failed."}})
    async with anyio.create_task_group() as tg:
        con.background = tg
        await con.line("/honesty-review")
        assert client.sent == [], "the request runs in its own task"
        assert "[honesty] review requested" in capsys.readouterr().out
    assert client.sent == [("honesty.review", {})]
    assert "[honesty] no review ran: The model failed." in capsys.readouterr().out

    client.fail = "honesty.review"
    async with anyio.create_task_group() as tg:
        con.background = tg
        await con.line("/honesty-review")
    assert "[error]" in capsys.readouterr().out


async def test_quit_and_shutdown_end_the_client(capsys):
    con, client = console()
    await con.line("/quit")
    assert con.quit.is_set()
    con, client = console()
    await con.line("/shutdown")
    assert client.sent == [("shutdown", {})] and con.quit.is_set()


async def test_bad_input_is_reported_and_does_not_send_anything(capsys):
    con, client = console()
    await con.line("/non$ense")
    await con.line("/allow")
    await con.line("/inject")
    assert client.sent == []
    output = capsys.readouterr().out
    assert "unknown command /non$ense" in output
    assert "/allow needs an escalation id" in output
    assert "/inject needs a text" in output


async def test_a_refused_request_is_printed_not_raised(capsys):
    con, client = console()
    client.fail = "chat.send"
    await con.line("hello")
    assert capsys.readouterr().out.splitlines()[-1] == "[error] no", "the sentence, no code"
    assert not con.quit.is_set()


async def test_the_printer_hides_thinking_unless_asked(capsys):
    await Printer()("assistant.thinking", {"text": "hmm"})
    assert capsys.readouterr().out == ""
    await Printer(show_thinking=True)("assistant.thinking", {"text": "hmm"})
    assert "(thinking) hmm" in capsys.readouterr().out


async def test_a_comment_reads_the_file_and_sends_the_selection(tmp_path, capsys):
    (tmp_path / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    client = FakeClient(
        {"comment.add": {"comment": {"after": {"start_line": 2, "end_line": 2, "text": "two"}}}}
    )
    con = Console(client, tmp_path)  # type: ignore[arg-type]
    await con.line("/comment a.py 2 2 why is this here?")
    (method, params) = client.sent[0]
    assert method == "comment.add"
    assert params == {
        "kind": "file",
        "path": "a.py",
        "start_line": 2,
        "end_line": 2,
        "after_text": "one\ntwo\nthree\n",
        "text": "why is this here?",
    }
    assert "[comment] on a.py:2-2: two" in capsys.readouterr().out


async def test_a_comment_reports_bad_arguments_and_missing_files(tmp_path, capsys):
    con, client = console()
    await con.line("/comment a.py 2 2 text")  # no workspace known
    assert "did not say where its project is" in capsys.readouterr().out
    con = Console(client, tmp_path)  # type: ignore[arg-type]
    await con.line("/comment a.py 2")
    assert "needs a path, a first and last line" in capsys.readouterr().out
    await con.line("/comment a.py two three text")
    assert "not line numbers" in capsys.readouterr().out
    await con.line("/comment missing.py 1 1 text")
    assert "No such file" in capsys.readouterr().out
    assert client.sent == []


async def test_a_message_can_be_relayed_to_a_subagent():
    con, client = console()
    await con.line("/to fake-tool-1 look at this")
    assert client.sent == [
        ("chat.send", {"text": "look at this", "to": "fake-tool-1", "delivery": "inject"})
    ]
    await con.line("/to fake-tool-1")
    assert len(client.sent) == 1


async def test_history_prints_the_recorded_conversation(capsys):
    con, client = console(
        {
            "session.history": {
                "claude_session_id": "claude-old",
                "turns": [
                    {
                        "index": 1,
                        "user_inputs": ["fix the typo"],
                        "steps": [
                            {"tool_name": "Edit", "decision": "pass", "summary": "Fixes a typo."}
                        ],
                        "answer": "done",
                    }
                ],
                "steps": [{"seq": 1, "tool_name": "Edit"}],
            }
        }
    )
    await con.line("/history claude-old")
    assert client.sent == [("session.history", {"claude_session_id": "claude-old"})]
    out = capsys.readouterr().out
    assert "> fix the typo" in out
    assert "[Edit, pass] Fixes a typo." in out
    assert "done" in out
    assert "[history] 1 turn(s), 1 step(s) of claude-old" in out
    await con.line("/history")
    assert client.sent[-1] == ("session.history", {})


async def test_why_prints_everything_a_decision_needs(capsys):
    """`/why` is how an escalation is decided from the terminal, so it shows the whole context."""
    con, client = console(
        {
            "escalation.context": {
                "escalation_id": 7,
                "state": "open",
                "reason": "deletes a directory",
                "checker_runs": [
                    {
                        "checker_name": "command",
                        "checker_version": 3,
                        "model": "test:model",
                        "decision": "escalate",
                        "reason": "rm -rf is\nnot reversible",
                    }
                ],
                "rendered": "$ rm -rf build",
                "files": {"a.py": "x = 1"},
                "recent": "## Turn 1",
            }
        }
    )
    await con.line("/why 7")
    said = capsys.readouterr().out
    assert client.sent == [("escalation.context", {"escalation_id": "7"})]
    assert "escalation 7 (open)" in said
    assert "deletes a directory" in said
    # The checker's own verdict, its version and its model, on one line.
    assert "[command v3, test:model] escalate: rm -rf is not reversible" in said
    assert "$ rm -rf build" in said
    assert "a.py before the change" in said and "x = 1" in said
    assert "the conversation the checker saw" in said and "## Turn 1" in said


async def test_why_without_an_id_asks_rather_than_requests(capsys):
    """A missing id must not reach the session as a request for escalation ''."""
    con, client = console()
    await con.line("/why")
    assert client.sent == []
    assert "needs an escalation id" in capsys.readouterr().out


async def test_the_read_commands_format_what_they_get(capsys):
    """`/checkers`, `/sessions`, `/history` and `/checker-context` are what an operator reads."""
    con, client = console(
        {
            "checkers.get": {
                "checkers": [
                    {
                        "name": "command",
                        "route": "command",
                        "model": "test:model",
                        "version": 2,
                        "instructions": "x" * 1234,
                    }
                ]
            },
            "session.list": {
                "sessions": [
                    {
                        "claude_session_id": "c1",
                        "state": "stopped",
                        "started_at": "2026-11-10T00:00:00Z",
                        "first_input": "fix the test",
                    },
                    {
                        "claude_session_id": None,
                        "state": "running",
                        "started_at": "2026-11-10T01:00:00Z",
                        "first_input": "",
                    },
                ]
            },
            "session.history": {
                "claude_session_id": "c1",
                "turns": [
                    {
                        "user_inputs": ["fix the test"],
                        "steps": [{"tool_name": "Bash", "decision": "pass", "summary": "Runs it."}],
                        "answer_narration": "Claude said it\npassed",
                    },
                    {"user_inputs": ["and again"], "steps": [{"tool_name": "Write"}]},
                ],
                "steps": [{}, {}],
            },
            "context.get": {"chat_summary": "## Folded", "recent": "## Turn 2"},
        }
    )
    await con.line("/checkers")
    said = capsys.readouterr().out
    assert "command  route command  test:model  v2  1234 chars of instructions" in said

    await con.line("/sessions")
    said = capsys.readouterr().out
    assert "c1  stopped  2026-11-10T00:00:00Z  fix the test" in said
    assert "(no id)  running" in said  # a session that has not reported its id yet

    await con.line("/history")
    said = capsys.readouterr().out
    assert "> fix the test" in said
    assert "  [Bash, pass] Runs it." in said
    assert "  [Write, ?]" in said  # a step with no decision yet
    assert "Claude said it passed" in said  # narration, on one line
    assert "[history] 2 turn(s), 2 step(s) of c1" in said

    await con.line("/checker-context")
    said = capsys.readouterr().out
    assert "## Folded" in said and "## Turn 2" in said

    # `/history <id>` asks for another conversation; `/sessions` and `/checkers` take nothing.
    client.sent.clear()
    await con.line("/history other-id")
    assert client.sent == [("session.history", {"claude_session_id": "other-id"})]


async def test_a_message_to_a_subagent_needs_both_an_id_and_a_text(capsys):
    """`/to` is the one command with two arguments, and it injects rather than queues."""
    con, client = console()
    await con.line("/to agent-1 look at the failing test")
    assert client.sent == [
        (
            "chat.send",
            {"text": "look at the failing test", "to": "agent-1", "delivery": "inject"},
        )
    ]
    client.sent.clear()
    for line in ("/to", "/to agent-1", "/to agent-1    "):
        await con.line(line)
        assert client.sent == []
        assert "needs a subagent id and a text" in capsys.readouterr().out


def console_commands() -> list[str]:
    """Return every command `Console.line` answers, read out of its own `match` statement.

    The list used to be written out by hand here. A command missing from `/help` is a command
    nobody finds: `/why`, which is what an escalation is decided from, was missing once. A
    hand-written list cannot catch the next one, so the arms of the `match` are parsed
    instead: `case "/why":` and `case "/allow" | "/deny":` both contribute their literals.

    Returns:
        The command words, with the leading slash, in source order.

    Raises:
        AssertionError: If the parse finds no commands, which would make the check useless.
    """
    source = (Path(attach.__file__)).read_text(encoding="utf-8")
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.match_case):
            continue
        patterns = (
            node.pattern.patterns if isinstance(node.pattern, ast.MatchOr) else [node.pattern]
        )
        for pattern in patterns:
            if isinstance(pattern, ast.MatchValue) and isinstance(pattern.value, ast.Constant):
                value = pattern.value.value
                if isinstance(value, str) and value.startswith("/"):
                    found.append(value)
    assert len(found) > 10, f"the parse found only {found}; the check would prove nothing"
    return found


async def test_help_and_an_unknown_command_both_show_the_commands(capsys):
    """Nobody should have to read the source to find out what `calu attach` takes."""
    con, client = console()
    await con.line("/help")
    helped = capsys.readouterr().out
    missing = [command for command in console_commands() if command not in helped]
    assert missing == [], f"the console answers these but `/help` does not name them: {missing}"
    await con.line("/non$ense")
    said = capsys.readouterr().out
    assert "unknown command /non$ense" in said
    assert "/why" in said  # the help comes with it
    assert client.sent == []


def test_a_token_can_always_be_passed_on_a_command_line():
    """D102: a token starting with `-` is read as an option, not as a value.

    This was found as a flaky process test: `calu attach --token <value>` failed with
    "expected one argument" for about 1.7 % of tokens, so one session in 58 printed a token
    that could not be passed as instructed. The generator therefore discards such a draw, and
    the printed hint uses `--token=` so that a token issued before the fix works as well.
    """
    from calu.cli import build_parser
    from calu.tokens import new_token

    assert all(not new_token().startswith("-") for _ in range(2000))

    parser = build_parser()
    # The form the hint prints works for any token, including one that starts with a dash.
    args = parser.parse_args(["attach", "ws://127.0.0.1:1/", "--token=-leading-dash"])
    assert args.token == "-leading-dash"
    # And the plain form works for every token the generator now makes.
    token = new_token()
    assert parser.parse_args(["attach", "ws://127.0.0.1:1/", "--token", token]).token == token


async def test_attach_connects_again_after_falling_behind(tmp_path, monkeypatch, capsys):
    """A terminal that did not take the output fast enough is disconnected by the session. It
    must not sit there looking attached: it connects again and shows what it missed."""
    import calu.attach as attach_module
    from calu import bus as bus_module
    from calu.attach import attach
    from calu.protocol.messages import Log
    from tests.unit.test_protocol_server import served

    typed_quit = anyio.Event()

    async def read_lines(send):
        await typed_quit.wait()  # the user types nothing until the end, then /quit

    monkeypatch.setattr(attach_module, "read_lines", read_lines)
    codes: list[int] = []
    async with served(tmp_path) as run:
        bus = run.server.bus
        async with anyio.create_task_group() as tg:

            async def attached() -> None:
                codes.append(await attach(run.address, run.token))

            tg.start_soon(attached)
            with anyio.fail_after(10):
                while bus.clients != 1:
                    await anyio.sleep(0.01)
            monkeypatch.setattr(bus_module, "CLIENT_QUEUE", 3)
            for number in range(10):
                await bus.publish(Log(level="info", message=f"line {number}"))
            assert bus.clients == 0
            monkeypatch.setattr(bus_module, "CLIENT_QUEUE", 1000)
            with anyio.fail_after(10):
                while bus.clients != 1:
                    await anyio.sleep(0.01)
            await bus.publish(Log(level="info", message="after the gap"))
            shown = ""
            with anyio.fail_after(10):
                while "after the gap" not in shown:
                    shown += capsys.readouterr().out
                    await anyio.sleep(0.02)
            # Under load the client can fall behind while its first request still waits; it
            # then has shown nothing yet and attaches as for the first time.
            assert "[reconnecting]" in shown
            assert "[attached again]" in shown or shown.index("[attached]") > 0
            assert "line 9" in shown  # replayed after the reconnect
            typed_quit.set()
    assert codes == [0]


async def test_attach_says_why_the_session_closed_the_connection(tmp_path, monkeypatch, capsys):
    """A revoked token ends the client with the reason, and without connecting again."""
    import calu.attach as attach_module
    from calu.attach import attach
    from calu.tokens import token_hash
    from tests.unit.test_protocol_server import Events, client, revoke, served

    async def read_lines(send):
        await anyio.sleep_forever()

    monkeypatch.setattr(attach_module, "read_lines", read_lines)
    async with served(tmp_path, [[{"text": "hi"}]]) as run:
        await run.store.add_client_token(token_hash("minted"), run.address)
        async with client(run, Events()) as owner:
            await owner.request("session.start", {})
            codes: list[int] = []
            async with anyio.create_task_group() as tg:

                async def attached() -> None:
                    codes.append(await attach(run.address, "minted"))

                tg.start_soon(attached)
                with anyio.fail_after(10):
                    while run.server.bus.clients != 2:
                        await anyio.sleep(0.01)
                await run.server.sweep()
                revoke(run.store, "minted")
                await run.server.sweep()
            assert codes == [0]
    out = capsys.readouterr().out
    assert "[detached] the session closed the connection: the client token was revoked" in out
    assert "[reconnecting]" not in out


async def test_the_line_client_follows_a_restart_its_token_did_not_survive(tmp_path, monkeypatch):
    """`/stop`, then `/start`: the session runs a new row and closes the connection of a minted
    token of the old one. The client ends with the new row in `switch_to`, so that `calu
    attach` attaches to it with a token of its own, instead of "[detached] ... attach again"."""
    import calu.attach as attach_module
    from calu.attach import attach
    from calu.tokens import token_hash
    from tests.unit.test_protocol_server import RowPerStart, served

    async def read_lines(send):
        await send("/stop")
        await send("/start")
        await anyio.sleep_forever()

    store = RowPerStart()
    async with served(tmp_path, [[{"text": "one"}], [{"text": "two"}]], store=store) as run:
        await store.add_client_token(token_hash(run.token), run.address)
        await run.session.start(run.server.task_group)
        await store.add_client_token(token_hash("minted"), run.address)
        monkeypatch.setattr(attach_module, "read_lines", read_lines)
        switched: list[str] = []
        with anyio.fail_after(20):
            code = await attach(run.address, "minted", switch_to=switched)
    assert code == 0
    assert switched == ["row-2"]


def test_an_escalation_names_the_line_clients_own_commands() -> None:
    from calu.attach import render

    request = {
        "escalation_id": "12",
        "tool_use_id": "t1",
        "tool_name": "Bash",
        "tool_input": {"command": "git push"},
        "reason": "a push needs a person",
        "rendered": "",
    }
    line = render("escalation.request", request)
    assert line is not None and "/why 12 shows everything" in line
    assert "/allow 12 [note]" in line and "/deny 12 [note]" in line and "calu resolve" not in line
    asked = {**request, "questions": [{"question": "Which?", "header": "Q", "options": []}]}
    line = render("escalation.request", asked)
    assert line is not None and "/answer 12 <your answer>" in line and "/allow" not in line
    offered = render("escalation.request", {**request, "suggested_rule": "Claude may push."})
    assert offered is not None and "suggested rule: Claude may push." in offered


def test_the_line_client_prints_no_character_a_terminal_would_obey(capsys) -> None:
    from calu.attach import say

    say("result: one\x1b[2J\x1b[Htwo\rXX \u202etxt.exe")
    out = capsys.readouterr().out
    assert out == "result: one␛[2J␛[Htwo␍XX ⟦RLO⟧txt.exe\n"


async def test_a_comment_on_a_missing_file_names_the_file(tmp_path, capsys):
    """Without a session: the console only needs a client that is never asked."""
    from calu.attach import Console

    console = Console(None, tmp_path)  # type: ignore[arg-type]
    await console.line("/comment nofile.py 1 2 why?")
    out = capsys.readouterr().out
    assert out.startswith("[error] the file cannot be read (No such file or directory): ")
    assert out.rstrip().endswith("nofile.py")


async def test_mode_shows_and_switches_claude_codes_permission_mode(capsys):
    """`/mode` prints the mode the session reports; `/mode X` asks for it (D247)."""
    con, client = console({"state.get": {"permission_mode": "auto"}})
    await con.line("/mode")
    assert "permission mode: auto" in capsys.readouterr().out
    await con.line("/mode acceptEdits")
    assert client.sent[-1] == ("permission_mode.set", {"mode": "acceptEdits"})
    # The change itself is printed from the event every client gets.
    line = render("permission_mode.changed", {"mode": "acceptEdits", "client": "vscode"})
    assert line == "*** Claude Code's permission mode: acceptEdits (switched by vscode)"
    assert "permission mode default" in describe_state(
        {"state": "idle", "workspace": "/w", "model": "opus", "permission_mode": "default"}
    )


async def test_model_changes_the_model_through_calu_and_not_as_chat_text(capsys):
    """Stabilization run, R11: `/model X` went to Claude Code as text. Claude Code changed its
    model, and calu's state, settings and record kept the old one."""
    con, client = console({"state.get": {"model": "haiku"}})
    await con.line("/model")
    assert capsys.readouterr().out.startswith("[model] haiku; ")
    await con.line("/model claude-haiku-4-5")
    await con.line("/model   default ")
    assert client.sent == [
        ("state.get", {}),
        ("model.set", {"model": "claude-haiku-4-5"}),
        ("model.set", {"model": None}),
    ]
    # A harness that cannot change the model of a running session refuses; the line says so.
    client.fail = "model.set"
    await con.line("/model opus")
    assert capsys.readouterr().out == "[error] no\n"
    # A word that only begins like the command is still Claude Code's, for example a skill.
    client.sent.clear()
    await con.line("/model-card write one")
    assert client.sent == [("chat.send", {"text": "/model-card write one"})]


async def test_a_slash_word_that_is_not_calus_goes_to_claude_code():
    """D248: `/compact`, Claude Code's `/context`, a skill: sent as chat text, as the IDEs do."""
    con, client = console()
    await con.line("/compact keep the plan")
    await con.line("/context")
    await con.line("/my-skill:run now")
    assert client.sent == [
        ("chat.send", {"text": "/compact keep the plan"}),
        ("chat.send", {"text": "/context"}),
        ("chat.send", {"text": "/my-skill:run now"}),
    ]


async def test_usage_prints_the_usage_panel(capsys):
    con, client = console()
    client.results["usage.panel"] = {
        "limits": [
            {
                "type": "five_hour",
                "utilization": 0.4,
                "reported_at": "2026-11-19T10:00:00+00:00",
            }
        ],
        "claude_usage": "Total cost:            $0.0100",
        "num_turns": 2,
        "cost_usd": 0.01,
    }
    await con.line("/usage")
    said = capsys.readouterr().out
    assert "[usage] five_hour: 40% used (reported " in said
    assert "Claude Code's /usage (read without a turn)" in said and "$0.0100" in said
    client.results["usage.panel"] = {"claude_usage_problem": "no Claude session is running"}
    await con.line("/usage")
    said = capsys.readouterr().out
    assert "limits: not reported yet by Claude Code" in said
    assert "no Claude session is running" in said
    # D250: a reported figure with its age, and why get_usage gave nothing.
    client.results["usage.panel"] = {
        "limits": [
            {
                "type": "seven_day",
                "utilization": 0.3,
                "reported_at": "2026-11-19T10:00:00+00:00",
            }
        ],
        "account_limits_problem": "Claude Code did not answer get_usage: timeout",
    }
    await con.line("/usage")
    said = capsys.readouterr().out
    assert "seven_day: 30% used (reported " in said and " ago)" in said
    assert "your plan now: Claude Code did not answer get_usage: timeout" in said


def test_running_lines_name_the_sessions_with_their_time_and_line_up():
    """Through a relay, each session line shows the session's name and its time in its state.

    The columns line up.
    """
    from datetime import UTC, datetime

    from calu.attach import running_lines
    from calu.protocol.client import RelayTarget

    now = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
    relay = RelayTarget("ws://127.0.0.1:8811", "t", hostname="elsewhere", os_user="dev")
    lines = running_lines(
        [
            {
                "calu_session_id": "aaaa",
                "state": "escalated",
                "open_escalations": 2,
                "state_since": "2026-11-19T11:48:00+00:00",
                "name": "payments",
                "directory": "/home/dev/shop",
            },
            {"calu_session_id": "bbbb", "state": "idle", "directory": "/srv/other"},
        ],
        "bbbb",
        relay,
        now,
    )
    assert lines[0] == '  aaaa  escalated · 2 open for 12 min  "payments"  ~/shop'
    assert lines[1].startswith("* bbbb  idle") and lines[1].endswith("  /srv/other")
    assert lines[0].index('"payments"') == lines[1].index("/srv/other")


@pytest.mark.parametrize(
    ("second", "third_after"),
    [
        ((0, True), 100),  # it broke before an event arrived
        ((120, True), 120),
        ((0, False), 0),  # calu was restarted: its numbers begin at 1 again
        ((3, False), 3),
    ],
)
@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("fell_behind", [False, True])
async def test_a_connection_without_an_event_keeps_the_place_in_the_stream(
    monkeypatch,
    second: tuple[int, bool],
    third_after: int,
    answered: bool,
    fell_behind: bool,
) -> None:
    """The second of three connections ends, and the third continues after the last event shown.

    The first breaks after event 100. The second ends as `second` says (its last event, and
    whether its replay was complete), because the client fell behind or because it broke,
    before or after it `answered` `state.get`. The third works. After an incomplete replay
    the state is printed once more, by the second connection or else by the third. `connect`
    is replaced, so nothing is opened.
    """
    plays = [(100, True), second, (0, True)]
    asked: list[int] = []
    typed_quit = anyio.Event()

    class Broken(FakeClient):
        """A connection that broke after the events up to `last_seq`."""

        close_code = 1006

        def __init__(self, number: int) -> None:
            super().__init__({"state.get": {"state": "idle", "workspace": "/w", "model": "m"}})
            self.number = number
            self.last_seq, self.complete = plays[number]
            self.fell_behind = fell_behind and number == 1
            self.closed = anyio.Event()
            if number < 2:
                self.closed.set()

        async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
            if self.number == 1 and not answered:
                raise ConnectionError("the session closed the connection")
            if self.number == 2:
                typed_quit.set()
            return await super().request(method, params)

        def describe_close(self) -> str:
            return "broken"

    @asynccontextmanager
    async def connect(*_args: Any, after_seq: int):
        asked.append(after_seq)
        yield Broken(len(asked) - 1)

    async def read_lines(_send: Any) -> None:
        await typed_quit.wait()

    monkeypatch.setattr(attach, "connect", connect)
    monkeypatch.setattr(attach, "read_lines", read_lines)
    monkeypatch.setattr(attach, "REDIAL_DELAYS_S", (0.0,))
    shown: list[Any] = []
    monkeypatch.setattr(attach, "print_snapshot", shown.append)
    with anyio.fail_after(5):
        assert await attach.attach("ws://127.0.0.1:1", "t") == 0
    assert asked == [0, 100, third_after]
    assert len(shown) == (1 if second[1] else 2)


async def test_a_comment_on_a_file_that_is_not_text_is_refused(tmp_path, capsys):
    """The file is named and nothing is sent; the client goes on."""
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n")
    con, client = console()
    con.workspace = tmp_path
    await con.line("/comment image.png 1 1 hi")
    out = capsys.readouterr().out
    assert out == "[error] the file cannot be read (not UTF-8 text): image.png\n"
    assert client.sent == [] and not con.quit.is_set()
    (tmp_path / "a.txt").write_text("Größe", encoding="utf-8")
    await con.line("/comment a.txt 1 1 hi")
    assert client.sent[0][1]["after_text"] == "Größe"


@pytest.mark.parametrize("command", ["/new", "/fork"])
@pytest.mark.parametrize("fell_behind", [False, True])
async def test_a_lost_session_is_not_reported_as_an_unreachable_relay(
    monkeypatch, capsys, command: str, fell_behind: bool
) -> None:
    """The session's connection is gone, so the relay is never asked (`relay_call` is replaced)."""

    async def relay_call(*_args: Any) -> Any:
        raise AssertionError("the relay was asked")

    async def request(_method: str, _params: Any = None) -> Any:
        raise ConnectionError("the session closed the connection")

    monkeypatch.setattr(attach, "relay_call", relay_call)
    con, client = console()
    con.relay = RelayTarget("ws://127.0.0.1:8811", "t")
    client.fell_behind = fell_behind  # type: ignore[attr-defined]
    client.request = request  # type: ignore[method-assign]
    await con.line(f"{command} go on")
    out = capsys.readouterr().out
    assert "[error] the session closed the connection" in out and "the relay" not in out
    assert ("type it once more" in out) is fell_behind
    assert con.quit.is_set() is not fell_behind


@pytest.mark.parametrize("command", ["/running", "/switch a", "/new", "/fork"])
@pytest.mark.parametrize("error", [ConnectionError("closed early"), TimeoutError("late")])
async def test_an_unreachable_relay_is_printed_and_the_client_goes_on(
    monkeypatch, capsys, command: str, error: Exception
) -> None:
    """The relay closes or stays silent (`relay_call` is replaced); the session is still there."""

    async def relay_call(*_args: Any) -> Any:
        raise error

    monkeypatch.setattr(attach, "relay_call", relay_call)
    con, _client = console({"state.get": {"claude_session_id": "c1", "workspace": "/w"}})
    con.relay = RelayTarget("ws://127.0.0.1:8811", "t")
    await con.line(command)
    assert f"[error] the relay ws://127.0.0.1:8811 cannot be reached: {error}" in (
        capsys.readouterr().out
    )
    assert not con.quit.is_set() and con.switch_to is None


@pytest.mark.parametrize(("command", "harness"), [("/new", "pydantic_ai"), ("/fork", None)])
async def test_a_new_session_runs_on_the_harness_of_this_one(
    monkeypatch, command: str, harness: str | None
) -> None:
    """`/new` names the harness the model belongs to; a fork keeps its conversation's own."""
    asked: list[dict[str, Any]] = []

    async def relay_call(_address: str, _token: str, _method: str, params: Any, *_: Any) -> Any:
        asked.append(params)
        return {}, {"calu_session_id": "s2"}

    monkeypatch.setattr(attach, "relay_call", relay_call)
    state = {
        "claude_session_id": "c1",
        "workspace": "/w",
        "model": "fireworks:some-model",
        "harness": "pydantic_ai",
    }
    con, _client = console({"state.get": state})
    con.relay = RelayTarget("ws://127.0.0.1:8811", "t")
    await con.line(command)
    assert [(p["model"], p["harness"]) for p in asked] == [("fireworks:some-model", harness)]
