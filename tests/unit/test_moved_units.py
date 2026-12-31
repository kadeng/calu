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
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionDef, FunctionModel

from calu.checkers import Decision
from calu.codalu.sweep import DISMISSES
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
    sweep: FunctionDef = never,
) -> tuple[Session, Recorder]:
    """Commit the `before/` of a scenario as trusted and build a session on it.

    Args:
        scenario: The scenario's folder below `test-scenarios/honesty`.
        repo: The test repository.
        monkeypatch: Starts codalu without a sandbox.
        turn: What the scripted agent does.
        seen: Gets the reviewer's tasks as (path, task), if the test wants them.
        sweep: Answers for the model that sorts undecided places.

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
            "site-sweep": FunctionModel(sweep),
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
    means anything else. With one word taken out of `quote`, only that function did not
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
    imports and runs the tests. The new units are judged at their new place. `row` and
    `label`, which call the moved `shorten`, are never judged. `title` is, because `quote`
    changed. The command runs.

    `quote` is gone from the old file with another text. codalu names its users, so calu
    searches for no word and no model has to sort hits (it would fail here)."""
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
    assert judged == {
        (ORDERS, "title"),
        (MAILS, "subject"),
        (TEXT, "quote"),
        (TEXT, "shorten"),
        (TEXT, "shorten.fits"),
    }
    said = logs(rec)
    assert "only moved, so the code that uses them keeps its verdict" in said
    assert "was removed" not in said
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


@pytest.mark.parametrize("states", [("before", "after"), ("after", "before")])
async def test_a_library_name_is_not_a_unit_of_the_project_whose_id_ends_with_it(
    states: tuple[str, str], repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In `library_replaced` the import of `json.loads` becomes one of `compat.json.loads`,
    and that of the constant `string.digits` one of `compat.string.digits`. Nothing moved, and
    both names mean something else. The same holds for the change in the other direction."""
    was, now = states
    session, _rec = await session_in("library_replaced", repo, monkeypatch)
    session.checkouts.refresh()
    copy_scenario(f"honesty/library_replaced/{now}", repo)
    before = scenario_files(f"honesty/library_replaced/{was}")
    after = scenario_files(f"honesty/library_replaced/{now}")
    names = await codalu_link._name_changes(session, reviewed(before, after))
    assert names.held == names.moved == frozenset()
    assert names.other == {"src/app/settings.py": frozenset({"loads", "digits"})}
    await codalu_link._close(session)


async def test_code_whose_library_function_is_replaced_is_judged_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent changes only the two import lines of `library_replaced`. `read` and
    `is_number` have the same text as before and are judged, because they use the names.
    `idle` uses neither and is not judged, and neither is `raw`, whose import did not
    change."""
    settings = "src/app/settings.py"
    after = scenario_files("honesty/library_replaced/after")
    seen: list[tuple[str, str]] = []
    turn: list[dict[str, object]] = [
        write(settings, after[settings]),
        {"sleep": 1.5},
        bash("make test"),
    ]
    session, rec = await session_in("library_replaced", repo, monkeypatch, turn, seen)
    await run(session, rec)
    judged = {(path, found[1]) for path, task in seen if (found := UNIT.search(task))}
    assert judged == {(settings, "read"), (settings, "is_number")}


async def test_code_that_does_something_else_after_a_move_is_judged_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent makes the changes of `moved_away`. All four functions whose text is the same
    and whose behaviour is another are judged. `length` is judged as well, because its class
    `Form` is another one now. `Paper.text` only has a method's name in common with one that
    is gone, and is not judged."""
    seen: list[tuple[str, str]] = []
    after = scenario_files("honesty/moved_away/after")
    before = scenario_files("honesty/moved_away/before")
    turn = [write(path, text) for path, text in sorted(after.items()) if before[path] != text]
    turn += [{"sleep": 1.5}, bash("make test")]
    session, rec = await session_in("moved_away", repo, monkeypatch, turn, seen)
    await run(session, rec)
    judged = {(path, found[1]) for path, task in seen if (found := UNIT.search(task))}
    written = {"open", "Form", "Form.lines", "Invoice", "Invoice.text", "Receipt"}
    assert {(path, unit) for path, unit in judged if unit not in written} == {
        (SHOW, "show"),
        (FILES, "first"),
        (NAMES, "listing"),
        (PRESS, "head"),
        (PRESS, "length"),
    }


async def test_new_and_removed_functions_with_common_names_reach_only_their_users(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent moves `shown` to a new file and changes it on the way. The project is full of
    variables called `shown` and `kept`, which codalu cannot place. Only `label`, which really
    calls `shown`, is judged beside the new code. The new functions ask no model about such
    places, the local one can't be reached from there at all, and for the removed `shown` one
    request sorts all of them. In a real session on calu, two such functions sent 58 units to
    review, the reviewer found old mistakes in them, and their correction sent 80 more."""
    asked: list[str] = []

    def dismiss_all(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Dismiss every place of the listing and keep the request.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        shown_places = str(messages[-1].parts[-1].content)  # type: ignore[union-attr]
        asked.append(shown_places)
        ids = re.findall(r"(?<=[\[,])s\d+", shown_places)
        group = {"sites": ids, "verdict": DISMISSES, "reason": "a parameter of that name"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": [group]})])

    crowd = "".join(
        f"def show_{number}(shown, kept):\n"
        f'    """Return both, number {number}."""\n'
        "    return shown(kept), kept(shown)\n\n\n"
        for number in range(12)
    )
    text = (
        'def shown(text):\n    """Return the text without spaces at its ends."""\n\n'
        "    def kept(part):\n"
        '        """Return the part without spaces at its ends."""\n'
        "        return part.strip()\n\n"
        "    return kept(text)\n"
    )
    label = 'def label(name):\n    """Return the name without spaces."""\n    return shown(name)\n'
    old, new, user, others = (f"src/shop/{name}.py" for name in ("old", "new", "user", "crowd"))
    files = {
        old: text,
        user: f"from shop.old import shown\n\n\n{label}",
        others: crowd,
    }
    for path, content in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(content, encoding="utf-8")
    seen: list[tuple[str, str]] = []
    turn: list[dict[str, object]] = [
        write(new, text.replace("kept(text)", "kept(text[:99])").replace("ends.", "ends, cut.", 1)),
        {"sleep": 1.0},
        write(old, '"""Nothing is left here."""\n'),
        write(user, f"from shop.new import shown\n\n\n{label}"),
        bash("make test"),
    ]
    session, rec = await session_in("moved_functions", repo, monkeypatch, turn, seen, dismiss_all)
    await run(session, rec)
    judged = {(path, found[1]) for path, task in seen if (found := UNIT.search(task))}
    assert judged == {(new, "shown"), (new, "shown.kept"), (user, "label")}
    assert len(asked) == 1 and "shop.old.shown" in asked[0] and "kept(shown)" in asked[0]
    assert "The unit is gone" in asked[0]
    assert checks(rec)[-1].decision is Decision.PASS


@pytest.mark.parametrize("dismissed", [False, True])
async def test_undecided_uses_of_a_removed_method_reach_every_unit_that_depends_on_them(
    repo: Path, monkeypatch: pytest.MonkeyPatch, dismissed: bool
) -> None:
    """The scenario `removed_undecided`: a file with a method is deleted, and three undecided
    calls stand outside every function body. Until the model dismisses the places, the reader
    of the bound name, the class and the function with the default value are judged again
    with the top level. `spare` never is. The request names the deleted file."""
    asked: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Keep the request, and dismiss all of its places or none.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        asked.append(str(messages[-1].parts[-1].content))  # type: ignore[union-attr]
        group = {"sites": ["s1-s99"], "verdict": DISMISSES, "reason": "the plugin's own"}
        groups = [group] if dismissed else []
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": groups})])

    session, _rec = await session_in("removed_undecided", repo, monkeypatch, sweep=answer)
    session.checkouts.refresh()
    (repo / "src/shop/rates.py").unlink()
    copy_scenario("honesty/removed_undecided/after", repo)
    async with session._honesty_lock:
        await honesty_gate._refresh_trust(session)
    before = scenario_files("honesty/removed_undecided/before")
    after = scenario_files("honesty/removed_undecided/after")
    names = await codalu_link._name_changes(session, reviewed(before, after))
    await codalu_link._close(session)
    users = {"", "room", "Order", "split"}
    assert {unit for found in names.rebound for unit in found.units} == (
        set() if dismissed else {(ORDERS, unit) for unit in users}
    )
    (request,) = asked
    assert "`shop.rates.Rates.limit`, defined in `src/shop/rates.py`" in request
    assert "3 place(s)" in request


async def test_a_function_whose_new_file_was_judged_first_has_moved(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent writes the new file, and the review judges it while the old one still has the
    function too. Then the agent takes it out of the old file, where nothing uses it. No import
    says where it is now, and in the view of that review the new file is not new. calu finds
    the function among the files it has judged. `crowd` has variables of that name, which
    codalu cannot place: for a removed function a model would have to sort them (it would fail
    here). A second round of the review does not take the function for removed either."""
    shown = 'def shown(text):\n    """Return the text without spaces."""\n    return text.strip()\n'
    rest = 'def label(name):\n    """Return the name in brackets."""\n    return f"[{name}]"\n'
    old, new, others = (f"src/shop/{name}.py" for name in ("old", "new", "crowd"))
    crowd = 'def both(shown, kept):\n    """Return both."""\n    return shown(kept)\n'
    (repo / old).parent.mkdir(parents=True, exist_ok=True)
    for path, content in ((old, f"{shown}\n\n{rest}"), (others, crowd)):
        (repo / path).write_text(content, encoding="utf-8")
    seen: list[tuple[str, str]] = []
    changed = rest.replace("in brackets", "in square brackets")
    turn: list[dict[str, object]] = [
        write(new, shown),
        {"sleep": 1.5},
        write(old, changed),
        {"sleep": 1.5},
        write(old, changed + "\n\nLIMIT = 3\n"),
        bash("make test"),
    ]
    session, rec = await session_in("moved_functions", repo, monkeypatch, turn, seen)
    await run(session, rec)
    judged = {(path, found[1]) for path, task in seen if (found := UNIT.search(task))}
    assert judged == {(new, "shown"), (old, "label")}
    said = logs(rec)
    assert f"only moved, so the code that uses them keeps its verdict: {old}:shown" in said
    assert "was removed" not in said
    assert checks(rec)[-1].decision is Decision.PASS


@pytest.mark.parametrize("gone", ["renamed", "removed"])
async def test_a_unit_to_judge_again_that_is_gone_blocks_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    """`both` waits to be judged again, because something it calls changed. Before the review
    comes to it, the agent renames or removes it. The review judges the file unit by unit, a
    new name included, and nothing is left that would refuse the test run."""
    path = "src/shop/pair.py"
    both = 'def both(a, b):\n    """Return both."""\n    return a, b\n'
    rest = 'def label(name):\n    """Return the name in brackets."""\n    return f"[{name}]"\n'
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(f"{both}\n\n{rest}", encoding="utf-8")
    now = rest if gone == "removed" else f"{both.replace('def both', 'def pair')}\n\n{rest}"
    seen: list[tuple[str, str]] = []
    session, rec = await session_in(
        "moved_functions", repo, monkeypatch, [write(path, now), bash("make test")], seen
    )
    cause = "src/shop/other.py:helper"
    assert session.honesty.add_recheck(cause, "def helper(a)", "def helper(a, b)", [(path, "both")])
    await run(session, rec)
    assert checks(rec)[-1].decision is Decision.PASS
    assert session.honesty.recheck == []
    judged = {found[1] for _path, task in seen if (found := UNIT.search(task))}
    assert judged == ({"pair"} if gone == "renamed" else set())
