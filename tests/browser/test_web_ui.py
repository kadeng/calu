"""The web interface in a real browser: the pages render, the forms work, the links lead on."""

import anyio
import pytest

from calu import admin, herd
from calu.db import Db, connect
from calu.setup import setup
from calu.store import DatabaseSessionStore, StepRow
from tests.browser.conftest import serve
from tests.db.test_web import populate

# The web interface is an optional extra, so a checkout synced without it skips these
# tests instead of failing to collect them (`uv sync`, docs/TESTING.md).
WEB_EXTRA = "the web interface's packages are missing: uv sync"
pytest.importorskip("starlette", reason=WEB_EXTRA)
pytest.importorskip("jinja2", reason=WEB_EXTRA)

from calu.web.app import create_app  # ruff: ignore[module-import-not-at-top-of-file] (imported after the guard above)

pytestmark = [pytest.mark.browser, pytest.mark.db, pytest.mark.anyio]


async def test_an_operator_can_work_through_a_session_in_the_browser(db_url: str, page) -> None:
    """The test goes through what the UI is for: it finds the session, reads it, answers,
    and changes a prompt."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _escalation = await populate(db)
        async with serve(create_app(db)) as base:
            # The fleet page shows the session and says that something is waiting.
            await page.goto(base)
            assert "1 waiting" in await page.inner_text("header")
            assert "/w" in await page.inner_text("table")

            # Clicking "open" leads into the session.
            async with page.expect_navigation():
                await page.get_by_role("link", name="history").first.click()
            assert session_id in await page.inner_text("main")
            assert "Runs the test suite." in await page.inner_text("main")

            # The levels of detail show more and more of the same turn.
            await page.get_by_role("link", name="Full (tool inputs").click()
            full = await page.inner_text("main")
            assert "make test" in full and "2 passed" in full
            await page.get_by_role("link", name="What the checkers see").click()
            assert "## Turn 1" in await page.inner_text("main")

            # A token is minted and shown once, with the command to attach with it.
            await page.goto(f"{base}/sessions/{session_id}")
            await page.fill("input[name=label]", "zed on the laptop")
            async with page.expect_navigation():
                await page.get_by_role("button", name="Mint a client token").click()
            shown = await page.inner_text(".token")
            assert "shown once" in shown
            token = shown.split("shown once:")[1].split()[0]
            shown_main = await page.inner_text("main")
            # In the environment, not on the command line, where every user could read it (D279).
            assert f"CALU_TOKEN={token} calu attach ws://127.0.0.1:8765" in shown_main
            # And the row for a client on that machine, which needs neither (D105). The exact
            # cell is asserted in the database layer, which runs without a browser.
            assert "Terminal client, in" in shown_main

            # The escalation is answered from the session page, and the page comes back without it.
            await page.fill("input[name=note]", "not today")
            async with page.expect_navigation():
                await page.get_by_role("button", name="Deny").click()
            assert "Waiting for a decision" not in await page.inner_text("main")
            await page.goto(f"{base}/escalations")
            assert "0 escalations waiting" in await page.inner_text("h1")

            # The checker instructions are one click away from the session and save in place.
            await page.goto(f"{base}/sessions/{session_id}")
            async with page.expect_navigation():
                await page.get_by_role("link", name="edit the command instructions").click()
            assert await page.inner_text(".st-pane.is-active h1") == "Command checker"
            await page.fill("[name='prompt:command']", "# Command checker\n\nBe brief.")
            async with page.expect_navigation():
                await page.keyboard.press("Control+s")
            assert "1 change saved" in await page.inner_text(".st-flash")
            # The save comes back to the pane it was made on.
            assert await page.inner_text(".st-pane.is-active h1") == "Command checker"
            assert "Be brief." in await page.input_value("[name='prompt:command']")
    finally:
        await conn.close()


async def test_a_long_subagent_name_does_not_widen_the_session_page_on_a_phone(
    db_url: str, page
) -> None:
    # A step of a subagent carries the subagent's description as a label; a long one (the
    # `swarm` scenario's "Translate the error messages into German, French and Spanish, ...")
    # made the whole page scroll sideways at 390 px.
    from calu.protocol.messages import AgentInfo

    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _escalation = await populate(db)
        store = DatabaseSessionStore(db)
        store.session_id = session_id
        name = "Translate the error messages into German, French and Spanish, keeping them"
        await store.add_agent("agent-call-1")
        await store.update_agents([AgentInfo(agent_id="agent-call-1", description=name)])
        await store.add_step(
            StepRow(
                seq=3,
                tool_name="Bash",
                tool_input={"command": "ls"},
                turn=1,
                agent_id="agent-call-1",
            )
        )
        async with serve(create_app(db)) as base:
            await page.set_viewport_size({"width": 390, "height": 800})
            await page.goto(f"{base}/sessions/{session_id}")
            assert name[:20] in await page.inner_text("main")
            wide = "document.documentElement.scrollWidth > document.documentElement.clientWidth"
            assert not await page.evaluate(wide)
    finally:
        await conn.close()


async def test_the_escalation_detail_page_shows_what_the_checker_saw(db_url: str, page) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        _session_id, escalation = await populate(db)
        async with serve(create_app(db)) as base:
            await page.goto(f"{base}/escalations/{escalation}")
            body = await page.inner_text("main")
            assert "the deny list matched" in body
            assert "sudo ls" in body  # the rendered step
            assert "## Turn 1" in body  # the conversation of that moment
    finally:
        await conn.close()


async def test_triage_answers_one_escalation_after_another_by_keyboard(db_url: str, page) -> None:
    """The owner asked for this mode: sit in it and answer what comes, without reloading."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _first = await populate(db)
        store = DatabaseSessionStore(db)
        store.session_id = session_id
        step = await store.add_step(
            StepRow(seq=3, tool_name="Write", tool_input={"file_path": "b.py"}, turn=1)
        )
        await store.open_escalation("an edit to judge", {"rendered": "## Edit"}, step)
        async with serve(create_app(db)) as base:
            await page.goto(f"{base}/triage")
            await page.wait_for_selector("#current .escalation")
            assert "2 waiting" in await page.inner_text("#count")
            first_card = await page.inner_text("#current")
            assert "the deny list matched" in first_card
            assert "sudo ls" in first_card
            assert "remember exactly this command" in first_card

            # "d" denies the one on screen; the next one takes its place without a reload.
            await page.keyboard.press("Escape")
            await page.keyboard.press("d")
            await page.wait_for_function(
                "document.getElementById('current').textContent.includes('an edit to judge')"
            )
            assert "1 waiting" in await page.inner_text("#count")
            assert "## Edit" in await page.inner_text("#current pre")

            # The second one is answered with a note, typed into the focused field. Enter in
            # the note decides nothing (a note is typed before a denial as often as before an
            # approval); Escape leaves the field and "a" allows.
            await page.fill("#note", "go ahead")
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(300)
            assert "an edit to judge" in await page.inner_text("#current")
            assert len(await herd.escalations(db)) == 1
            await page.keyboard.press("Escape")
            await page.keyboard.press("a")
            await page.wait_for_function(
                "document.getElementById('current').textContent.includes('Nothing is waiting')"
            )
            # Both are resolved in the database, with the note of the second one.
            assert await herd.escalations(db) == []
            states = [
                (row.state, row.note)
                for row in [await herd.escalation(db, 1), await herd.escalation(db, 2)]
                if row is not None
            ]
            assert states == [("denied", ""), ("allowed", "go ahead")]
    finally:
        await conn.close()


async def test_triage_offers_no_decision_before_the_step_is_on_screen(db_url: str, page) -> None:
    """The page used to show the second step without its command, with working buttons. The
    server's answers are held back here, so that the time between a skip and the next step is
    long enough to press a key."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _first = await populate(db)
        store = DatabaseSessionStore(db)
        store.session_id = session_id
        for number, command in enumerate(["./deploy.sh two", "./deploy.sh three"], start=3):
            step = await store.add_step(
                StepRow(seq=number, tool_name="Bash", tool_input={"command": command}, turn=1)
            )
            await store.open_escalation("deploys", {"rendered": command, "tool_name": "Bash"}, step)
        async with serve(create_app(db)) as base:
            await page.goto(f"{base}/triage")
            await page.wait_for_selector("#current .escalation")

            async def slow(route) -> None:
                """Answer the page's question for the queue after a second.

                Args:
                    route: The request.
                """
                await anyio.sleep(1)
                await route.continue_()

            await page.route("**/api/escalations?*", slow)
            await page.keyboard.press("Escape")
            await page.keyboard.press("s")
            assert "Reading the next step" in await page.inner_text("#current")
            assert await page.query_selector("#current button") is None
            await page.keyboard.press("a")
            await page.wait_for_selector("#current .escalation")
            assert len(await herd.escalations(db)) == 3, "a step nobody saw was decided"
            assert "./deploy.sh two" in await page.inner_text("#current pre")

            # Skipping the last one leaves steps waiting, and the page says so.
            for word in ("three", None):
                await page.keyboard.press("Escape")
                await page.keyboard.press("s")
                if word is not None:
                    await page.wait_for_function(
                        "document.querySelector('#current pre')?.textContent.includes('three')"
                    )
            assert "You skipped every step that waits" in await page.inner_text("#current")
            await page.click("text=Show them again")
            await page.wait_for_function(
                "document.querySelector('#current pre')?.textContent.includes('sudo ls')"
            )
    finally:
        await conn.close()


async def test_the_badge_and_the_jump_palette_work_on_every_page(db_url: str, page) -> None:
    """Managing many sessions means seeing what needs you anywhere and jumping to one in two
    keystrokes."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        session_id, _escalation = await populate(db)
        async with serve(create_app(db)) as base:
            # The badge is filled from the API, so it shows on a page that knows nothing of it.
            await page.goto(f"{base}/settings")
            await page.wait_for_function(
                "document.getElementById('attention').textContent.includes('1 waiting')"
            )
            assert (await page.title()).startswith("(1)")  # and in the tab title

            # Ctrl+K opens the palette, typing filters it, Enter jumps to the session.
            await page.keyboard.press("Control+k")
            await page.wait_for_selector("#palette input")
            assert "box:/w" in await page.inner_text(".palette-list")
            await page.fill("#palette input", "nothing matches this")
            await page.wait_for_function(
                "document.querySelector('.palette-list').textContent.includes('no session matches')"
            )
            await page.fill("#palette input", "box")
            await page.wait_for_selector(".palette-row.chosen")
            async with page.expect_navigation():
                await page.keyboard.press("Enter")
            assert session_id in page.url  # the live view of the session it offered

            # Escape closes it again.
            await page.keyboard.press("Control+k")
            await page.wait_for_selector("#palette input")
            await page.keyboard.press("Escape")
            await page.wait_for_function("!document.getElementById('palette')")
    finally:
        await conn.close()


async def test_the_theme_switch_cycles_and_survives_a_reload(db_url: str, page) -> None:
    """The header switch: the system's theme, light, dark, and back. The choice is remembered
    per browser.

    A dark interface that forgets the choice on every reload is one nobody keeps using. A
    switch that flashes the other theme before the page settles is the usual way it fails. So
    the choice is applied by an inline script before the stylesheet loads.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        async with serve(create_app(db)) as base:
            await page.goto(base + "/")
            switch = page.locator("#theme-switch")
            theme = "document.documentElement.dataset.theme || 'system'"
            assert await switch.inner_text() == "Theme: system"
            assert await page.evaluate(theme) == "system"

            await switch.click()
            assert await page.evaluate(theme) == "light"
            await switch.click()
            assert await page.evaluate(theme) == "dark"
            background = await page.evaluate("getComputedStyle(document.body).backgroundColor")
            assert background == "rgb(11, 13, 18)", "the dark tokens apply"

            # The choice is remembered. A reload comes back dark, already set before the first
            # paint.
            await page.reload()
            assert await page.evaluate(theme) == "dark"
            assert await switch.inner_text() == "Theme: dark"

            # Then the cycle closes and the page follows the system again.
            await switch.click()
            assert await page.evaluate(theme) == "system"
            await page.reload()
            assert await page.evaluate(theme) == "system"

            # The page being shown is marked in the navigation.
            current = page.locator("header nav a[aria-current=page]")
            assert await current.inner_text() == "Sessions"
            await page.goto(base + "/settings")
            assert await current.inner_text() == "Settings"
    finally:
        await conn.close()


async def test_the_settings_page_shows_one_pane_searches_all_and_says_what_is_unsaved(
    db_url: str, page
) -> None:
    """The page has one pane at a time for values, instructions and rules. A search covers
    all of them."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.set_setting(db, "escalation_timeout_s", 3600)
        async with serve(create_app(db)) as base:
            problems: list[str] = []
            page.on("pageerror", lambda error: problems.append(str(error)))
            await page.goto(base + "/settings")
            shown = "[...document.querySelectorAll('.st-pane')].filter(p => p.offsetParent).length"
            rows = "[...document.querySelectorAll('.st-row')].filter(r => r.offsetParent).length"
            assert await page.evaluate(shown) == 1, "one pane at a time"
            # The checkers have no page of their own any more: their record is the first pane.
            assert await page.inner_text(".st-pane.is-active h1") == "Overview"
            assert await page.locator("header nav a", has_text="Checkers").count() == 0
            await (
                page.locator(".st-pane.is-active").get_by_role("link", name="Edit checker").click()
            )
            assert await page.inner_text(".st-pane.is-active h1") == "Edit checker"

            # The sidebar opens a pane; the rule lists are editors, not tables.
            await page.get_by_role("link", name="Commands", exact=True).click()
            assert await page.inner_text(".st-pane.is-active h1") == "Commands"
            assert await page.is_visible("[name='rules:command-deny']")
            assert await page.locator("main table").count() == 0

            # The search looks through every pane and shows the rows that match.
            await page.keyboard.press("/")
            await page.keyboard.type("effort")
            assert await page.evaluate(shown) > 3
            assert 3 < await page.evaluate(rows) < 10
            await page.fill("#st-search", "no setting is called this")
            assert await page.is_visible("#st-empty")
            await page.keyboard.press("Escape")
            assert await page.evaluate(shown) == 1

            # A value this scope stores is marked, and "Reset" returns it to the default.
            await page.goto(base + "/settings#escalation")
            row = page.locator(".st-row[data-field=escalation_timeout_s]")
            assert "modified" in await row.inner_text()
            assert not await page.is_visible("#st-save")
            await row.get_by_role("button", name="Reset").click()
            assert await page.input_value("[name=escalation_timeout_s]") == "28800"
            assert await page.inner_text("#st-dirty-count") == "1"

            # An edit on another pane counts too, and the sidebar says where it is.
            await page.click("#st-discard")
            assert await page.input_value("[name=escalation_timeout_s]") == "3600"
            await page.fill("[name=store_failures_before_stop]", "4")
            await page.get_by_role("link", name="Claude Code", exact=True).click()
            await page.locator(".st-row[data-field='claude.use_bedrock'] .st-switch").click()
            assert await page.inner_text("#st-dirty-count") == "2"
            assert "Claude Code, Escalation and routing" in await page.inner_text("#st-save")
            assert await page.locator(".st-nav .st-dot:visible").count() == 2
            await page.click("#st-discard")
            assert not await page.is_visible("#st-save")

            # Saving a reset and an edit together, and coming back to the same pane.
            await page.get_by_role("link", name="Escalation and routing").click()
            await row.get_by_role("button", name="Reset").click()
            await page.fill("[name=store_failures_before_stop]", "4")
            async with page.expect_navigation():
                await page.get_by_role("button", name="Save changes").click()
            assert "2 changes saved" in await page.inner_text(".st-flash")
            assert await page.inner_text(".st-pane.is-active h1") == "Escalation and routing"
            assert await admin.settings(db) == {"store_failures_before_stop": 4}

            # A refused value opens its pane and keeps what was typed.
            await page.fill("[name=store_failures_before_stop]", "-3")
            await page.get_by_role("link", name="Commands", exact=True).click()
            await page.fill("[name='rules:command-allow']", "^unclosed(")
            async with page.expect_navigation():
                await page.get_by_role("button", name="Save changes").click()
            assert "2 values refused" in await page.inner_text(".st-flash")
            assert await page.inner_text(".st-pane.is-active h1") == "Commands"
            assert await page.input_value("[name='rules:command-allow']") == "^unclosed("
            assert "Not saved" in await page.inner_text(".st-pane.is-active")

            # A model is chosen from a list by provider; "Other" opens the field for any string.
            await page.goto(base + "/settings")
            await page.reload()
            await page.get_by_role("link", name="Edit checker").click()
            choose = page.locator("select[data-model-for='f-edit_checker-model']")
            typed = page.locator("[name='edit_checker.model']")
            await choose.select_option("anthropic:claude-haiku-5-5")
            assert await typed.input_value() == "anthropic:claude-haiku-5-5"
            assert not await typed.is_visible()
            assert await page.inner_text("#st-dirty-count") == "1"
            # Blank is the default model (Haiku), and it is an entry of the list too.
            await choose.select_option("")
            assert await typed.input_value() == "" and not await typed.is_visible()
            await choose.select_option("__other__")
            assert await typed.is_visible()
            await typed.fill("openrouter:some/model")
            async with page.expect_navigation():
                await page.keyboard.press("Control+s")
            assert (await admin.settings(db))["edit_checker"] == {"model": "openrouter:some/model"}
            # A stored model the list does not have is shown in the text field.
            assert await page.locator("[name='edit_checker.model']").is_visible()
            assert (
                await page.locator("select[data-model-for='f-edit_checker-model']").input_value()
                == "__other__"
            )

            # A phone gets the same page in one column, without a sideways scroll.
            await page.set_viewport_size({"width": 390, "height": 800})
            await page.goto(base + "/settings#claude")
            wide = "document.documentElement.scrollWidth > document.documentElement.clientWidth"
            assert not await page.evaluate(wide)
            assert not problems, problems
    finally:
        await conn.close()
