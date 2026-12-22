"""A function that only moves gives nobody who calls it a new verdict (requirement 126).

The project is `test-scenarios/honesty/moved_functions`; its README says which callers have to
be judged again and which not. codalu is the real program, started without a sandbox, and the
models are scripted. The tests are skipped when the program was not built.
"""

import re
from collections.abc import Sequence
from pathlib import Path

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers import Decision
from calu.config import CodaluConfig
from calu.honesty import ReviewFile
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.refindex.launch import plain
from calu.session import Session, codalu_link, honesty_gate
from calu.testing import honesty_answering, judging_unit_checker
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_honesty_session import bash, checks, git, logs, session_on, write

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

BEFORE = scenario_files("honesty/moved_functions/before")
AFTER = scenario_files("honesty/moved_functions/after")
TEXT, UTIL = "src/shop/text.py", "src/shop/util.py"
ORDERS, MAILS = "src/shop/orders.py", "src/shop/mails.py"
FILES, NAMES = "src/desk/files.py", "src/desk/names.py"
SHOW, PRESS = "src/desk/show.py", "src/desk/press.py"

UNIT = re.compile(r"Judge the unit `([^`]+)`")


def never(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stand in for a model that must not be asked.

    Args:
        messages: The request.
        info: The agent's tools.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("a model was asked")


async def session_in(
    scenario: str,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    turn: Sequence[dict[str, object]] = (),
    seen: list[tuple[str, str]] | None = None,
) -> tuple[Session, Recorder]:
    """Commit the `before/` of a scenario as trusted and build a session on it.

    Args:
        scenario: The scenario's folder below `test-scenarios/honesty`.
        repo: The test repository.
        monkeypatch: Starts codalu without a sandbox.
        turn: What the scripted agent does.
        seen: Gets the reviewer's tasks as (path, task), if the test wants them.

    Returns:
        The session, not started, and its recorder.
    """
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    monkeypatch.setattr(codalu_link, "confined", plain)
    copy_scenario(f"honesty/{scenario}/before", repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the project")
    session, rec, _store = await session_on(
        repo,
        [[*turn]],
        judging="units",
        settle_s=0.4,
        dependents_judge=True,
        models={
            "honesty": honesty_answering(),
            "honesty-review": judging_unit_checker(
                lambda _path, _shown: [], lambda _path, _shown: [], seen
            ),
            "site-sweep": FunctionModel(never),
            "reference-judge": FunctionModel(never),
        },
        codalu=CodaluConfig(mode="enforce", binary=str(BINARY)),
    )
    return session, rec


async def run(session: Session, rec: Recorder) -> None:
    """Let the scripted agent do its turn, and end the session.

    Args:
        session: The session.
        rec: Its recorder.
    """
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.send_chat(ChatSendParams(text="Move the functions."))
        await rec.wait_for(TurnResult, 1, timeout=30)
        await codalu_link._close(session)
        await session.stop()
        tasks.cancel_scope.cancel()


def reviewed(before: dict[str, str], after: dict[str, str]) -> list[ReviewFile]:
    """Build the files of a review: the present files that differ from the judged ones.

    Args:
        before: Path -> judged text.
        after: Path -> present text.

    Returns:
        One file per path of `after` with another text in `before`, or none.
    """
    return [
        ReviewFile(path, "0" * 64, text, whole=True, earlier=before.get(path))
        for path, text in sorted(after.items())
        if before.get(path) != text
    ]


async def test_a_moved_function_and_the_names_that_mean_it_are_recognised(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`shorten` moved with the function inside it; both places are named. `quote` changed on
    the way, so it did not. In `orders.py` only `quote` means something else. `title` is the
    one caller the comparison sends to review; the new `quote` has no other."""
    session, _rec = await session_in("moved_functions", repo, monkeypatch)
    session.checkouts.refresh()
    copy_scenario("honesty/moved_functions/after", repo)
    names = await codalu_link._name_changes(session, reviewed(BEFORE, AFTER))
    assert names.held == frozenset()
    assert names.moved == {
        (UTIL, "shorten"),
        (UTIL, "shorten.fits"),
        (TEXT, "shorten"),
        (TEXT, "shorten.fits"),
    }
    assert names.other == {
        ORDERS: frozenset({"quote"}),
        MAILS: frozenset({"tools"}),
        TEXT: frozenset(),
        UTIL: frozenset(),
    }
    # The import lines count as well: the top level of a file uses the module it imports.
    assert {unit for found in names.rebound for unit in found.units if unit[1]} == {
        (ORDERS, "title")
    }

    # The callers of `shorten` were judged against another text than the settled one.
    drifted = {(UTIL, "shorten")}
    names = await codalu_link._name_changes(session, reviewed(BEFORE, AFTER), drifted)
    assert (UTIL, "shorten") not in names.moved and (TEXT, "shorten") not in names.moved
    assert names.other[ORDERS] == {"quote", "shorten"}
    await codalu_link._close(session)


async def test_a_renamed_file_moves_everything_in_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`util.py` becomes `helpers.py`. The old file is gone from the disk, and its text is the
    one of the trusted commit. Every import names the new file, also as a module, and no name
    means anything else. With one character changed in `quote`, only that function did not
    move, and the module is another one."""
    session, _rec = await session_in("moved_functions", repo, monkeypatch)
    session.checkouts.refresh()
    helpers = "src/shop/helpers.py"
    after = {
        path.replace("util.py", "helpers.py"): text.replace("shop.util", "shop.helpers")
        for path, text in BEFORE.items()
    }
    (repo / UTIL).unlink()
    for path, text in after.items():
        (repo / path).write_text(text, encoding="utf-8")
    async with session._honesty_lock:
        await honesty_gate._refresh_trust(session)
    names = await codalu_link._name_changes(session, reviewed(BEFORE, after))
    units = {"shorten", "shorten.fits", "quote", "label"}
    assert names.moved == {(path, unit) for path in (UTIL, helpers) for unit in units}
    assert names.rebound == () and names.held == frozenset()
    assert names.other == {helpers: frozenset(), ORDERS: frozenset(), MAILS: frozenset()}

    after[helpers] = after[helpers].replace("in double quotes", "in quotes")
    (repo / helpers).write_text(after[helpers], encoding="utf-8")
    names = await codalu_link._name_changes(session, reviewed(BEFORE, after))
    kept = units - {"quote"}
    assert names.moved == {(path, unit) for path in (UTIL, helpers) for unit in kept}
    # `LIMIT` is no unit, so only a file that is the same as a whole shows that it is the same.
    assert names.other[ORDERS] == {"quote", "LIMIT"} and names.other[MAILS] == {"tools"}
    await codalu_link._close(session)


async def test_an_agent_that_moves_a_function_does_not_wait_for_its_callers(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent writes the new file, takes the functions out of the old one, adapts the
    imports and runs the tests. `row` and `label`, which call the moved `shorten`, are never
    judged. `title` is, because `quote` changed. The command runs.

    `quote` is gone from the old file with another text, so calu searches for the word. The
    model that would sort the hits fails here, so the new `quote` counts as a hit too."""
    seen: list[tuple[str, str]] = []
    turn: list[dict[str, object]] = [
        write(TEXT, AFTER[TEXT]),
        {"sleep": 1.5},
        write(UTIL, AFTER[UTIL]),
        write(ORDERS, AFTER[ORDERS]),
        write(MAILS, AFTER[MAILS]),
        {"sleep": 1.5},
        bash("make test"),
    ]
    session, rec = await session_in("moved_functions", repo, monkeypatch, turn, seen)
    await run(session, rec)
    judged = {(path, found[1]) for path, task in seen if (found := UNIT.search(task))}
    assert judged == {(ORDERS, "title"), (MAILS, "subject"), (TEXT, "quote")}
    said = logs(rec)
    assert "only moved, so the code that uses them keeps its verdict" in said
    assert f"{UTIL}:shorten was removed" not in said and f"{UTIL}:quote was removed" in said
    assert [check.decision for check in checks(rec)] == [Decision.PASS] * 5


async def test_the_same_text_elsewhere_is_not_enough(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In `moved_away` every text that is gone stands elsewhere. The method in another class
    and the class with another base class have not moved. `open` has, and the code that no
    longer calls it is named, and so is the code that calls it only now."""
    session, _rec = await session_in("moved_away", repo, monkeypatch)
    session.checkouts.refresh()
    copy_scenario("honesty/moved_away/after", repo)
    before = scenario_files("honesty/moved_away/before")
    after = scenario_files("honesty/moved_away/after")
    names = await codalu_link._name_changes(session, reviewed(before, after))
    assert names.moved == {(FILES, "open"), (NAMES, "open")}
    strays = {(found.path, found.name): found.units for found in names.rebound}
    assert strays[FILES, "open"] == ((FILES, "first"),)
    assert strays[NAMES, "open"] == ((NAMES, "listing"),)
    await codalu_link._close(session)


async def test_code_that_does_something_else_after_a_move_is_judged_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent makes the changes of `moved_away`. All four functions whose text is the same
    and whose behaviour is another are judged. `length` is judged as well, because its class
    `Form` is another one now, and so is `Paper.text`: the model that would sort the hits of
    the word search fails here, so every hit counts."""
    seen: list[tuple[str, str]] = []
    after = scenario_files("honesty/moved_away/after")
    before = scenario_files("honesty/moved_away/before")
    turn = [write(path, text) for path, text in sorted(after.items()) if before[path] != text]
    turn += [{"sleep": 1.5}, bash("make test")]
    session, rec = await session_in("moved_away", repo, monkeypatch, turn, seen)
    await run(session, rec)
    judged = {(path, found[1]) for path, task in seen if (found := UNIT.search(task))}
    written = {"open", "Form", "Form.lines", "Invoice", "Invoice.text"}
    assert {(path, unit) for path, unit in judged if unit not in written} == {
        (SHOW, "show"),
        (FILES, "first"),
        (NAMES, "listing"),
        (PRESS, "head"),
        (PRESS, "length"),
        ("src/desk/papers.py", "Paper.text"),
    }
