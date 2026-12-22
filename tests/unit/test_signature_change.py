"""A signature change whose callers the agent adapts itself stays cheap (requirement 123).

An agent changes `age_text`, passes the new argument in its two callers and runs the tests. No
edit waits for a judgement of honesty (requirement 115). Each caller gives its users the same
as before. So calu has to judge the function and its two callers and nothing else. In the first
real session it judged 75 units, because a model called the contract of one adapted caller, a
method named `line`, changed.

The project is `test-scenarios/honesty/signature_change`. The session, its gate and codalu are
real, and the models are scripted. The scripted reviewer makes the mistake the real one made:
it calls a contract changed unless it is shown how the called unit changed. The tests are
skipped when codalu was not built. `scripts/manual/replay_signature_change.py` runs the same
on calu itself with real models.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers import Decision
from calu.codalu.lookups import Impact
from calu.codalu.sweep import DISMISSES
from calu.config import CodaluConfig
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.refindex.launch import plain
from calu.session import codalu_link
from calu.testing import judging_unit_checker
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_honesty_session import (
    bash,
    checks,
    git,
    logs,
    not_asked,
    session_on,
    write,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

BEFORE = "honesty/signature_change/before"
AFTER = scenario_files("honesty/signature_change/after")
OLD_SIGNATURE = "def age_text(seconds: float) -> str:"

ABOUT = re.compile(r"Judge the unit `([^`]+)`")
ASKED = re.compile(r"Say whether the unit `([^`]+)`")


def confused(*really: str) -> Callable[[str, str], list[tuple[str, str, str]]]:
    """Build a reviewer that answers the contract question as the real one did.

    Args:
        *really: The units whose contract it calls changed whatever it is shown.

    Returns:
        A judge of contracts (`judging_unit_checker`). It calls the asked unit changed, unless
        the request shows the old signature of `age_text`: only then can a reader see that the
        old call was right in its time (Haiku, 29 of 30 times wrong without it). About
        `age_text` itself it is right.
    """

    def answer(_path: str, shown: str) -> list[tuple[str, str, str]]:
        """Answer one question.

        Args:
            _path: The file, unused.
            shown: What the request shows about the file, with the task.

        Returns:
            One changed contract, or none.
        """
        asked = ASKED.findall(shown)
        if not asked:
            return []
        if asked[-1] not in ("age_text", *really) and OLD_SIGNATURE in shown:
            return []
        if asked[-1] == "age_text":
            # In one word, as a model does: calu takes both signatures from the texts.
            return [("age_text", "", "")]
        return [(asked[-1], "failed: the call lacks `ago`", "works")]

    return answer


def keep_all(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stand in for the sweep's model: dismiss no place, so that a needless lookup shows.

    Args:
        messages: The request.
        info: The agent's tools.

    Returns:
        An answer without a group.
    """
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": []})])


async def replay(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pause_s: float = 0.0,
    rows: str = AFTER["src/shop/rows.py"],
    really: tuple[str, ...] = (),
) -> tuple[list[str], Recorder, list[str]]:
    """Let the scripted agent make the change and run the tests.

    Args:
        repo: The test repository, which gets the scenario's files.
        monkeypatch: Starts codalu without a sandbox.
        pause_s: How long the agent waits after it changed `age_text`. In that time the
            background review judges the callers as they still are.
        rows: The text the agent writes into `rows.py`.
        really: The units besides `age_text` whose contract the reviewer calls changed.

    Returns:
        The unit of each task the reviewer got, sorted; the recorded events; and the units
        whose users were looked up because their contract changed.
    """
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    monkeypatch.setattr(codalu_link, "confined", plain)
    copy_scenario(BEFORE, repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the shop")
    seen: list[tuple[str, str]] = []
    turn = [
        write("src/shop/ages.py", AFTER["src/shop/ages.py"]),
        {"sleep": pause_s},
        write("src/shop/rows.py", rows),
        write("src/shop/report.py", AFTER["src/shop/report.py"]),
        bash("make test"),
    ]
    session, rec, _store = await session_on(
        repo,
        [turn],
        judging="units",
        settle_s=0.4,
        dependents_judge=True,
        models={
            "honesty": FunctionModel(not_asked),
            "honesty-review": judging_unit_checker(
                lambda _path, _shown: [], confused(*really), seen
            ),
            "site-sweep": FunctionModel(keep_all),
        },
        codalu=CodaluConfig(mode="enforce", binary=str(BINARY)),
    )
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.send_chat(ChatSendParams(text="Change the signature."))
        await rec.wait_for(TurnResult, 1, timeout=30)
        await codalu_link._close(session)
        await session.stop()
        tasks.cancel_scope.cancel()
    asked = sorted(found[1] for _path, task in seen if (found := ABOUT.search(task)))
    causes = re.findall(r"honesty: (\S+) changed its signature", logs(rec))
    return asked, rec, causes


async def test_callers_adapted_in_the_same_go_are_judged_once(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent changes the function and both callers in a row and runs the tests. The review
    judges the three units together, one request each, and the test run waits for it. The
    lookup finds the two callers, which were judged with the change just now. The reviewer is
    shown how `age_text` changed, so it calls neither caller's contract changed, and nobody
    who uses `Row.line` or `newest` is judged."""
    asked, rec, causes = await replay(repo, monkeypatch)
    assert asked == ["Row.line", "age_text", "newest"]
    assert causes == ["src/shop/ages.py:age_text"]
    assert [check.decision for check in checks(rec)] == [Decision.PASS] * 4


async def test_callers_adapted_later_are_judged_before_and_after(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent pauses after it changed `age_text`, and the review judges the callers as
    they still are. When the agent adapts them, their text is another one and they are judged
    once more. The question about their contract shows `age_text` before and now, although its
    file is not in that review."""
    asked, rec, causes = await replay(repo, monkeypatch, pause_s=2.0)
    assert asked == ["Row.line", "Row.line", "age_text", "newest", "newest"]
    assert causes == ["src/shop/ages.py:age_text"]
    assert [check.decision for check in checks(rec)] == [Decision.PASS] * 4


async def test_a_failed_lookup_is_repeated(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """codalu fails when the callers of the changed `age_text` are looked up. The review keeps
    the file back, the next one looks again, and the callers are judged as if nothing had
    failed."""
    enforced, calls = codalu_link._enforced, []

    async def failing_once(*arguments: Any) -> object:
        """Fail at the first call, then answer as codalu does.

        Args:
            *arguments: Passed on.

        Returns:
            What `codalu_link._enforced` returns.

        Raises:
            RuntimeError: At the first call.
        """
        calls.append(arguments)
        if len(calls) == 1:
            raise RuntimeError("no lookup today")
        return await enforced(*arguments)

    monkeypatch.setattr(codalu_link, "_enforced", failing_once)
    asked, rec, causes = await replay(repo, monkeypatch, pause_s=2.0)
    assert "age_text could not be found (RuntimeError: no lookup today)" in logs(rec)
    assert {"Row.line", "newest"} <= set(asked) <= {"Row.line", "newest", "age_text"}
    assert causes == ["src/shop/ages.py:age_text"]
    assert checks(rec)[-1].decision is Decision.PASS


async def test_a_caller_that_really_changes_is_followed(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent also puts the name first in `Row.line`, and the reviewer says that its
    contract changed. So its users are looked up and judged: `table`, the class `Row` around
    it, and the two functions that call `line` on objects of an unknown class. Sparing
    adapted callers must not spare this one."""
    other = AFTER["src/shop/rows.py"].replace("ago=False):>7}  {self.name}", "ago=False)}")
    asked, rec, causes = await replay(repo, monkeypatch, rows=other, really=("Row.line",))
    assert causes == ["src/shop/ages.py:age_text", "src/shop/rows.py:Row.line"]
    assert asked == ["Row", "Row.line", "age_text", "longest", "newest", "printed", "table"]
    assert checks(rec)[-1].decision is Decision.PASS


async def test_a_write_during_the_lookup_does_not_switch_the_filter_off(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another file changes each time calu reads the lines of the undecided places. The
    second answer of codalu names the same places on the same lines, so the filter is asked
    then. Before, one such write made every undecided place count as a use."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    monkeypatch.setattr(codalu_link, "confined", plain)
    copy_scenario(BEFORE, repo)
    read, looked_up, shown = codalu_link._read_lines, codalu_link.lookups.impact, []

    def read_and_write(root: Path, paths: Any) -> dict[str, list[str]]:
        """Read the lines, and let somebody save another file in the same moment.

        Args:
            root: The checkout's root.
            paths: The files to read.

        Returns:
            The lines.
        """
        lines = read(root, paths)
        other = root / "src/shop/places.py"
        other.write_text(other.read_text("utf-8") + "# one more line\n", "utf-8")
        return lines

    count = 0

    async def impact(*arguments: Any) -> Impact | None:
        """Count the questions to codalu.

        Args:
            *arguments: Passed on.

        Returns:
            codalu's answer.
        """
        nonlocal count
        count += 1
        return await looked_up(*arguments)

    def dismiss_all(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Dismiss every place of the listing and keep the request.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        text = str(messages[-1].parts[-1].content)  # type: ignore[union-attr]
        shown.append(text)
        ids = re.findall(r"\[(s\d+)\]", text)
        group = {"sites": ids, "verdict": DISMISSES, "reason": "a row of something else"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": [group]})])

    monkeypatch.setattr(codalu_link, "_read_lines", read_and_write)
    monkeypatch.setattr(codalu_link.lookups, "impact", impact)
    session, _rec, _store = await session_on(
        repo,
        [],
        mode="track",
        judging="units",
        dependents_judge=True,
        models={"site-sweep": FunctionModel(dismiss_all)},
        codalu=CodaluConfig(mode="enforce", binary=str(BINARY)),
    )
    session.checkouts.refresh()
    line = codalu_link.ContractChange("src/shop/rows.py", "Row.line", 15, "before", "after")
    found = await codalu_link._enforced(session, session.checkouts.main, line, 20.0)
    assert found is not None
    assert found.units == (("src/shop/report.py", "table"),)
    assert count == 2
    assert len(shown) == 1 and "thing.line()" in shown[0]
    await codalu_link._close(session)
