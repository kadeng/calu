"""The page scripts of `calu web` (`calu.js`, `live.js`, `markdown.js`, `triage.js`, `arc.js`) in a
real browser.

The pages and scripts are the real ones. The tests script the answers of the JSON endpoints and
the messages of the live view's WebSocket, and replace the database queries of `calu.herd`. So
these tests need the browser, but no database and no session.
"""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

import calu.web.app as web_app
from calu import herd
from tests.browser.conftest import serve

pytestmark = [pytest.mark.browser, pytest.mark.anyio]

SESSION = "11111111-2222-3333-4444-555555555555"


class Fleet:
    """The scripted answers of `/api/sessions`: the test changes them between two polls."""

    def __init__(self) -> None:
        """Start with no session and nothing waiting."""
        self.sessions: list[dict[str, Any]] = []
        self.waiting = 0
        self.failing = False

    async def answer(self, route: Any) -> None:
        """Answer one poll with the present state, or with status 500 while `failing`."""
        if self.failing:
            await route.fulfill(status=500, body="")
            return
        await route.fulfill(json={"sessions": self.sessions, "waiting": self.waiting})


class Live:
    """The scripted server side of the live view's WebSocket."""

    def __init__(self) -> None:
        """Start without a connection."""
        self.socket: Any = None
        self.connections = 0
        self.received: list[dict[str, Any]] = []
        self.snapshot: dict[str, Any] = {
            "state": "running",
            "agents": [],
            "escalations": [],
            "auto_escalate": {},
        }

    def connected(self, socket: Any) -> None:
        """Take a connection of the page and attach it to the session of `snapshot`."""
        self.socket = socket
        self.connections += 1
        socket.on_message(lambda text: self.received.append(json.loads(text)))
        socket.send(json.dumps({"type": "snapshot", "snapshot": self.snapshot}))

    def event(self, method: str, **params: Any) -> None:
        """Send one event of the session to the page."""
        self.socket.send(json.dumps({"type": "event", "method": method, "params": params}))

    def sent(self, method: str) -> list[dict[str, Any]]:
        """The parameters of each request of one method that the page sent, in order."""
        return [m["params"] for m in self.received if m["method"] == method]

    def result(self, method: str, result: dict[str, Any]) -> None:
        """Send the result of one request of the page."""
        self.socket.send(json.dumps({"type": "result", "method": method, "result": result}))


@pytest.fixture
def fleet() -> Fleet:
    """The scripted fleet."""
    return Fleet()


@pytest.fixture
def live() -> Live:
    """The scripted live connection."""
    return Live()


@pytest.fixture
async def base(
    monkeypatch: pytest.MonkeyPatch, page: Any, fleet: Fleet, live: Live
) -> AsyncIterator[str]:
    """Serve the web interface with one running session and script what the page receives."""

    async def session(_db: Any, session_id: str) -> Any:
        """The one session."""
        return SimpleNamespace(
            id=session_id,
            name="scripted",
            hostname="box",
            os_user="ann",
            directory="/w",
            address="127.0.0.1:1",
            conversation_id="c-1",
            ended_at=None,
            stale=False,
        )

    async def fork_origin(_db: Any, _session_id: str) -> None:
        """The session is no fork."""

    monkeypatch.setattr(herd, "session", session)
    monkeypatch.setattr(herd, "fork_origin", fork_origin)
    await page.route("**/api/sessions", fleet.answer)
    await page.route_web_socket(lambda url: url.startswith("ws"), live.connected)
    app = web_app.create_app(db=object())  # type: ignore[arg-type]  # every query is faked
    async with serve(app) as address:
        yield address


async def attached(page: Any, base: str) -> None:
    """Open the live view and wait until it is attached."""
    await page.goto(f"{base}/sessions/{SESSION}/live")
    await page.wait_for_function("document.getElementById('note').textContent === 'attached'")


async def rendered(page: Any, source: str) -> str:
    """Return the HTML that `markdown.js` builds from a text."""
    return await page.evaluate(
        "(source) => { const box = document.createElement('div');"
        " box.append(window.caluMarkdown.render(source)); return box.innerHTML; }",
        source,
    )


BACKGROUND_TAB = """
Object.defineProperty(document, 'hidden', { get: () => true });
window.notified = [];
window.Notification = class {
  static permission = 'granted';
  constructor(title, options) { window.notified.push(options.body); }
};
"""
"""Makes the page a tab in the background whose notifications are permitted and recorded."""


async def test_an_escalation_after_an_empty_queue_is_notified_again(
    page: Any, base: str, fleet: Fleet
) -> None:
    """The count 1 -> 0 -> 1 is a rise: the second escalation needs its notification too."""
    await page.add_init_script(BACKGROUND_TAB)
    await page.clock.install()

    async def poll(waiting: int, badge: str) -> list[str]:
        """Let one poll answer with the count, and return the notifications so far."""
        fleet.waiting = waiting
        await page.clock.run_for(4000)
        await page.wait_for_function(
            f"document.getElementById('attention').textContent === '{badge}'"
        )
        return await page.evaluate("window.notified")

    await page.goto(f"{base}/sessions/{SESSION}/live")
    assert await poll(1, "1 waiting") == ["1 waiting"]
    assert await poll(0, "") == ["1 waiting"]
    assert await poll(1, "1 waiting") == ["1 waiting", "1 waiting"]
    assert await poll(2, "2 waiting") == ["1 waiting", "1 waiting", "2 waiting"]
    # A falling count that does not reach 0 is no news.
    assert await poll(1, "1 waiting") == ["1 waiting", "1 waiting", "2 waiting"]


async def test_a_failed_first_poll_does_not_notify_of_the_same_escalation_again(
    page: Any, base: str, fleet: Fleet
) -> None:
    """After a page load the count is 0 until a poll succeeds; that 0 is no empty queue."""
    await page.add_init_script(BACKGROUND_TAB)
    await page.add_init_script(
        "if (!sessionStorage.getItem('calu-waiting')) sessionStorage.setItem('calu-waiting', '1')"
    )
    await page.clock.install()
    fleet.failing = True
    async with page.expect_response("**/api/sessions"):
        await page.goto(f"{base}/sessions/{SESSION}/live")
    fleet.failing = False
    fleet.waiting = 1
    await page.clock.run_for(4000)
    await page.wait_for_function("document.getElementById('attention').textContent === '1 waiting'")
    assert await page.evaluate("window.notified") == []


async def test_the_jump_palette_chooses_only_among_the_rows_it_shows(
    page: Any, base: str, fleet: Fleet
) -> None:
    """The arrow keys stop at the last row shown, and Enter opens the highlighted one."""
    fleet.sessions = [
        {"id": f"s{n}", "name": f"n{n:02}", "where": "box:/w", "state": "idle", "url": f"/#s{n}"}
        for n in range(1, 16)
    ]
    fleet.waiting = 1
    await page.goto(f"{base}/sessions/{SESSION}/live")
    # The badge shows that the page has read the answer, and with it the sessions.
    await page.wait_for_function("document.getElementById('attention').textContent === '1 waiting'")
    await page.keyboard.press("Control+k")
    await page.wait_for_selector(".palette-row")
    assert await page.locator(".palette-row").count() == 12
    for _ in range(14):
        await page.keyboard.press("ArrowDown")
    assert await page.locator(".palette-row.chosen").inner_text() == "n12 · box:/w — idle"
    await page.keyboard.press("ArrowUp")
    assert await page.locator(".palette-row.chosen").inner_text() == "n11 · box:/w — idle"
    await page.keyboard.press("ArrowDown")

    async def opened(route: Any) -> None:
        """Answer for the page the palette opens."""
        await route.fulfill(body="opened")

    await page.route(f"{base}/", opened)
    async with page.expect_navigation():
        await page.keyboard.press("Enter")
    assert page.url == f"{base}/#s12"


async def test_a_side_question_can_be_asked_again_after_the_connection_dropped(
    page: Any, base: str, live: Live
) -> None:
    """The answer went to the connection that ended: the page must not wait for it for ever."""
    await attached(page, base)
    await page.fill("#side-text", "why this file?")
    await page.click("#side-ask")
    await page.wait_for_function(
        "document.getElementById('side-answers').textContent.includes('is answering')"
    )
    await live.socket.close()
    await page.wait_for_function(
        "document.getElementById('side-note').textContent ==="
        " 'not answered: the connection ended before the answer came'"
    )
    assert await page.inner_text("#side-answers") == ""
    assert await page.input_value("#side-text") == "why this file?"

    # The page attaches again by itself, and the question can be sent again.
    await page.wait_for_function("!document.getElementById('side-ask').disabled")
    assert live.connections == 2
    await page.click("#side-ask")
    await page.wait_for_function(
        "document.getElementById('side-answers').textContent.includes('is answering')"
    )
    live.result("side.ask", {"answer": "because of the test"})
    await page.wait_for_function(
        "document.getElementById('side-answers').textContent.includes('because of the test')"
    )
    asked = [sent["params"]["question"] for sent in live.received if sent["method"] == "side.ask"]
    assert asked == ["why this file?", "why this file?"]


async def test_only_a_wait_for_a_decision_is_shown_as_held(
    page: Any, base: str, live: Live
) -> None:
    """A step also waits for a pause or a spectator. No decision ends that wait, so the page
    shows the session's own reason."""
    await attached(page, base)
    paused = "Bash of the main agent waits: the session is paused until 14:05"
    watched = "Edit of subagent a1 waits: a spectator shows the diffs first"
    live.event("log", level="info", message=paused)
    live.event("log", level="info", message=watched)
    for who in ("the main agent", "subagent a1"):
        live.event(
            "log",
            level="info",
            message=f"Bash of {who} waits: escalation 4 and an escalation that is being opened is "
            "not decided yet, and no further step is approved until then",
        )
    await page.wait_for_function("document.querySelectorAll('#stream .held').length === 2")
    assert await page.locator("#stream .log.info .body").all_inner_texts() == [
        f"info: {paused}",
        f"info: {watched}",
    ]


async def test_the_live_view_says_that_nothing_is_enforced_without_checkers(
    page: Any, base: str, live: Live
) -> None:
    """At the level Unchecked the page showed "Code honesty (enforce)" and named a checker."""
    live.snapshot |= {
        "auto_escalate": {"unchecked": True},
        "honesty": {"mode": "enforce", "clean": False, "unreviewed_count": 1},
        "capabilities": {"own_approval": False},
    }
    await attached(page, base)
    assert await page.text_content("#honesty h3") == (
        "Code honesty (enforce): not clean. The level Unchecked does not enforce it."
    )
    assert "calu's rules are off. The agent has no approval" in await page.inner_text("#level-note")
    live.event(
        "check.result",
        route="command",
        decision="PASS",
        judged=False,
        step_summary="ran the tests",
        reason="No checker ran.",
    )
    await page.wait_for_selector("#stream .check")
    assert await page.text_content("#stream .check") == (
        "UNJUDGED command step: ran the tests No checker ran."
    )
    # A question is for the person, and the tool policy is no checker either.
    for route, decision in (("question", "ESCALATE"), ("deny", "DENY"), ("subagent", "PASS")):
        live.event("check.result", route=route, decision=decision, step_summary="S", judged=True)
    await page.wait_for_function("document.querySelectorAll('#stream .check').length === 4")
    shown = await page.locator("#stream .check").all_text_contents()
    assert [text.strip() for text in shown[1:]] == [
        "ESCALATE question for you: S",
        "DENY rule: S",
        "PASS subagent checker: S",
    ]
    # Another level, chosen in any client: the mode is enforced again.
    live.event("auto_escalate.changed", settings={"edits": True})
    await page.wait_for_function("document.getElementById('level-note').hidden")
    assert await page.text_content("#honesty h3") == "Code honesty (enforce): not clean"
    live.event("check.result", route="command", decision="PASS", step_summary="listed files")
    await page.wait_for_function("document.querySelectorAll('#stream .check').length === 5")
    assert "command checker: listed files" in await page.inner_text("#stream")


QUESTION = {"question": "Which greeting?", "header": "Greeting", "options": [{"label": "Hi"}]}


@pytest.mark.parametrize(
    ("unchecked", "questions", "link", "calls"),
    [
        (True, [QUESTION], "the step and what led to it", ["the call in full"]),
        (False, [QUESTION], "the step and what led to it", ["the call in full"]),
        (True, [], "the step and what led to it", []),
        (False, [], "what the checker saw", []),
    ],
    ids=["question-unchecked", "question", "rule-unchecked", "checked"],
)
async def test_a_card_names_a_checker_only_if_one_saw_the_step(
    page: Any,
    base: str,
    live: Live,
    unchecked: bool,
    questions: list[dict[str, Any]],
    link: str,
    calls: list[str],
) -> None:
    """A question's card at the level Unchecked said "what the checker saw". Both the cards of
    the first snapshot and those that arrive later are looked at."""
    request = {"tool_name": "Bash", "reason": "r", "rendered": "R", "questions": questions}
    live.snapshot |= {
        "state": "escalated",
        "auto_escalate": {"unchecked": unchecked},
        "escalations": [{**request, "escalation_id": "7", "tool_use_id": "t7"}],
    }
    await attached(page, base)
    live.event("escalation.request", **request, escalation_id="8", tool_use_id="t8")
    await page.wait_for_selector("[data-escalation='8']")
    for number in ("7", "8"):
        card = page.locator(f"[data-escalation='{number}']")
        assert await card.locator("a").all_text_contents() == [link]
        assert await card.locator("summary").all_text_contents() == calls


@pytest.mark.parametrize("judged", [True, False])
async def test_the_page_of_an_escalation_names_a_checker_only_if_one_ran(
    page: Any, base: str, monkeypatch: pytest.MonkeyPatch, judged: bool
) -> None:
    """The link of a question's card leads to this page."""
    row = herd.EscalationRow(
        id=7,
        session_id=SESSION,
        state="open",
        reason="The agent asks.",
        created_at=datetime(2026, 12, 24, tzinfo=UTC),
        rendered="R",
        hostname="box",
        directory="/w",
    )
    run = SimpleNamespace(
        checker_name="command", checker_version=1, model="m", decision="ESCALATE", reason="r"
    )

    async def escalation(_db: Any, _number: int) -> herd.EscalationRow:
        """The one escalation."""
        return row

    async def context(_db: Any, _number: int) -> dict[str, Any]:
        """What was stored with it."""
        return {"recent": "User: hello"}

    async def runs(_db: Any, _number: int) -> list[Any]:
        """The checkers that judged the step."""
        return [run] if judged else []

    monkeypatch.setattr(herd, "escalation", escalation)
    monkeypatch.setattr(herd, "escalation_context", context)
    monkeypatch.setattr(herd, "escalation_runs", runs)
    await page.goto(f"{base}/escalations/7")
    assert await page.locator("h2").all_text_contents() == (
        [
            "What the checkers decided",
            "The step, as the checker saw it",
            "The conversation the checker had",
        ]
        if judged
        else ["The step", "The conversation before it"]
    )


async def test_the_live_view_of_claude_code_names_its_own_decision(
    page: Any, base: str, live: Live
) -> None:
    """Claude Code judges a call itself; a mode that only records is not called unenforced."""
    live.snapshot |= {
        "auto_escalate": {"unchecked": True},
        "honesty": {"mode": "track", "clean": True},
        "capabilities": {"own_approval": True},
    }
    await attached(page, base)
    assert "calu's rules are off. The agent decides by itself" in await page.inner_text(
        "#level-note"
    )
    assert await page.text_content("#honesty h3") == "Code honesty (track): clean"


async def test_an_empty_text_has_no_lines_in_a_diff(page: Any, base: str, live: Live) -> None:
    """A new file removes nothing and an emptied one adds nothing, with and without a newline
    at the end; a file that only loses its final newline still shows a change."""
    await attached(page, base)
    changes = [
        ("", "a", "x: 0 line(s) removed, 1 added (new file)", "+ a\n"),
        ("", "a\nb\n", "x: 0 line(s) removed, 2 added (new file)", "+ a\n+ b\n"),
        ("", "\n", "x: 0 line(s) removed, 1 added (new file)", "+ \n"),
        ("a", "", "x: 1 line(s) removed, 0 added", "- a\n"),
        ("a\nb\n", "", "x: 2 line(s) removed, 0 added", "- a\n- b\n"),
        ("a\nb\n", "a\nc\n", "x: 1 line(s) removed, 1 added", "  a\n- b\n+ c\n  \n"),
        ("a\n", "a", "x: 1 line(s) removed, 0 added", "  a\n- \n"),
    ]
    for before, after, _summary, _body in changes:
        live.event("edit.diff", path="x", before=before, after=after)
    await page.wait_for_function(
        f"document.querySelectorAll('#stream .diff').length === {len(changes)}"
    )
    shown = await page.evaluate(
        "() => [...document.querySelectorAll('#stream .diff')].map((row) =>"
        " [row.querySelector('summary').textContent, row.querySelector('pre').textContent])"
    )
    assert shown == [[summary, body] for _before, _after, summary, body in changes]


async def test_the_recorded_turns_are_described_as_they_are_shown(
    page: Any, base: str, live: Live
) -> None:
    """The page shows how many tool calls a turn had, and its note promises no more."""
    await attached(page, base)
    turn = {"index": 1, "ended_at": "2026-12-01", "user_inputs": ["go"], "steps": [{}, {}]}
    live.result("session.history", {"turns": [turn]})
    await page.wait_for_selector("#earlier .earlier-turn", state="attached")
    text = await page.evaluate("document.getElementById('earlier').textContent")
    assert "2 tool calls" in text
    assert "your messages, the number of tool calls and the agent's answer" in text


@pytest.mark.parametrize(
    ("opening", "language"),
    [
        ("```c#", "c#"),
        ('```python title="x"', "python"),
        ("~~~ objective-c++ `x`", "objective-c++"),
        ("```", None),
    ],
)
async def test_a_fence_with_any_text_after_it_opens_a_code_block(
    page: Any, base: str, opening: str, language: str | None
) -> None:
    """The text after an opening fence is free; a fence that is not recognised would turn the
    code into prose and the prose after it into code."""
    await attached(page, base)
    source = f"{opening}\nint x;\n{opening[:3]}\nafter **b**"
    attribute = f' data-language="{language}"' if language else ""
    assert await rendered(page, source) == (
        f"<pre><code{attribute}>int x;</code></pre><p>after <strong>b</strong></p>"
    )


async def test_backticks_that_close_on_their_line_open_no_code_block(page: Any, base: str) -> None:
    """Three backticks can also mark inline code; the next line is prose then."""
    await attached(page, base)
    assert await rendered(page, "```a b``` c\nafter") == ("<p><code>a b</code> c</p><p>after</p>")


async def test_a_numbered_list_keeps_its_numbers_across_blank_lines_and_code(
    page: Any, base: str
) -> None:
    """A later "step 3" in the text must fit the number the page shows."""
    await attached(page, base)
    starts = (
        "(source) => { const box = document.createElement('div');"
        " box.append(window.caluMarkdown.render(source));"
        " return [...box.querySelectorAll('ol, ul')].map((list) =>"
        " [list.tagName, list.start ?? null, list.children.length]); }"
    )
    source = "1. a\n\n2. b\n```\ncode\n```\n3) c\n4) d\n\n- e"
    assert await page.evaluate(starts, source) == [
        ["OL", 1, 1],
        ["OL", 2, 1],
        ["OL", 3, 2],
        ["UL", None, 1],
    ]


async def test_a_stopped_session_resumes_its_conversation_or_begins_a_new_one(
    page: Any, base: str, live: Live
) -> None:
    """As in the other clients, the first button goes on with the conversation (the owner,
    2026-12-26). It began a new one before, and said only "Start"."""
    conversation, later = (f"{n}2345678-0000-4000-8000-000000000000" for n in "12")
    live.snapshot |= {"state": "stopped", "conversation_id": conversation}
    await attached(page, base)
    assert await page.inner_text("#start") == "Resume the conversation"
    await page.click("#start")
    await page.click("#start-new")
    # The session is up again with another conversation, and stops: that one is resumed.
    live.event("session.state", state="running", session_id=later)
    await page.wait_for_function("document.getElementById('start').disabled")
    assert await page.is_disabled("#start-new")
    live.event("session.state", state="stopped", session_id=None)
    await page.wait_for_function("!document.getElementById('start').disabled")
    await page.click("#start")
    assert live.sent("session.start") == [{"resume_id": conversation}, {}, {"resume_id": later}]


async def test_a_session_without_a_conversation_offers_only_to_start(
    page: Any, base: str, live: Live
) -> None:
    """There is nothing to resume before the first conversation."""
    live.snapshot |= {"state": "stopped", "conversation_id": None}
    await attached(page, base)
    assert await page.inner_text("#start") == "Start"
    assert not await page.is_visible("#start-new")
    await page.click("#start")
    assert live.sent("session.start") == [{}]


async def test_start_opens_the_live_view_of_the_session_it_began(
    page: Any, base: str, live: Live
) -> None:
    """The page worked on the new session under the address of the one that had stopped."""
    live.snapshot |= {"state": "stopped", "auto_escalate": {"unchecked": True}}
    await attached(page, base)
    await page.click("#start")
    await page.wait_for_function("document.getElementById('note').textContent === 'attached'")
    live.result("session.start", {"conversation_id": None, "calu_session_id": SESSION})
    live.event("log", level="info", message="the same session: the page stays")
    await page.wait_for_function(
        "document.getElementById('stream').textContent.includes('the page stays')"
    )
    assert page.url == f"{base}/sessions/{SESSION}/live"
    began = "99999999-2222-3333-4444-555555555555"
    live.result("session.start", {"conversation_id": None, "calu_session_id": began})
    await page.wait_for_url(f"{base}/sessions/{began}/live")
    history = await page.get_attribute("a:has-text('recorded history')", "href")
    assert history is not None and history.endswith(f"/sessions/{began}")
    # The page of the new session shows the level from its first snapshot, without a reload.
    assert "Supervision level: Unchecked" in await page.inner_text("#level-note")


async def test_the_arc_page_shows_bidirectional_controls_as_signs(page: Any, base: str) -> None:
    """The page drew a line of a channel in another order than it was written."""
    line = {"at": "2026-12-23T10:00:00+00:00", "sender": "conv-a", "nick": "back\u202eend"}
    snapshot = {
        "enabled": True,
        "channel": "#dev",
        "topic": "to\u2066pic",
        "channels": [{"name": "#dev", "unread": 0}],
        "messages": [
            {**line, "id": 1, "kind": "say", "to": "", "text": "\u202eabc"},
            {**line, "id": 2, "kind": "join", "to": "", "text": "\u202djoined"},
        ],
        "members": [
            {
                "nick": "a\u200fb",
                "kind": "agent",
                "state": "idle",
                "where": "/w\u202e",
                "wake": "all",
            }
        ],
    }

    async def answer(route: Any) -> None:
        """Answer the page's poll with the snapshot."""
        await route.fulfill(json=snapshot)

    await page.route("**/api/arc*", answer)
    await page.goto(f"{base}/arc/dev")
    await page.wait_for_selector("#arc-messages li")
    messages = await page.locator("#arc-messages li").all_text_contents()
    assert messages[0].endswith("<back⟦RLO⟧end> ⟦RLO⟧abc")
    assert messages[1].endswith("* back⟦RLO⟧end ⟦LRO⟧joined")
    assert await page.text_content("#arc-topic") == "#dev: to⟦LRI⟧pic"
    assert await page.text_content("#arc-members") == "a⟦RLM⟧b idle/w⟦RLO⟧ · wake all"


async def test_triage_keeps_a_step_that_somebody_else_decided_until_the_person_goes_on(
    page: Any, base: str
) -> None:
    """The next step used to take its place under the pointer: a click then allowed the wrong
    one, and a half-typed note was gone."""
    waiting = [
        {
            "id": number,
            "where": f"box:/w{number}",
            "reason": f"step {number}",
            "rendered": f"./deploy.sh region-{number}",
            "session_url": "/",
            "created_at": "2026-12-27T12:00:00",
            "complete": True,
        }
        for number in (1, 2)
    ]
    answered: list[str] = []

    async def escalations(route: Any) -> None:
        """Answer a poll with what waits, and record a decision."""
        if route.request.method == "POST":
            answered.append(route.request.url)
            await route.fulfill(json={"ok": True})
            return
        await route.fulfill(json={"escalations": waiting})

    await page.route("**/api/escalations**", escalations)
    await page.goto(f"{base}/triage")
    await page.wait_for_selector("text=region-1")
    await page.fill("#note", "not on a Friday")
    waiting.pop(0)
    await page.wait_for_selector("text=decided elsewhere")
    assert "region-1" in await page.inner_text("#current")
    assert await page.input_value("#note") == "not on a Friday"
    allow = page.get_by_role("button", name="Allow (a)")
    assert await allow.is_disabled()
    await page.press("#note", "Escape")
    await page.keyboard.press("a")
    assert answered == []

    await page.get_by_role("button", name="Next").click()
    await page.wait_for_selector("text=region-2")
    await allow.click()
    with anyio.fail_after(5):
        while not answered:
            await anyio.sleep(0.05)
    assert answered[0].endswith("/2/resolve")


async def test_a_double_click_or_a_held_key_on_the_triage_page_decides_one_step(
    page: Any, base: str
) -> None:
    """After a decision the next step comes up under the pointer: the second click of a double
    click allowed it unseen, and so did the repeats of a key that is held down."""
    waiting = [
        {
            "id": number,
            "where": f"box:/w{number}",
            "reason": f"step {number}",
            "rendered": f"./deploy.sh region-{number}",
            "session_url": "/",
            "created_at": "2026-12-27T12:00:00",
            "complete": True,
        }
        for number in (1, 2, 3)
    ]
    answered: list[str] = []

    async def escalations(route: Any) -> None:
        """Answer a poll with what waits; a decision takes its step out."""
        if route.request.method == "POST":
            answered.append(route.request.url.split("/")[-2])
            waiting[:] = [entry for entry in waiting if str(entry["id"]) != answered[-1]]
            await route.fulfill(json={"ok": True})
            return
        await route.fulfill(json={"escalations": waiting})

    await page.route("**/api/escalations**", escalations)
    await page.goto(f"{base}/triage")
    await page.wait_for_selector("text=region-1")
    box = await page.get_by_role("button", name="Allow (a)").bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    await page.mouse.move(x, y)
    await page.mouse.down(click_count=1)
    await page.mouse.up(click_count=1)
    await page.wait_for_selector("text=region-2")
    under = "([x, y]) => document.elementFromPoint(x, y).textContent"
    assert await page.evaluate(under, [x, y]) == "Allow (a)", "the next step's button is there"
    await page.mouse.down(click_count=2)
    await page.mouse.up(click_count=2)
    await anyio.sleep(0.3)
    assert answered == ["1"]

    # The note has the focus, where a letter is text.
    await page.press("#note", "Escape")
    await page.keyboard.down("a")
    await page.wait_for_selector("text=region-3")
    await page.press("#note", "Escape")
    await page.keyboard.down("a")  # still held: the browser reports a repeat
    await anyio.sleep(0.3)
    assert answered == ["1", "2"]
    await page.keyboard.up("a")
    await page.keyboard.press("a")
    await page.wait_for_selector("text=Nothing is waiting")
    assert answered == ["1", "2", "3"]


async def test_a_letter_of_an_answer_does_not_skip_a_question_that_was_answered_elsewhere(
    page: Any, base: str
) -> None:
    """ "s" goes on to the next step, but not while it is typed into the answer's field."""
    question = {"question": "Which greeting?", "options": [{"label": "Hello"}]}
    waiting = [
        {
            "id": 1,
            "where": "box:/w",
            "reason": "a question",
            "questions": [question],
            "session_url": "/",
            "created_at": "2026-12-27T12:00:00",
            "complete": True,
        }
    ]
    await page.route(
        "**/api/escalations**", lambda route: route.fulfill(json={"escalations": waiting})
    )
    await page.goto(f"{base}/triage")
    await page.locator("input.own-answer").type("Good day")
    waiting.clear()
    await page.wait_for_selector("text=decided elsewhere")
    await page.locator("input.own-answer").type("s, sir")
    assert await page.input_value("input.own-answer") == "Good days, sir"
    await page.keyboard.press("Enter")
    assert "decided elsewhere" in await page.inner_text("#current")
    await page.locator("input.own-answer").evaluate("field => field.blur()")
    await page.keyboard.press("s")
    await page.wait_for_selector("text=Nothing is waiting")


async def test_arc_keeps_what_is_typed_while_a_line_is_on_its_way(page: Any, base: str) -> None:
    """The field was emptied when the answer came, with the next line already in it. The lines
    go out in their order. One that was refused comes back with those behind it."""
    channel = {"channel": "#dev", "topic": "", "enabled": True, "messages": [], "members": []}
    view = {**channel, "channels": [{"name": "#dev", "unread": 0}]}
    lines: list[str] = []

    async def line(route: Any) -> None:
        """Take a line after a delay; refuse "/nope"."""
        text = json.loads(route.request.post_data)["line"]
        await anyio.sleep(0.3)
        lines.append(text)
        refused = text == "/nope"
        body = (
            {"ok": False, "message": "no such command"}
            if refused
            else {"ok": True, "answer": "", "channel": "#dev"}
        )
        await route.fulfill(status=400 if refused else 200, json=body)

    await page.route("**/api/arc?**", lambda route: route.fulfill(json=view))
    await page.route("**/api/arc", lambda route: route.fulfill(json=view))
    await page.route("**/api/arc/line", line)
    await page.goto(f"{base}/arc/dev")
    await page.wait_for_selector("#arc-channels a")
    await page.fill("#arc-line", "first")
    await page.press("#arc-line", "Enter")
    await page.fill("#arc-line", "second")
    await page.press("#arc-line", "Enter")
    await page.fill("#arc-line", "/nope")
    await page.press("#arc-line", "Enter")
    await page.fill("#arc-line", "behind it")
    await page.press("#arc-line", "Enter")
    await page.fill("#arc-line", "not sent yet")
    with anyio.fail_after(10):
        while len(lines) < 3:
            await anyio.sleep(0.05)
    assert lines == ["first", "second", "/nope"]
    await page.wait_for_function(
        "document.getElementById('arc-line').value === '/nope behind it not sent yet'"
    )
    assert lines == ["first", "second", "/nope"]


async def test_a_page_that_reloads_itself_does_not_end_the_way_to_a_slow_page(
    page: Any, base: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list of escalations reloads every five seconds. Over a slow connection a link of it
    takes longer than what is left of them, and the reload took the person back to the list."""

    async def none(_db: Any, _session: str | None = None) -> list[Any]:
        """Stand for `herd.escalations`: nothing waits."""
        return []

    monkeypatch.setattr(herd, "escalations", none)
    arrive = anyio.Event()
    lists: list[str] = []

    async def slow(route: Any) -> None:
        """Answer the page behind the link only when the test says so."""
        await arrive.wait()
        await route.fulfill(content_type="text/html", body="<title>arrived</title>")

    page.on(
        "request",
        lambda request: lists.append(request.url) if request.is_navigation_request() else 0,
    )
    await page.route("**/arc", slow)
    await page.goto(f"{base}/escalations")
    await page.click("nav a[href$='/arc']", no_wait_after=True)
    await anyio.sleep(6)
    arrive.set()
    await page.wait_for_function("document.title === 'arrived'")
    assert [url.removeprefix(base) for url in lists] == ["/escalations", "/arc"]
