"""What `DatabaseSessionStore` sends to PostgreSQL holds no NUL character, without a database.

PostgreSQL refuses a NUL in `text` and the escape `\\u0000` in `jsonb`; the write then fails.
`tests/db/test_session_store.py` has the same against the real server.
"""

from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from calu.comments import Comment, Excerpt
from calu.context.turns import TurnRecord
from calu.db import Db
from calu.protocol.messages import AgentInfo
from calu.store import CheckerRun, DatabaseSessionStore, StepDecision

pytestmark = pytest.mark.anyio


class RecordingDb:
    """Stands in for `Db`: keeps the parameters of every statement and runs none."""

    def __init__(self) -> None:
        self.params: list[Any] = []

    def on_connect(self, hook: object) -> None:
        """Ignore the hook: no connection is ever replaced here."""

    @asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[RecordingDb]:
        yield self

    async def execute(self, statement: str | bytes, params: Sequence[Any] = ()) -> None:
        self.params += params

    async def scalar(self, statement: str, params: Sequence[Any] = ()) -> int:
        self.params += params
        return 1


COMMENT = Comment(
    kind="diff",
    path="a\x00.py",
    before=Excerpt(start_line=1, end_line=1, text="old\x00"),
    after=Excerpt(start_line=1, end_line=1, text="new\x00"),
    text="why\x00",
    ref="edit\x00",
)

WRITES: dict[str, tuple[int, Callable[[DatabaseSessionStore], Awaitable[object]]]] = {
    "result": (1, lambda s: s.finish_step(1, "a\x00b")),
    "decision": (
        3,
        lambda s: s.decide_step(
            1, StepDecision("deny", reason="r\x00", summary="s\x00", narration="n\x00")
        ),
    ),
    "checker run": (1, lambda s: s.add_checker_run(1, CheckerRun("c", 1, "m", "deny", "r\x00"))),
    "turn": (
        2,
        lambda s: s.save_turn(
            TurnRecord(
                index=1, answer="a\x00", answer_narration="n\x00", ended_at=datetime.now(UTC)
            )
        ),
    ),
    "summary": (1, lambda s: s.save_summary("s\x00", 1)),
    "comment": (3, lambda s: s.add_comment(COMMENT)),
    "subagent": (
        1,
        lambda s: s.update_agents([AgentInfo(agent_id="a", description="d\x00", status="running")]),
    ),
    "note": (1, lambda s: s.decide_escalation(1, True, note="n\x00", token_sha256="t")),
}


@pytest.mark.parametrize("name", WRITES)
async def test_a_nul_character_is_replaced_before_a_write(name: str) -> None:
    signs, write = WRITES[name]
    db = RecordingDb()
    store = DatabaseSessionStore(cast(Db, db))
    store.session_id = "00000000-0000-0000-0000-000000000001"

    await write(store)

    texts = [p for p in db.params if isinstance(p, str)]
    assert not [t for t in texts if "\x00" in t or "\\u0000" in t]
    assert len([t for t in texts if "␀" in t]) == signs
    # A JSON text escapes the sign, so the comment's `content` is not among those counted.
    if name == "comment":
        assert Comment.model_validate_json(texts[-1]) == COMMENT.model_copy(
            update={
                "path": "a␀.py",
                "before": Excerpt(start_line=1, end_line=1, text="old␀"),
                "after": Excerpt(start_line=1, end_line=1, text="new␀"),
                "text": "why␀",
                "ref": "edit␀",
            }
        )
