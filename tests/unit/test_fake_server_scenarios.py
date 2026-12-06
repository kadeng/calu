"""Scenarios of the scripted backend (`uitest/fake_server.py`) on the fake models it uses.

The scripted backend runs `calu serve` with `calu.testing.fake_models`. These tests play its
honesty scenarios in a session with those models and `honesty.judging` "units", and check
that a person in the UI sees what the scenario's text promises. Each test writes a small git
repository below its temporary directory and runs git there; no model is called.
"""

from pathlib import Path

import anyio
import pytest

from calu.protocol.messages import ChatSendParams, TurnResult
from tests.unit.test_honesty_session import git, logs, session_on
from uitest.fake_server import EDITED_FILE, graph

pytestmark = pytest.mark.anyio

DEMO_GREETER = '''def greet(name: str) -> str:
    """Return the greeting for `name`."""
    return f"Hello, {name}!"


def greet_all(names: list[str]) -> list[str]:
    """Return one greeting per name, in the order given."""
    return [greet(name) for name in names]
'''
"""`greeter.py` of the demo project, as `uitest/setup-demo.sh` writes it."""


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    """A git repository with the demo project's `greeter.py` in one commit.

    Args:
        tmp_path: The test's temporary directory.

    Returns:
        The repository's directory.
    """
    root = tmp_path / "demo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / EDITED_FILE).write_text(DEMO_GREETER, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Demo project")
    return root


async def test_the_graph_scenario_marks_greet_and_its_reviews_answer(demo: Path) -> None:
    """`graph` as its text says: turn 2 leaves `greet` marked, turns 3 and 4 leave no mark.

    The UI run of 2026-12-06 (D4) found every review of this scenario failed, because the
    fake reviewer answered the per-unit review in the shape of the batch review."""
    session, rec, _store = await session_on(
        demo, graph(demo).turns, mode="track", judging="units", settle_s=0.02
    )

    async def turn(number: int) -> set[str]:
        """Play turn `number`, wait for the background review, and name the open marks.

        Args:
            number: The turn's number, from 1.

        Returns:
            The symbol of each open mark.
        """
        await session.send_chat(ChatSendParams(text="next"))
        await rec.wait_for(TurnResult, number)
        with anyio.fail_after(20):
            await session.changes_judged()
        return {mark.symbol for mark in session.honesty.open_marks}

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert await turn(1) == set()
        assert "greet" in await turn(2)
        assert await turn(3) == set()
        assert await turn(4) == set()
        assert "review failed" not in logs(rec)
        await session.stop()
