"""The chat pane of `calu web` in a real browser (agent/records/PLAN.md D261), without a database.

The pane's script is the committed bundle (`src/calu/web/static/pane/pane.js`). Each test
serves the pane's routes behind the real `SecurityHeaders` and `TokenGate`, with a bridge per
browser tab. With no database the bridge starts and answers, and the pane shows its input field.
No test checks the text that says no session is attached. One test opens the pane in its own
window. Another opens it in an iframe of a page of another site. That iframe gets no cookie of
a sign-in, so there the pane asks for the password (D279).
"""

import asyncio
import contextlib
import functools
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest

from tests.browser.conftest import serve

WEB_EXTRA = "the web interface's packages are missing: uv sync"
pytest.importorskip("starlette", reason=WEB_EXTRA)
pytest.importorskip("jinja2", reason=WEB_EXTRA)

from starlette.applications import Starlette  # ruff: ignore[module-import-not-at-top-of-file] (after the guard above)
from starlette.middleware import Middleware  # ruff: ignore[module-import-not-at-top-of-file]
from starlette.responses import HTMLResponse  # ruff: ignore[module-import-not-at-top-of-file]
from starlette.routing import Mount, Route, WebSocketRoute  # ruff: ignore[module-import-not-at-top-of-file]
from starlette.staticfiles import StaticFiles  # ruff: ignore[module-import-not-at-top-of-file]

from calu.credentials import CredentialStore  # ruff: ignore[module-import-not-at-top-of-file]
from calu.db.target import Target  # ruff: ignore[module-import-not-at-top-of-file]
from calu.web.app import HERE, SecurityHeaders, TokenGate  # ruff: ignore[module-import-not-at-top-of-file]
from calu.web.pane import (  # ruff: ignore[module-import-not-at-top-of-file]
    PANE_PATH,
    PANE_RPC_PATH,
    Panes,
    frame_ancestors,
    pane_page,
    pane_socket,
)

pytestmark = [pytest.mark.browser, pytest.mark.anyio]

PASSWORD = "pane-browser-pässword"


async def is_password(typed: str) -> bool:
    """The password check of the gate: `PASSWORD` is the password.

    Args:
        typed: What the pane sent.

    Returns:
        Whether it is `PASSWORD`.
    """
    return typed == PASSWORD


async def sign_in(frame: Any, password: str, prompt: str = "The password of calu web") -> None:
    """Answer the pane's password dialog.

    Args:
        frame: The page or the frame that shows the pane.
        password: What to type.
        prompt: Text the dialog shows.
    """
    await frame.wait_for_selector(f".pane-detail:has-text('{prompt}')", timeout=20_000)
    await frame.fill(".pane-input", password)
    await frame.press(".pane-input", "Enter")


@pytest.fixture(autouse=True)
def no_machine_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the pane's bridge away from the database of the machine the tests run on.

    The bridge finds a database through the root place file (`calu.db.place.PATH`) too, so a
    developer machine with a root installation would be asked; the tests want none.

    Args:
        tmp_path: Temporary directory of the test; the place file is set to a missing file in it.
        monkeypatch: Used to point `calu.db.place.PATH` there and to unset its environment
            variable for the test.
    """
    from calu.db import place

    monkeypatch.setattr(place, "PATH", tmp_path / "no-place.json")
    monkeypatch.delenv(place.PATH_ENV, raising=False)


def pane_app(store: CredentialStore, login: Target | None = None) -> Starlette:
    """The pane's routes behind the guards of `calu web` (no database, no other page).

    Args:
        store: The credential store of the pane's bridges.
        login: The user login the bridges hold from their start, or None.

    Returns:
        The application.
    """
    return Starlette(
        routes=[
            Route(PANE_PATH, pane_page),
            WebSocketRoute(
                PANE_RPC_PATH,
                functools.partial(pane_socket, store=store, panes=Panes(), login=login),
            ),
            Mount("/static", StaticFiles(directory=str(HERE / "static"))),
        ],
        middleware=[
            Middleware(SecurityHeaders, pane_ancestors=frame_ancestors(None)),
            Middleware(TokenGate, check_password=is_password),
        ],
    )


async def wait_for_chat(frame: Any) -> None:
    """Wait until the chat's input is there and the bridge has answered.

    Args:
        frame: The page or the frame that shows the pane.
    """
    await frame.wait_for_selector('[data-testid="input-text"]', timeout=20_000)
    # The bridge's status reaches the view: "Starting calu…" goes away once it runs.
    # A locator, not a string predicate: the pane's policy refuses `eval` in a frame.
    await frame.get_by_text("Starting calu").first.wait_for(state="hidden", timeout=20_000)


async def test_the_pane_in_its_own_window_asks_for_the_password_and_connects(
    page: Any, tmp_path: Path
) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    project = tmp_path / "project"
    project.mkdir()
    async with serve(pane_app(CredentialStore(tmp_path / "credentials.json"))) as base:
        # This address is from the time when `calu web` printed a token. The token leaves it.
        await page.goto(f"{base}/pane#token=old&dir={project}")
        await sign_in(page, PASSWORD)
        await wait_for_chat(page)
        assert "token" not in page.url and "dir=" in page.url
        assert await page.title() == "calu chat"
        # The session list needs the database: the pane says so in a toast instead of failing.
        await page.click('[data-testid="session-dropdown"]')
        await page.wait_for_selector(".pane-toast, .menu", timeout=10_000)
    assert errors == [], errors


USER_LOGIN = "postgresql://calu_admin:secret@127.0.0.1:1/calu"
"""A user login whose database does not answer: nothing listens on port 1."""


async def sign_in_to_calu_web(page: Any, base: str) -> None:
    """Sign the browser in on the sign-in page of `calu web`, which every tab then shares.

    Args:
        page: A tab. It ends on an address that does not exist.
        base: The address of the server.
    """
    await page.goto(f"{base}/nowhere")
    # The answer to the password is a page of its own, which stores the key and leads back.
    async with page.expect_event("load", lambda loaded: loaded.url.endswith("/nowhere")):
        await page.fill("input[name=password]", PASSWORD)
        await page.press("input[name=password]", "Enter")


def gate_of(app: Starlette) -> TokenGate:
    """Find the gate in a served application.

    Args:
        app: The application; it has answered a request.

    Returns:
        Its `TokenGate`, which knows the logins.
    """
    layer: Any = app.middleware_stack
    while not isinstance(layer, TokenGate):
        layer = layer.app
    return layer


@pytest.mark.parametrize("held", [True, False])
async def test_a_signed_in_browser_is_asked_for_the_user_password_only_if_the_bridge_has_no_login(
    page: Any, tmp_path: Path, held: bool
) -> None:
    """The stored user login has a password. A bridge that holds the login does not need it."""
    store = CredentialStore(tmp_path / "credentials.json")
    store.save("user", USER_LOGIN, PASSWORD)
    async with serve(pane_app(store, Target.parse(USER_LOGIN) if held else None)) as base:
        await sign_in_to_calu_web(page, base)
        await page.goto(f"{base}/pane")
        await wait_for_chat(page)
        if held:
            # The start is over when the pane has asked the database for the sessions.
            await page.get_by_text("the database cannot be reached").first.wait_for(timeout=20_000)
            assert await page.locator(".pane-dialog").count() == 0
        else:
            asked = page.locator(".pane-detail", has_text="calu user password (asked once)")
            await asked.wait_for(timeout=20_000)


@pytest.mark.parametrize("asked_already", [False, True])
async def test_a_pane_goes_on_after_a_new_sign_in_of_the_browser(
    page: Any, tmp_path: Path, asked_already: bool
) -> None:
    """A restarted `calu web` knows no login of before. The Android app signs in again by itself
    when a GET is answered with 401; here another tab does it."""
    app = pane_app(CredentialStore(tmp_path / "credentials.json"))
    async with serve(app) as base:
        await sign_in_to_calu_web(page, base)
        gate_of(app).browsers.clear()
        async with page.expect_response(lambda r: r.request.method == "GET" and r.status == 401):
            await page.goto(f"{base}/pane")
        question = page.locator(".pane-dialog")
        if asked_already:
            await question.wait_for(timeout=20_000)
        async with page.expect_popup() as opened:
            await page.evaluate("() => { window.open('about:blank') }")
        await sign_in_to_calu_web(await opened.value, base)
        if not asked_already:
            assert await question.count() == 0, "the pane waits a moment before it asks"
        await wait_for_chat(page)
        await question.wait_for(state="detached", timeout=20_000)


class WayToCaluWeb:
    """A TCP proxy in front of a server, whose way to the server can be broken and restored.

    It stands for the proxy in the Android app (`LocalWebProxy`): while the way is broken, it
    answers each new connection with the status 502.
    """

    def __init__(self, port: int) -> None:
        """Create the proxy; `listen` starts it.

        Args:
            port: The server's port on 127.0.0.1.
        """
        self.port = port
        self.broken = False
        self.refused = 0
        """How many connections were answered with 502."""
        self._open: set[asyncio.StreamWriter] = set()

    @asynccontextmanager
    async def listen(self) -> AsyncGenerator[str]:
        """Accept connections on a free local port for the duration of the block.

        Yields:
            The base URL of the proxy.
        """
        server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        try:
            yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        finally:
            server.close()
            self._drop()

    def break_off(self) -> None:
        """Drop all open connections, and answer new ones with 502 until `restore`."""
        self.broken = True
        self._drop()

    def restore(self) -> None:
        """Pass new connections on to the server again."""
        self.broken = False

    def _drop(self) -> None:
        """Close all open connections, without the closing handshake of a WebSocket."""
        for writer in list(self._open):
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Pass one connection on until either side ends it, or answer it with 502.

        Args:
            reader: What the browser sends.
            writer: To the browser.
        """
        self._open.add(writer)
        upstream: asyncio.StreamWriter | None = None
        try:
            if self.broken:
                await reader.readuntil(b"\r\n\r\n")
                self.refused += 1
                writer.write(
                    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
                return
            answers, upstream = await asyncio.open_connection("127.0.0.1", self.port)
            self._open.add(upstream)
            await asyncio.wait(
                [
                    asyncio.ensure_future(self._copy(reader, upstream)),
                    asyncio.ensure_future(self._copy(answers, writer)),
                ],
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.IncompleteReadError, OSError:
            pass  # the browser gave the connection up
        finally:
            for end in (writer, upstream):
                if end is not None:
                    end.close()
                    self._open.discard(end)

    @staticmethod
    async def _copy(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
        """Copy bytes until the source ends or a connection breaks.

        Args:
            source: Where the bytes come from.
            target: Where they go.
        """
        with contextlib.suppress(OSError):
            while data := await source.read(65536):
                target.write(data)
                await target.drain()


@pytest.mark.parametrize("login_known", [True, False])
async def test_a_pane_connects_again_by_itself_after_the_way_to_calu_web_was_broken(
    page: Any, tmp_path: Path, login_known: bool
) -> None:
    """Nobody clicks "Restart bridge". The pane asks for the password only if `calu web`, once it
    answers again, does not know the login any more (it was restarted meanwhile)."""
    app = pane_app(CredentialStore(tmp_path / "credentials.json"))
    async with serve(app) as server:
        way = WayToCaluWeb(int(server.rsplit(":", 1)[1]))
        async with way.listen() as base:
            await sign_in_to_calu_web(page, base)
            await page.goto(f"{base}/pane")
            await wait_for_chat(page)
            question = page.locator(".pane-dialog")
            restart = page.get_by_text("Restart bridge")
            assert await restart.count() == 0

            way.break_off()
            await restart.first.wait_for(timeout=20_000)
            # An attempt is the WebSocket and the question what calu web makes of the login.
            with anyio.fail_after(20):
                while way.refused < 4:
                    await anyio.sleep(0.05)
            assert await question.count() == 0, "a password cannot help while the way is broken"

            if not login_known:
                gate_of(app).browsers.clear()
            way.restore()
            if not login_known:
                await sign_in(page, PASSWORD)
            await page.wait_for_function(
                "!/Restart bridge|Starting calu/.test(document.body.innerText)", timeout=20_000
            )
            assert await question.count() == 0


async def test_the_pane_runs_in_an_iframe_of_another_site(page: Any, tmp_path: Path) -> None:
    """A page on "localhost" frames the pane served as "127.0.0.1": cross-site, no cookie."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    async with serve(pane_app(CredentialStore(tmp_path / "credentials.json"))) as base:
        port = base.rsplit(":", 1)[1]
        frame_src = f"http://127.0.0.1:{port}/pane"
        outer = Starlette(
            routes=[
                Route(
                    "/",
                    lambda request: HTMLResponse(
                        "<!DOCTYPE html><title>notebook</title>"
                        f'<iframe id="chat" src="{frame_src}" style="width:600px;height:700px">'
                        "</iframe>"
                    ),
                )
            ]
        )
        async with serve(outer) as outer_base:
            await page.goto(outer_base.replace("127.0.0.1", "localhost") + "/")
            await page.frame_locator("#chat").locator(".pane-input").wait_for(timeout=20_000)
            inner = next(f for f in page.frames if "/pane" in f.url)
            await sign_in(inner, "a guess")
            await sign_in(inner, PASSWORD, prompt="did not accept that password")
            await wait_for_chat(inner)
    assert errors == [], errors


async def test_a_cancelled_password_leaves_the_pane_saying_how_to_sign_in(
    page: Any, tmp_path: Path
) -> None:
    async with serve(pane_app(CredentialStore(tmp_path / "credentials.json"))) as base:
        await page.goto(f"{base}/pane")
        await page.wait_for_selector(".pane-input", timeout=20_000)
        await page.press(".pane-input", "Escape")
        await page.wait_for_function(
            "document.body.innerText.includes('did not accept this pane')", timeout=20_000
        )
