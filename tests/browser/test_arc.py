"""The ARC tab in a real browser: the script draws the channel, keeps text as text, sends lines.

A headless Chromium against `calu web` on a fresh test database, under the interface's real
Content-Security-Policy. Skips without the browser (`scripts/get-browser.sh`). With
`CALU_ARC_SCREENSHOT=<directory>` set, the test also writes `arc-light.png` and
`arc-dark.png` of the tab into that directory, for a person to look at; otherwise it writes
no file.
"""

import os
from pathlib import Path

import pytest

from calu.arc.store import DatabaseArcStore
from calu.db import Db, connect
from calu.setup import setup
from tests.browser.conftest import serve

pytest.importorskip("starlette")
pytest.importorskip("jinja2")

from calu.web.app import create_app

pytestmark = [pytest.mark.browser, pytest.mark.db, pytest.mark.anyio]


async def test_the_arc_tab_shows_a_channel_and_sends_what_is_typed(db_url: str, page) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        store = DatabaseArcStore(db)
        agent = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        await store.post(agent.id, "<img src=x onerror=alert(1)> pushed to main")
        await store.join("#ops", "watch", by="cli:kai", conversation="conv-b")
        async with serve(create_app(db)) as base:
            await page.goto(f"{base}/arc/dev")
            await page.wait_for_selector("#arc-messages li")
            messages = await page.inner_text("#arc-messages")
            # The markup of an agent's message is shown, not run.
            assert "<backend> <img src=x onerror=alert(1)> pushed to main" in messages
            assert await page.locator("#arc-messages img").count() == 0
            assert "#dev" in await page.inner_text("#arc-topic")
            assert "backend" in await page.inner_text("#arc-members")

            await page.fill("#arc-line", "rebase before you go on")
            await page.press("#arc-line", "Enter")
            await page.wait_for_function(
                "document.getElementById('arc-messages').innerText.includes('rebase before')"
            )
            assert await page.input_value("#arc-line") == ""

            await page.fill("#arc-line", "/kick nobody")
            await page.press("#arc-line", "Enter")
            await page.wait_for_function(
                "document.getElementById('arc-answer').classList.contains('error')"
            )
            assert "nobody in #dev is called nobody" in await page.inner_text("#arc-answer")
            assert await page.input_value("#arc-line") == "/kick nobody"  # kept to correct

            shots = os.environ.get("CALU_ARC_SCREENSHOT")
            if shots:
                await page.set_viewport_size({"width": 1280, "height": 720})
                for theme in ("light", "dark"):
                    await page.evaluate(
                        f"() => {{ document.documentElement.dataset.theme = '{theme}'; }}"
                    )
                    await page.screenshot(path=str(Path(shots) / f"arc-{theme}.png"))

            await page.get_by_role("link", name="#ops").click()
            await page.wait_for_function("location.pathname.endsWith('/arc/ops')")
            assert "watch" in await page.inner_text("#arc-members")

        (said,) = [m for m in await store.tail("#dev") if m.text == "rebase before you go on"]
        assert said.sender == "user"
    finally:
        await conn.close()
