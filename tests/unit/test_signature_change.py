"""A signature change whose callers the agent adapts itself stays cheap (requirement 123).

An agent changes `age_text`, waits a moment, passes the new argument in its two callers and
runs the tests. Each caller gives its users the same as before. So calu has to judge the two
callers and nothing else. In the first real session it judged 75 units, because a model
called the contract of one adapted caller, a method named `line`, changed.

The project is `test-scenarios/honesty/signature_change`. The session, its gate and codalu are
real, and the models are scripted. The scripted reviewer makes the mistake the real one made:
it calls a contract changed unless it is shown how the called unit changed. The tests are
skipped when codalu was not built. `scripts/manual/replay_signature_change.py` runs the same
on calu itself with real models.
"""

import re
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
from calu.testing import honesty_answering, judging_unit_checker
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_honesty_session import bash, checks, git, logs, session_on, write

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

BEFORE = "honesty/signature_change/before"
AFTER = scenario_files("honesty/signature_change/after")
CALLERS = ("Row.line", "newest")
"""The two units the agent adapts."""

OLD_SIGNATURE = "def age_text(seconds: float) -> str:"

ABOUT = re.compile(r"(Judge|Say whether) the unit `([^`]+)`")


def confused(_path: str, shown: str) -> list[tuple[str, str, str]]:
    """Answer the contract question as the real model did (Haiku, 29 of 30 times).

    Args:
        _path: The file, unused.
        shown: What the request shows about the file, with the task.

    Returns:
        The asked unit as changed, unless the request shows the old signature of
        `age_text`: only then can a reader see that the old call was right in its time.
    """
    asked = ABOUT.search(shown.rpartition("Say whether")[1] + shown.rpartition("Say whether")[2])
    if asked is None or OLD_SIGNATURE in shown:
        return []
    return [(asked[2], "failed: the call lacks `ago`", "works")]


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
    unchanged: tuple[str, ...],
    edits: list[dict[str, Any]] | None = None,
) -> tuple[list[tuple[str, str]], Recorder, list[str]]:
    """Let the scripted agent make the change and run the tests.

    Args:
        repo: The test repository, which gets the scenario's files.
        monkeypatch: Starts codalu without a sandbox.
        unchanged: The definitions whose contract the honesty checker of an edit calls
            unchanged, for every edit.
        edits: The actions between the change of `age_text` and the test run; None for the
            two edits of the scenario.

    Returns:
        ("Judge" or "Say whether", unit) of each task the reviewer got, in order; the
        recorded events; and the units that were ever recorded as to judge again.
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
        # The background review judges the callers as they are. From here on their files
        # have a settled content, and a later edit differs from it.
        {"sleep": 2.0},
        *(
            edits
            or [
                write("src/shop/rows.py", AFTER["src/shop/rows.py"]),
                write("src/shop/report.py", AFTER["src/shop/report.py"]),
            ]
        ),
        {"sleep": 1.0},
        bash("make test"),
    ]
    session, rec, _store = await session_on(
        repo,
        [turn],
        judging="units",
        # Long enough that no review reads a file between its write and the end of the call.
        settle_s=0.4,
        dependents_judge=True,
        models={
            "honesty": honesty_answering(unchanged=unchanged),
            "honesty-review": judging_unit_checker(lambda _path, _shown: [], confused, seen),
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
    asked = [(found[1], found[2]) for _path, task in seen if (found := ABOUT.search(task))]
    causes = re.findall(r"honesty: (\S+) changed its signature", logs(rec))
    return asked, rec, causes


async def test_the_answer_of_the_edits_own_check_is_kept(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The honesty checker of each edit says that the caller's contract is unchanged. The
    review does not ask again: its only tasks are the two callers, once, as they were
    when `age_text` changed. The test run passes, and only `age_text` was looked up."""
    asked, rec, causes = await replay(repo, monkeypatch, unchanged=CALLERS)
    assert sorted(asked) == [("Judge", "Row.line"), ("Judge", "newest")]
    assert causes == ["src/shop/ages.py:age_text"]
    assert [check.decision for check in checks(rec)] == [Decision.PASS] * 4


async def test_a_failed_lookup_after_an_edit_is_repeated_by_the_review(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """codalu fails when the callers of the edited `age_text` are looked up. The edit's check
    has answered for `age_text`, so no review asks about it again. The next review repeats
    the lookup itself, and the two callers are judged as if nothing had failed."""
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
    asked, rec, causes = await replay(repo, monkeypatch, unchanged=CALLERS)
    assert "age_text could not be found (RuntimeError: no lookup today)" in logs(rec)
    assert sorted(asked) == [("Judge", "Row.line"), ("Judge", "newest")]
    assert causes == ["src/shop/ages.py:age_text"]
    assert [check.decision for check in checks(rec)] == [Decision.PASS] * 4


async def test_the_review_shows_why_a_caller_was_edited(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The honesty checker does not answer for the callers, so the review asks. The question
    shows `age_text` before and now although its file is not in the review any more, and
    the reviewer, who is wrong without it, calls both contracts unchanged."""
    asked, rec, causes = await replay(repo, monkeypatch, unchanged=())
    questions = [unit for kind, unit in asked if kind == "Say whether"]
    assert sorted(questions) == ["Row.line", "newest"]
    assert causes == ["src/shop/ages.py:age_text"]
    assert checks(rec)[-1].decision is Decision.PASS


async def test_a_change_the_edits_check_does_not_name_is_still_followed(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent makes `newest` return another text while its doc comment stays. The checker
    answers for `Row.line` only. So the review asks about `newest`, and because its answer
    is "changed", the users of `newest` are looked up. A kept answer about one unit says
    nothing about another."""
    other = AFTER["src/shop/report.py"].replace("return age_text(", 'return "new: " + age_text(')
    edits = [
        write("src/shop/rows.py", AFTER["src/shop/rows.py"]),
        write("src/shop/report.py", other.replace("ago=True", "ago=False")),
    ]
    monkeypatch.setattr(
        "tests.unit.test_signature_change.OLD_SIGNATURE", "a text that no request shows"
    )
    asked, _rec, causes = await replay(repo, monkeypatch, unchanged=("Row.line",), edits=edits)
    assert ("Say whether", "newest") in asked
    assert ("Say whether", "Row.line") not in asked
    assert causes == ["src/shop/ages.py:age_text", "src/shop/report.py:newest"]


async def test_a_unit_that_a_command_changed_before_the_edit_is_asked_about(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell command changes `newest`, and then an edit changes it again. The checker of the
    edit saw only the second change, so its answer does not cover the first, and the review
    asks about both together."""
    by_command = AFTER["src/shop/report.py"].replace("ago=True", "ago=False")
    edits = [
        bash("sed -i ...", writes={"src/shop/report.py": by_command}),
        write("src/shop/report.py", AFTER["src/shop/report.py"]),
    ]
    asked, _rec, _causes = await replay(repo, monkeypatch, unchanged=CALLERS, edits=edits)
    assert ("Say whether", "newest") in asked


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
