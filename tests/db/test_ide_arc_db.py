"""The ARC requests of `calu ide` (`ide.arc.*`, `calu.ide.arcview`) against the test database.

The bridge runs as the editor's view uses it, with the user login of a prepared test
database. The tests touch the test database, `tmp_path`, and an empty directory in the
system's temporary directory that stands for `XDG_RUNTIME_DIR` (removed after each test).
"""

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from calu.arc.model import nick_from
from calu.arc.store import DatabaseArcStore
from calu.credentials import CredentialStore
from calu.ide.arcview import person
from tests.db.test_run import prepare
from tests.db.test_serve import owner_db
from tests.unit.ide_helpers import Failed, bridged

pytestmark = [pytest.mark.db, pytest.mark.anyio]


@pytest.fixture(autouse=True)
def own_runtime_directory(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the token-free sockets at an empty directory (see tests/unit/test_ide_bridge.py)."""
    with tempfile.TemporaryDirectory(prefix="calu-ide-") as directory:
        monkeypatch.setenv("XDG_RUNTIME_DIR", directory)
        yield Path(directory)


async def test_the_view_reads_a_channel_and_sends_lines_through_the_bridge(
    db_url: str, tmp_path: Path, store: CredentialStore
):
    store.save("user", await prepare(db_url, tmp_path), None)
    async with owner_db(db_url) as db:
        arc = DatabaseArcStore(db)
        agent = await arc.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        await arc.post(agent.id, "I have pushed to main")
        async with bridged(tmp_path, store) as editor:
            hello = await editor.request("ide.initialize", {"client": "test"})
            assert "arc" in hello["capabilities"]

            view = await editor.request("ide.arc.snapshot", {"channel": "dev"})
            assert view["channel"] == "#dev" and view["enabled"] is True
            assert view["messages"][-1]["text"] == "I have pushed to main"
            assert [m["nick"] for m in view["members"]] == ["backend"]

            said = await editor.request("ide.arc.line", {"channel": "#dev", "line": "thanks"})
            assert said == {"ok": True, "answer": "", "channel": "#dev"}
            refused = await editor.request(
                "ide.arc.line", {"channel": "#dev", "line": "/kick nobody"}
            )
            assert refused == {"ok": False, "message": "nobody in #dev is called nobody"}
            for params in ({"line": 5}, {"channel": "#dev", "line": "x" * 2001}, {"channel": 3}):
                with pytest.raises(Failed) as failed:
                    await editor.request("ide.arc.line", params)
                assert failed.value.code == -32602

        (line,) = [m for m in await arc.tail("#dev") if m.text == "thanks"]
        assert line.sender == "user" and line.nick == nick_from(person(), "user")
        (me,) = [m for m in await arc.members("#dev") if m.kind == "user"]
        assert me.joined_by == f"client:{person()}"
