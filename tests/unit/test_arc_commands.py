"""ARC's three command grammars (`calu.arc.commands`): an agent's `/arc` lines, a person's
in a session's chat, and the IRC commands of an ARC client."""

import pytest

from calu.arc.commands import (
    Archive,
    Help,
    History,
    Info,
    Invite,
    Join,
    Kick,
    ListChannels,
    Part,
    Rename,
    Say,
    SetInfo,
    SetWake,
    Topic,
    Who,
    arc_lines,
    parse_arc,
    parse_client,
)
from calu.arc.model import ArcError


def test_arc_lines_are_found_at_the_start_of_a_line_outside_code_fences() -> None:
    text = (
        "I pushed the change.\n"
        "/arc #calu-dev I have pushed to main, consider pulling\n"
        "  /arc #calu-dev indented, so not a command\n"
        "Write `/arc list` to see them.\n"
        "```\n"
        "/arc #calu-dev inside a fence\n"
        "```\n"
        "~~~text\n"
        "/arc list\n"
        "```\n"  # another marker does not close a ~~~ fence
        "/arc who #calu-dev\n"
        "~~~\n"
        "/arcade is no command\n"
        "/arc\n"
        "/arc\tlist\n"
    )
    assert arc_lines(text) == ["#calu-dev I have pushed to main, consider pulling", "", "list"]
    assert arc_lines("") == [] and arc_lines("no command here") == []


def test_an_agent_posts_lists_and_asks_who() -> None:
    assert parse_arc("#Calu-Dev  pushed to main ", agent=True) == Say("#calu-dev", "pushed to main")
    assert parse_arc("list", agent=True) == ListChannels()
    assert parse_arc("who #calu-dev", agent=True) == Who("#calu-dev")
    assert parse_arc("who calu-dev", agent=True) == Who("#calu-dev")
    # A tab separates the words as a space does.
    assert parse_arc("#calu-dev\tpushed to main", agent=True) == Say("#calu-dev", "pushed to main")
    assert parse_arc("who\t#calu-dev", agent=True) == Who("#calu-dev")


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ("join #calu-dev", "only a person can join"),
        ("part #calu-dev", "only a person can part"),
        ("wake #calu-dev all", "only a person can wake"),
        ("kick #calu-dev frontend", "only a person can kick"),
        ("#calu-dev", "message for #calu-dev is missing"),
        ("", "/arc #channel your message"),
        ("hello everybody", "/arc #channel your message"),
        ("#bad!name hello", "no channel name"),
        ("list all", "/arc #channel your message"),
    ],
)
def test_an_agent_is_told_what_it_cannot_do(line: str, why: str) -> None:
    with pytest.raises(ArcError, match=why):
        parse_arc(line, agent=True)


def test_a_person_in_a_sessions_chat_also_manages_the_membership() -> None:
    assert parse_arc("join #calu-dev", agent=False) == Join("#calu-dev")
    assert parse_arc("join calu-dev as Backend wake all", agent=False) == Join(
        "#calu-dev", "backend", "all"
    )
    assert parse_arc("join #calu-dev wake off as api", agent=False) == Join(
        "#calu-dev", "api", "off"
    )
    assert parse_arc("part #calu-dev", agent=False) == Part("#calu-dev")
    assert parse_arc("wake #calu-dev mention", agent=False) == SetWake("#calu-dev", "mention")
    assert parse_arc("nick #calu-dev api", agent=False) == Rename("#calu-dev", "api")
    assert parse_arc("#calu-dev both of you: rebase", agent=False) == Say(
        "#calu-dev", "both of you: rebase"
    )
    assert parse_arc("list", agent=False) == ListChannels()
    for bad in ("join", "join #x as", "join #x loudly", "wake #x", "wake #x never", "nick #x", "x"):
        with pytest.raises(ArcError):
            parse_arc(bad, agent=False)


@pytest.mark.parametrize("agent", [True, False])
def test_direct_messages_and_information_in_an_arc_line(agent: bool) -> None:
    assert parse_arc("msg #calu-dev Frontend please rebase first", agent=agent) == Say(
        "#calu-dev", "please rebase first", to="frontend"
    )
    assert parse_arc("info #calu-dev @backend", agent=agent) == Info("#calu-dev", "backend")
    assert parse_arc('info set calu-dev {"task": "auth", "pr": 12}', agent=agent) == SetInfo(
        "#calu-dev", {"task": "auth", "pr": 12}
    )
    for line, why in (
        ("info set #calu-dev", "needs a channel and a JSON object"),
        ("info set #calu-dev not json", "no JSON"),
        ("info set #calu-dev [1, 2]", "JSON object"),
        ("msg #calu-dev backend", "/arc #channel"),
    ):
        with pytest.raises(ArcError, match=why):
            parse_arc(line, agent=agent)


@pytest.mark.parametrize("agent", [True, False])
def test_history_takes_a_channel_and_a_number_from_1_to_100(agent: bool) -> None:
    assert parse_arc("history #calu-dev", agent=agent) == History("#calu-dev", 20)
    assert parse_arc("history calu-dev 100", agent=agent) == History("#calu-dev", 100)
    for line in ("history #calu-dev 0", "history #calu-dev 101", "history #calu-dev many"):
        with pytest.raises(ArcError, match="from 1 to 100"):
            parse_arc(line, agent=agent)
    with pytest.raises(ArcError):
        parse_arc("history", agent=agent)


def test_a_client_has_msg_and_info() -> None:
    assert parse_client("/msg backend rebase first") == Say(None, "rebase first", to="backend")
    assert parse_client("/info @backend") == Info(None, "backend")
    assert parse_client('/info set {"away": true}') == SetInfo(None, {"away": True})
    assert parse_client('/info set backend {"task": "auth"}') == SetInfo(
        None, {"task": "auth"}, "backend"
    )
    for line in ("/msg backend", "/info set", "/info set backend", "/info a b", '/info set {"a"'):
        with pytest.raises(ArcError):
            parse_client(line)


def test_a_client_line_without_a_slash_posts_to_the_channel_in_view() -> None:
    assert parse_client("  hello all ") == Say(None, "hello all")
    assert parse_client("//usr/bin is a path") == Say(None, "/usr/bin is a path")
    assert parse_client("/me waves") == Say(None, "waves", me=True)
    with pytest.raises(ArcError, match="nothing to send"):
        parse_client("   ")


def test_a_client_has_ircs_commands() -> None:
    assert parse_client("/join #calu-dev") == Join("#calu-dev")
    assert parse_client("/join calu-dev as Kai") == Join("#calu-dev", "kai")
    assert parse_client("/part") == Part(None)
    assert parse_client("/leave #calu-dev") == Part("#calu-dev")
    assert parse_client("/who") == Who(None)
    assert parse_client("/who calu-dev") == Who("#calu-dev")
    assert parse_client("/names #calu-dev") == Who("#calu-dev")
    assert parse_client("/list") == ListChannels()
    assert parse_client("/topic release 0.2 this week") == Topic(None, "release 0.2 this week")
    assert parse_client("/topic") == Topic(None, "")
    assert parse_client("/nick kai2") == Rename(None, "kai2")
    assert parse_client("/invite 3f2a as backend wake all") == Invite("3f2a", "backend", "all")
    assert parse_client("/invite my-session") == Invite("my-session")
    assert parse_client("/kick @frontend") == Kick("frontend")
    assert parse_client("/wake backend off") == SetWake(None, "off", "backend")
    assert parse_client("/archive") == Archive(None)
    assert parse_client("/HELP") == Help() and parse_client("/?") == Help()


@pytest.mark.parametrize(
    "line",
    [
        "/join",
        "/join #x wake all",
        "/kick",
        "/kick a b",
        "/wake backend",
        "/wake backend loud",
        "/nick",
        "/me",
        "/invite",
        "/dance",
        "/who a b",
    ],
)
def test_a_client_refuses_what_it_does_not_know(line: str) -> None:
    with pytest.raises(ArcError):
        parse_client(line)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("````\n```\n/arc #x quoted\n```\n````\n/arc #x hi", ["#x hi"]),  # a longer fence
        ("```\n~~~\n/arc #x quoted\n```\n/arc #x hi", ["#x hi"]),  # another character
        ("```\n```text\n/arc #x quoted\n```\n/arc #x hi", ["#x hi"]),  # no fence with a text ends
        ("~~~~ a `b`\n/arc #x quoted\n~~~\n/arc #x quoted\n~~~~~ \n/arc #x hi", ["#x hi"]),
        ("```x``` is it\n/arc #x hi", ["#x hi"]),  # a code span opens no block
        ("```\n/arc #x never closed", []),
    ],
)
def test_a_fence_ends_only_with_a_fence_that_closes_it(text: str, found: list[str]) -> None:
    assert arc_lines(text) == found


@pytest.mark.parametrize("count", ["²", "③", "x", "-1", "101", "1" * 5000])
@pytest.mark.parametrize("agent", [True, False])
def test_a_history_refuses_what_is_no_number_it_allows(count: str, agent: bool) -> None:
    with pytest.raises(ArcError, match="from 1 to 100"):
        parse_arc(f"history #x {count}", agent=agent)
