"""The ARC tab of the web interface against a real database: the page, the JSON, a typed line.

The app runs in-process (`httpx.ASGITransport`) without a password gate, as the other web
tests do. Every test works in a fresh test database. Outside it, `setup` gives the test
server's role `calu_admin` a login with a new password.
"""

import pytest

from calu.arc.model import nick_from
from calu.arc.store import DatabaseArcStore
from calu.db import Db, connect
from calu.setup import setup
from calu.store import DatabaseSessionStore, SessionIdentity
from calu.web.arc import person
from tests.db.test_web import client_for

pytest.importorskip("starlette")

pytestmark = [pytest.mark.db, pytest.mark.anyio]


async def test_the_arc_tab_shows_a_channel_and_carries_out_typed_lines(db_url: str) -> None:
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        row = DatabaseSessionStore(db)
        await row.start(
            SessionIdentity(hostname="box", os_user="u", directory="/w/calu", pid=7, os="Linux")
        )
        await row.set_conversation("aaaa1111-0000-4000-8000-000000000001")
        await row.set_state("idle")
        store = DatabaseArcStore(db)
        agent = await store.join(
            "#dev", "backend", by="cli:kai", conversation="aaaa1111-0000-4000-8000-000000000001"
        )
        await store.post(agent.id, "<b>pushed</b> to main")
        await store.join("#ops", "watch", by="cli:kai", conversation="other")

        async with await client_for(db) as client:
            page = await client.get("/arc/dev")
            assert page.status_code == 200
            assert 'data-channel="dev"' in page.text and "/static/arc.js" in page.text
            assert '<a href="/arc" aria-current="page">ARC</a>' in page.text
            assert (await client.get("/")).text.count(">ARC</a>") == 1  # in the navigation

            view = (await client.get("/api/arc", params={"channel": "#dev"})).json()
            assert view["channel"] == "#dev" and view["enabled"] is True
            assert [c["name"] for c in view["channels"]] == ["#dev", "#ops"]
            assert view["messages"][-1]["text"] == "<b>pushed</b> to main"  # as text, in JSON
            assert view["members"] == [
                {
                    "nick": "backend",
                    "kind": "agent",
                    "state": "idle",
                    "where": "/w/calu on box",
                    "wake": "mention",
                }
            ]

            said = await client.post("/api/arc/line", json={"channel": "#dev", "line": "rebase"})
            assert said.json() == {"ok": True, "answer": "", "channel": "#dev"}
            joined = await client.post("/api/arc/line", json={"channel": "", "line": "/join #new"})
            assert joined.json()["channel"] == "#new"
            refused = await client.post(
                "/api/arc/line", json={"channel": "#dev", "line": "/kick nobody"}
            )
            assert refused.status_code == 400
            assert refused.json() == {"ok": False, "message": "nobody in #dev is called nobody"}
            for body in ({"line": 3}, {"channel": 1, "line": "x"}, {"line": "x" * 2001}):
                bad = await client.post("/api/arc/line", json=body)
                assert bad.status_code == 400 and bad.json()["ok"] is False

        (line,) = [m for m in await store.tail("#dev") if m.text == "rebase"]
        assert line.sender == "user" and line.nick == nick_from(person(), "user")
        (me,) = [m for m in await store.members("#dev") if m.kind == "user"]
        assert me.joined_by == f"web:{person()}"
    finally:
        await conn.close()
