"""The terminal client of ARC: `ArcClient` on the in-memory store, and `ArcApp` driven by keys.

Textual's `App.run_test()` runs the real app without a terminal; `Pilot` types and presses
keys. The store is `MemoryArcStore`; its callbacks stand for the database's notifications.
Nothing is read or written outside the test's memory.
"""

from datetime import UTC, datetime

import anyio
import psycopg
import pytest

pytest.importorskip("textual")

from textual.command import CommandPalette
from textual.containers import VerticalScroll
from textual.widgets import OptionList, RichLog, Static

from calu.arc.memory import MemoryArcStore
from calu.arc.model import ArcError
from calu.arc.sessions import Run
from calu.arc.tui import start
from calu.arc.tui.app import ArcApp, message_text
from calu.arc.tui.client import ArcClient
from calu.config import ArcConfig

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the tests of this file on asyncio, the loop Textual uses."""
    return "asyncio"


RUN = Run(
    conversation="conv-b",
    session_id="row-b",
    name="Frontend work",
    state="running",
    directory="/w/web",
    hostname="box",
    project="web",
    live=True,
)


def client_for(store: MemoryArcStore, settings: ArcConfig | None = None) -> ArcClient:
    """A client for the person "kai"; the only stored conversation is `RUN`."""
    config = settings or ArcConfig()

    async def find(text: str) -> Run:
        if text in ("conv-b", "frontend work"):
            return RUN
        raise ArcError(f"no session matches {text!r}")

    async def newest(conversations: object) -> dict[str, Run]:
        return {"conv-b": RUN}

    return ArcClient(store, "kai", lambda: config, find, newest)


async def test_the_client_joins_posts_invites_and_manages() -> None:
    store = MemoryArcStore()
    client = client_for(store)
    empty = await client.snapshot()
    assert empty.channels == [] and empty.channel is None
    with pytest.raises(ArcError, match="no channel in view"):
        await client.run("hello")

    assert await client.run("/join calu-dev") == "you are in #calu-dev"
    assert await client.run("rebase before you go on") == ""
    assert await client.run("/me waves") == ""
    assert await client.run("/invite conv-b wake all") == (
        "frontend-work (running) is in #calu-dev, wake all"
    )
    with pytest.raises(ArcError, match="no session matches"):
        await client.run("/invite nobody")
    assert await client.run("/topic release 0.2") == "topic: release 0.2"
    assert await client.run("/wake frontend-work off") == "frontend-work: wake off"
    assert await client.run("/nick kai2") == "you are kai2 in #calu-dev"
    assert await client.run("/who") == "#calu-dev: kai2 (a person), frontend-work (an agent)"

    view = await client.snapshot()
    assert view.channel == "#calu-dev" and view.topic == "release 0.2"
    assert [(m.nick, m.state, m.where) for m in view.members] == [
        ("kai2", "you", ""),
        ("frontend-work", "running", "web on box"),
    ]
    assert [m.line() for m in view.messages] == [
        "* kai joined",
        "<kai> rebase before you go on",
        "* kai waves",
        "* frontend-work joined",
        "* kai set the topic: release 0.2",
        "* kai is now known as kai2",
    ]

    assert await client.run("/kick frontend-work") == "frontend-work is out of #calu-dev"
    assert store.lines[-1].line() == "* frontend-work was kicked by kai2"
    assert await client.run("/part") == "you left #calu-dev"
    assert await client.run("/archive") == "#calu-dev is archived"
    assert (await client.snapshot()).channel is None
    with pytest.raises(ArcError, match="unknown"):
        await client.run("/dance")


async def test_the_client_sends_direct_messages_and_shows_information() -> None:
    store = MemoryArcStore()
    client = client_for(store)
    await client.run("/join #dev")
    await client.run("/invite conv-b")
    other = await store.join("#dev", "other", by="cli:kai", conversation="conv-c")

    assert await client.run("/msg frontend-work rebase first") == ""
    direct = store.lines[-1]
    assert (direct.kind, direct.to_nick, direct.sender) == ("msg", "frontend-work", "user")
    # The person sees the direct message; another member's view does not hold it.
    assert direct.id in [m.id for m in (await client.snapshot()).messages]
    assert direct.id not in [m.id for m in await store.tail("#dev", viewer=other.id)]

    assert await client.run('/info set frontend-work {"task": "auth"}') == (
        "the information of frontend-work is replaced"
    )
    assert await client.run('/info set {"away": true}') == "the information of kai is replaced"
    info = await client.run("/info frontend-work")
    assert info.splitlines() == [
        "nick: frontend-work",
        "channel: #dev",
        "authority: agent",
        "status: active",
        "folder: /w/web",
        "host: box",
        "session-id: row-b",
        "conversation: conv-b",
        "wake: mention",
        info.splitlines()[9],  # the join time
        'extra: {"task": "auth"}',
    ]
    assert info.splitlines()[9].startswith("joined: ")
    assert (await client.run("/info kai")).splitlines()[2] == "authority: person"
    with pytest.raises(ArcError, match="nobody in #dev is called nobody"):
        await client.run("/info nobody")
    with pytest.raises(ArcError, match="not to yourself"):
        await client.run("/msg kai hello me")


async def test_other_channels_count_their_unread_lines_and_the_one_in_view_is_read() -> None:
    store = MemoryArcStore()
    client = client_for(store)
    await client.run("/join #one")
    await client.run("/join #two")  # now #two is in view
    agent = await store.join("#one", "backend", by="cli:kai", conversation="conv-a")
    await store.post(agent.id, "first")
    await store.post(agent.id, "second")

    rows = {row.name: row.unread for row in (await client.snapshot()).channels}
    assert rows == {"#one": 3, "#two": 0}  # backend's join and its two lines
    client.channel = "#one"
    await client.snapshot()
    client.channel = "#two"
    rows = {row.name: row.unread for row in (await client.snapshot()).channels}
    assert rows == {"#one": 0, "#two": 0}


async def test_switched_off_the_client_reads_and_manages_but_writes_nothing() -> None:
    store = MemoryArcStore()
    await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    client = client_for(store, ArcConfig(enabled=False))
    await client.snapshot()
    for line in ("hello", "/join #dev", "/topic x", "/invite conv-b"):
        with pytest.raises(ArcError, match="switched off"):
            await client.run(line)
    assert await client.run("/who") == "#dev: backend (an agent)"
    assert await client.run("/kick backend") == "backend is out of #dev"


def test_a_message_is_drawn_as_text_with_its_control_characters_visible() -> None:
    from calu.arc.model import Message

    message = Message(
        id=1,
        channel_id=1,
        channel="#dev",
        member_id=2,
        nick="frontend",
        sender="agent",
        kind="say",
        text="[bold]not markup[/bold] \x1b[2J",
        created_at=datetime(2026, 12, 4, 10, 2, tzinfo=UTC),
    )
    text = message_text(message).plain
    assert text.endswith("<frontend> [bold]not markup[/bold] ␛[2J")


async def test_the_app_shows_the_channel_and_sends_what_is_typed() -> None:
    store = MemoryArcStore()
    changed = anyio.Event()
    store.on_message(lambda _c, _m: changed.set())

    async def wait_changed() -> None:
        nonlocal changed
        await changed.wait()
        changed = anyio.Event()

    agent = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    await store.join("#ops", "backend", by="cli:kai", conversation="conv-a")
    await store.post(agent.id, "I have pushed to main")
    app = ArcApp(client_for(store), wait_changed)
    async with app.run_test(size=(120, 30), notifications=False) as pilot:
        await pilot.pause()
        title = str(app.query_one("#arc-title", Static).render())
        assert "ARC  #dev" in title
        log = app.query_one("#arc-messages", RichLog)
        assert any("<backend> I have pushed to main" in line.text for line in log.lines)

        await pilot.press(*"rebase first", "enter")
        await pilot.pause()
        assert store.lines[-1].text == "rebase first" and store.lines[-1].sender == "user"
        assert any("<kai> rebase first" in line.text for line in log.lines)

        # A line of an agent arrives while the app runs: the notification redraws.
        await store.post(agent.id, "pulled, thanks")
        for _ in range(20):
            await pilot.pause(0.05)
            if any("pulled, thanks" in line.text for line in log.lines):
                break
        assert any("<backend> pulled, thanks" in line.text for line in log.lines)

        await pilot.press(*"/kick nobody", "enter")
        await pilot.pause()
        note = app.query_one("#arc-note", Static)
        assert "nobody in #dev is called nobody" in str(note.render())
        assert note.has_class("-error")

        await pilot.press("ctrl+n")
        await pilot.pause()
        assert app.client.channel == "#ops"
        assert app.query_one("#arc-channels", OptionList).option_count == 2
        assert "ARC  #ops" in str(app.query_one("#arc-title", Static).render())
        await pilot.press("ctrl+q")


async def test_a_long_answer_is_shown_whole_and_a_very_long_one_scrolls() -> None:
    """`/info` answers with a line per field, and `/help` with a line longer than the
    terminal is wide. The next short answer gives the space back to the messages."""
    store = MemoryArcStore()
    await store.join("#dev", "backend", by="cli:kai", conversation="conv-b")
    app = ArcApp(client_for(store), anyio.sleep_forever)
    async with app.run_test(size=(80, 40), notifications=False) as pilot:
        await pilot.pause()
        shown = app.query_one("#arc-answer", VerticalScroll)
        for line, least in (("/info backend", 10), ("/help", 2)):
            await pilot.press(*line, "enter")
            await pilot.pause(0.1)
            assert shown.size.height >= least and shown.max_scroll_y == 0, line
        await pilot.press(*"hello", "enter")
        await pilot.pause(0.1)
        assert shown.size.height == 1
        await pilot.resize_terminal(80, 12)
        await pilot.press(*"/info backend", "enter")
        await pilot.pause(0.1)
        assert shown.size.height == 6 and shown.max_scroll_y > 0
        assert app.focused is app.query_one("#arc-input")
        assert shown.region.bottom == 12, "the input line above it stays on the screen"


async def test_a_message_is_whole_in_a_narrow_terminal_and_after_a_resize() -> None:
    """The log wraps at the width of its pane, not at a fixed one."""
    store = MemoryArcStore()
    agent = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    said = "I have pushed to main and all of the tests that I ran are green"
    await store.post(agent.id, said)
    app = ArcApp(client_for(store), anyio.sleep_forever)
    async with app.run_test(size=(80, 30), notifications=False) as pilot:
        for width in (80, 110, 70):
            await pilot.resize_terminal(width, 30)
            await pilot.pause(0.1)
            log = app.query_one("#arc-messages", RichLog)
            shown = [line.text.rstrip() for line in log.lines]
            assert said in " ".join(" ".join(shown).split()), width
            assert max(map(len, shown)) <= log.scrollable_content_region.width, width


async def test_ctrl_n_and_ctrl_p_go_around_the_channels() -> None:
    """Ctrl+P goes to the previous channel; Textual's command palette is on F1."""
    store = MemoryArcStore()
    for name in ("#dev", "#ops", "#web"):
        await store.join(name, "backend", by="cli:kai", conversation="conv-a")
    app = ArcApp(client_for(store), anyio.sleep_forever)
    async with app.run_test(size=(120, 30), notifications=False) as pilot:
        await pilot.pause()
        assert app.client.channel == "#dev"
        for key, channel in [("ctrl+n", "#ops"), ("ctrl+p", "#dev"), ("ctrl+p", "#web")]:
            await pilot.press(key)
            await pilot.pause()
            assert app.client.channel == channel
            assert not isinstance(app.screen, CommandPalette)
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, CommandPalette)


@pytest.mark.parametrize("error", [psycopg.OperationalError("lost"), OSError("no route")])
@pytest.mark.parametrize("failing", ["notifier", "app"])
async def test_a_failure_ends_the_client_with_the_error_itself(
    monkeypatch: pytest.MonkeyPatch, error: Exception, failing: str
) -> None:
    """`calu arc` prints one line for a database or network error, not for a group of them.

    The notifier and the app are replaced: one of them fails, the other runs on.
    """

    async def run(part: str) -> None:
        if part == failing:
            raise error
        await anyio.sleep_forever()

    async def settings() -> ArcConfig:
        return ArcConfig()

    monkeypatch.setattr(start.Notifier, "run", lambda _self: run("notifier"))
    monkeypatch.setattr(start.ArcApp, "run_async", lambda _self: run("app"))
    with anyio.fail_after(5), pytest.raises(type(error)) as raised:
        await start.run_app(None, None, "kai", settings)  # type: ignore[arg-type]
    assert raised.value is error
