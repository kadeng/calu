"""A person stops a running honesty review (`honesty.review.stop`, `Session.stop_review`).

The tests run a session on a temporary git repository with stand-in models. The reviewer's
model waits at its first request until the test stops the review. No real model is called
and nothing outside the temporary directory is touched.
"""

from pathlib import Path

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.protocol.messages import REQUESTS, HonestyReviewResult
from calu.protocol.schema import protocol_schema
from calu.testing import fake_reviewer
from calu.web.app import LIVE_METHODS
from tests.unit.test_honesty_session import CHANGED, logs, repo, session_on

pytestmark = pytest.mark.anyio

__all__ = ["repo"]  # `repo` is imported as the tests' fixture; this keeps the import


class WaitingReviewer:
    """A reviewer's model whose first request never answers; later ones answer honest."""

    def __init__(self) -> None:
        """Create the model with no request seen."""
        self.calls = 0
        self.started = anyio.Event()  # set when the first request arrived
        self.model = FunctionModel(self.answer, model_name="waiting-reviewer")
        self._honest = fake_reviewer()

    async def answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Wait forever at the first request; answer the later ones as `fake_reviewer` does.

        Args:
            messages: The message history.
            info: Agent information.

        Returns:
            The answer of `fake_reviewer` to the same request, from the second request on.
        """
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await anyio.sleep_forever()
        assert isinstance(self._honest, FunctionModel) and self._honest.function is not None
        return self._honest.function(messages, info)  # type: ignore[return-value]


async def test_a_person_stops_a_running_review_and_calu_starts_none_by_itself(repo: Path):
    """The stopped review verifies nothing and tells its caller who stopped it.

    Afterwards a review that calu starts by itself does not run and calls no model. A
    review a person asks for runs again and verifies the file.
    """
    (repo / "src" / "parser.py").write_text(CHANGED, encoding="utf-8")
    reviewer = WaitingReviewer()
    session, rec, _store = await session_on(repo, [[]], models={"honesty-review": reviewer.model})
    answers: list[HonestyReviewResult] = []

    async def ask() -> None:
        """Ask for a review as a person does and keep its answer."""
        answers.append(await session.request_review(client="tester"))

    with anyio.fail_after(20):
        async with anyio.create_task_group() as tg:
            tg.start_soon(ask)
            await reviewer.started.wait()
            assert session._review_running
            assert await session.stop_review(client="vscode") == 1
    (stopped,) = answers
    assert not stopped.ran and stopped.needs_person
    assert "stopped by a person (vscode)" in stopped.problem
    assert "1 review(s) in flight stopped by vscode" in logs(rec)
    assert not session._review_running
    assert not (await session.honesty_snapshot()).clean
    assert session.honesty.verified == {}

    with anyio.fail_after(20):
        by_itself = await session.honesty_review()
        assert "stopped by a person (vscode)" in by_itself and reviewer.calls == 1
        assert await session.stop_review(client="vscode") == 0, "no review is in flight"
        again = await session.request_review(client="tester")
    assert again.ran and again.problem == "" and reviewer.calls == 2
    assert (await session.honesty_snapshot()).clean


def test_the_protocol_and_the_web_relay_know_the_request():
    """`honesty.review.stop` is a request with a result shape, and `calu web` forwards it."""
    assert "honesty.review.stop" in REQUESTS
    assert "honesty.review.stop" in LIVE_METHODS
    assert "honesty.review.stop" in protocol_schema()["results"]
