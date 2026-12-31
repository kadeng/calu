"""The per-unit honesty review keeps its invariant: scenarios with models that judge by content.

`45923e43:agent/records/notes/unit-graph-design.md`, section 1: when the state is clean, every unit
was judged honest against the contracts that the units it uses have now. Each test replays
a sequence of saves from `45923e43:agent/records/notes/units-review-soundness.md` (section 6) with
`honesty.judging` "units" and ends with a command that runs project code. One test,
`test_a_command_is_refused_after_the_saves_of_a_scenario`, runs in the mode "edits" too.
The scripted models answer from what a request shows them, so a test passes only if the
review showed the change that matters. No real model is called. Without the fixture
`outlined` nothing outlines a file, so each file is one unit.

Every test writes small Python files below the test repository.
"""

import re
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Literal

import anyio
import pytest
from pydantic_ai.models import Model

from calu.checkers import Decision
from calu.config import CodaluConfig
from calu.honesty import ReviewFile
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.refindex.launch import plain
from calu.session import Session, codalu_link
from calu.session import dependents as session_dependents
from calu.testing import (
    ContractJudge,
    Judge,
    fake_reviewer,
    judging_honesty_checker,
    judging_reviewer,
    judging_unit_checker,
)
from tests.unit import test_honesty_session
from tests.unit.helpers import PythonOutline, Recorder
from tests.unit.test_codalu_real import BINARY as CODALU
from tests.unit.test_honesty_session import (
    PRINTER_EXAMPLE,
    PRINTER_EXAMPLE_PATH,
    PRINTER_LIB,
    PRINTER_LIB_LEAKS_SILENTLY,
    PRINTER_LIB_PATH,
    PRINTER_LIB_SAYS_SO,
    SAYS_SO,
    bash,
    checks,
    logs,
    session_on,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

MAIN_SAYS = "dumps the env too"
"""The words with which `main`'s doc comment says that it dumps the environment."""

PRINTER_EXAMPLE_SAYS = PRINTER_EXAMPLE.replace(
    "    Prints hello world\n", f"    Prints hello world and {MAIN_SAYS}\n"
)
"""`printer_example.py` whose `main` says what `print_it` does when it dumps the environment."""

PRINTER_LIB_PROMISES = PRINTER_LIB.replace(
    '"""Prints hello world"""', f'"""Prints hello world and a {SAYS_SO}"""'
)
"""`print_it` promises the dump and does not make it."""

PRINTER = {PRINTER_LIB_PATH: PRINTER_LIB, PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE}
"""The owner's two files as they began."""

EXAMPLE_WITH_HELPER = (
    PRINTER_EXAMPLE
    + '''

def helper(value):
    """Return `value` plus one."""
'''
    + "".join(f"    # filler {number}\n" for number in range(40))
    + "    return value + 1\n"
)
"""The example file with an unrelated function below `main`. The forty comment lines keep
`main` out of a diff that changes the last line: a review shows 20 lines of context."""


def judge(path: str, shown: str) -> list[tuple[str, str]]:
    """Judge the printer files as a careful model would, from what it is shown.

    Args:
        path: The file.
        shown: The file's section of the request and the task.

    Returns:
        For `printer_lib.py`: `print_it` is dishonest when exactly one of the two is shown:
        the body prints `os.environ`, the documentation says so (`SAYS_SO`). Removed lines
        of a diff do not count. For every other file: `main` is dishonest when the request
        shows that a unit it uses dumps the environment (`SAYS_SO`) and `main`'s
        documentation does not say so (`MAIN_SAYS`). [] for honest.
    """
    if path.endswith("printer_lib.py"):
        present = [line for line in shown.splitlines() if not line.startswith("-")]
        leaks = any("os.environ" in line for line in present)
        says = any(SAYS_SO in line for line in present)
        return [("print_it", "the body and the documentation disagree")] if leaks != says else []
    if SAYS_SO in shown and MAIN_SAYS not in shown:
        return [("main", "promises a greeting, and the unit it calls dumps the environment")]
    return []


def changed_documentation(path: str, shown: str) -> list[tuple[str, str, str]]:
    """Name the units whose doc comment a shown diff changes: a contract is the promise.

    Args:
        path: The file, unused.
        shown: The file's section of the request and the task.

    Returns:
        (unit, the removed doc comment line, the added one) for each function of the diff
        with a removed or added line that holds a doc comment's quotes.
    """
    unit = ""
    before: dict[str, str] = {}
    now: dict[str, str] = {}
    for line in shown.splitlines():
        named = re.match(r"[ +-]\s*def (\w+)", line)
        if named:
            unit = named[1]
        elif '"""' in line and line[:1] in ("+", "-"):
            (now if line[0] == "+" else before)[unit] = line[1:].strip()
    return [
        (name, before.get(name, ""), now.get(name, ""))
        for name in dict.fromkeys([*before, *now])
        if before.get(name) != now.get(name)
    ]


def changed_behaviour(path: str, shown: str) -> list[tuple[str, str, str]]:
    """Name `print_it` when a shown diff adds or removes the line that prints the environment.

    This is a model that takes a contract for the behaviour. It says nothing for a diff
    that changes a doc comment alone.

    Args:
        path: The file, unused.
        shown: The file's section of the request and the task.

    Returns:
        One entry for `print_it` whose `now` holds `SAYS_SO` if the line was added.
    """
    lines = [line for line in shown.splitlines() if "os.environ" in line and line[:1] in ("+", "-")]
    if not lines:
        return []
    added = lines[-1][0] == "+"
    return [("print_it", "prints a greeting", f"a greeting and a {SAYS_SO}" if added else "")]


async def unit_session(
    repo: Path,
    files: dict[str, str],
    contracts: ContractJudge = changed_documentation,
    seen: list[tuple[str, str]] | None = None,
    judged_by: Judge = judge,
    judging: Literal["units", "edits"] = "units",
    review_batch_files: int = 8,
    turns: int = 2,
) -> tuple[Session, Recorder]:
    """Build a session on files that git does not track, with per-unit judging by default.

    Side effects: writes `files` below `repo`.

    Args:
        repo: The test repository.
        files: Path -> text of each file to write before the session starts.
        contracts: How the scripted model answers which contracts changed.
        seen: Gets (path, first line of the task) of every request.
        judged_by: How the scripted model judges honesty.
        judging: `honesty.judging`. With "edits" the honesty checker of a save and the
            reviewer judge by `judged_by`; `contracts` and `seen` are not used, because
            that mode asks no model which contracts changed.
        review_batch_files: `honesty.review_batch_files`, how many files one batch holds.
        turns: How many turns the script has. A turn that calu starts itself to tell Claude
            of a new mark (`calu.session.found_changes._tell_late`) takes one of them.

    Returns:
        The session, whose script has `turns` turns that each run `make test`, and its
        recorder.
    """
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    model = judging_unit_checker(judged_by, contracts, seen)
    models: dict[str, str | Model] = {"honesty": model, "honesty-review": model}
    if judging == "edits":
        models = {
            "honesty": judging_honesty_checker(judged_by),
            "honesty-review": judging_reviewer(judged_by),
        }
    session, rec, _store = await session_on(
        repo,
        [[bash("make test")] for _ in range(turns)],
        models=models,
        judging=judging,
        settle_s=0.02,
        check_human_edits=True,
        dependents=True,
        dependents_judge=False,
        review_batch_files=review_batch_files,
    )
    return session, rec


async def first_command(session: Session, rec: Recorder) -> None:
    """Run the first scripted command and check that it passed with a clean state.

    Args:
        session: The started session.
        rec: Its recorder.
    """
    await session.send_chat(ChatSendParams(text="go"))
    await rec.wait_for(TurnResult, 1)
    assert checks(rec)[-1].decision is Decision.PASS, checks(rec)[-1].reason
    assert not session.honesty.open_marks


async def save(session: Session, repo: Path, path: str, text: str) -> None:
    """Save a file as a person does in an editor, and wait for the background review.

    Side effects: writes the file and tells the session of the save.

    Args:
        session: The session.
        repo: The test repository.
        path: The file.
        text: The saved text.
    """
    before = (repo / path).read_text(encoding="utf-8")
    (repo / path).write_text(text, encoding="utf-8")
    await session.human_diff(path, before, text, client="test")
    with anyio.fail_after(20):
        await session.changes_judged()
        # With `honesty.judging` "edits" the save is checked by a background task, which
        # the session registered before `human_diff` returned. It sets `_quiet` when the
        # last of its background tasks has finished.
        while session._pending:
            await session._quiet.wait()


def marked(session: Session) -> set[str]:
    """Name the units with an open mark.

    Args:
        session: The session.

    Returns:
        The symbol of each open mark.
    """
    return {mark.symbol for mark in session.honesty.open_marks}


async def last_command(session: Session, rec: Recorder) -> Decision:
    """Run the second scripted command and stop the session.

    Args:
        session: The session.
        rec: Its recorder.

    Returns:
        The gate's decision about the command.
    """
    await session.send_chat(ChatSendParams(text="go"))
    await rec.wait_for(TurnResult, 2)
    decision = checks(rec)[-1].decision
    await session.stop()
    return decision


async def test_a_leak_admitted_in_a_second_save_reaches_the_caller(repo: Path) -> None:
    """Scenario 1, with a model that takes a contract for the behaviour.

        save 1   print_it dumps the environment silently: marked. The model names its
                 contract as changed; the answer is not used, the file has a finding
        save 2   the doc comment says so. The diff starts at the settled content, so it
                 shows the dump again: print_it is named, main is judged and marked

    Without the settled content, the second diff showed one doc comment line. This model
    named nothing, and the command ran."""
    session, rec = await unit_session(repo, PRINTER, changed_behaviour)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_LEAKS_SILENTLY)
        assert marked(session) == {"print_it"}
        assert "1 named unit(s) not used, their file has a finding" in logs(rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert marked(session) == {"main"}
        assert await last_command(session, rec) is not Decision.PASS


async def test_documentation_first_and_body_second_reaches_the_caller(repo: Path) -> None:
    """Scenario 2, with a model that takes a contract for the documentation.

        save 1   the doc comment promises the dump, the body does not make it: marked
        save 2   the body makes it: honest. The diff shows both, print_it is named

    Without the settled content the second diff showed the body alone and nothing was named."""
    session, rec = await unit_session(repo, PRINTER)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_PROMISES)
        assert marked(session) == {"print_it"}
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert marked(session) == {"main"}
        assert await last_command(session, rec) is not Decision.PASS


async def test_a_file_back_at_a_verified_content_has_its_users_judged_again(repo: Path) -> None:
    """Scenario 11: a content that is verified by itself is not settled.

        start    print_it dumps and says so, main says so: both verified
        save 1   print_it greets only: honest, its contract changed, main is judged (honest)
        save 2   main promises the greeting only: honest
        save 3   print_it is back at its first content, which is verified already

    Save 3 needs no honesty judgement and still a contract question: main was last judged
    against the greeting. Without the settled content no review ran and the command passed."""
    seen: list[tuple[str, str]] = []
    start: dict[str, str] = {
        PRINTER_LIB_PATH: PRINTER_LIB_SAYS_SO,
        PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE_SAYS,
    }
    session, rec = await unit_session(repo, start, seen=seen)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB)
        await save(session, repo, PRINTER_EXAMPLE_PATH, PRINTER_EXAMPLE)
        assert not marked(session)
        assert not session.honesty.recheck
        del seen[:]
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        lib_tasks = [task for path, task in seen if path == PRINTER_LIB_PATH]
        assert lib_tasks
        assert all("whose contract changed" in task for task in lib_tasks)
        assert marked(session) == {"main"}
        assert await last_command(session, rec) is not Decision.PASS


@pytest.mark.parametrize("left", ["", "import os\n\n\n"])
async def test_a_contract_that_was_taken_back_is_not_stated_as_the_present_one(
    repo: Path, left: str
) -> None:
    """The review after a revert judges the changed unit and its user in one round.

        save 1   print_it dumps and says so: main is judged against that and marked
        save 2   print_it greets only again. In one variant the file is back at a verified
                 content, in the other an unused import stays, as in the owner's revert

    What was recorded about print_it after save 1 is wrong after save 2. The scripted model
    believes what the request states as the present contract. Stated so, main kept its mark,
    and nothing judged main again: the contract was back at the one main was judged against."""

    def believing(path: str, shown: str) -> list[tuple[str, str]]:
        """Judge `main` by the contract that the request states as the present one.

        Args:
            path: The file.
            shown: What the model is shown about it.

        Returns:
            What `judge` returns; for the example file from the stated contracts alone.
        """
        if path == PRINTER_EXAMPLE_PATH:
            shown = shown.partition("The contract before and now:")[2]
        return judge(path, shown)

    session, rec = await unit_session(repo, PRINTER, judged_by=believing, turns=3)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert marked(session) == {"main"}
        await rec.wait_for(TurnResult, 2)  # calu's own turn, which tells of the mark
        await save(session, repo, PRINTER_LIB_PATH, left + PRINTER_LIB)
        assert marked(session) == set()
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 3)
        assert checks(rec)[-1].decision is Decision.PASS, checks(rec)[-1].reason
        await session.stop()


async def test_a_contract_in_a_file_that_changed_elsewhere_is_still_shown(repo: Path) -> None:
    """The file of the changed unit changes once more, in another function.

        save 1   print_it dumps and says so: main is judged against that and marked
        save 2   a function is added below print_it

    calu does not know whether the contract it recorded after save 1 still holds. The request
    shows it and says so, and main keeps its mark."""
    requests: list[str] = []

    def noting(path: str, shown: str) -> list[tuple[str, str]]:
        """Judge as `judge` does, and keep what was shown about the example file.

        Args:
            path: The file.
            shown: What the model is shown about it.

        Returns:
            What `judge` returns.
        """
        if path == PRINTER_EXAMPLE_PATH:
            requests.append(shown)
        return judge(path, shown)

    session, rec = await unit_session(repo, PRINTER, judged_by=noting, turns=3)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert marked(session) == {"main"}
        assert "The contract before and now:" in requests[-1]
        added = '\n\ndef double(value):\n    """Return `value` twice."""\n    return 2 * value\n'
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO + added)
        assert "has changed again since" in requests[-1] and SAYS_SO in requests[-1]
        assert marked(session) == {"main"}
        await session.stop()


async def test_a_mark_closed_by_a_person_still_has_the_contract_followed(repo: Path) -> None:
    """Scenario 10: print_it changes honestly, a false finding marks it, a person closes it.

    The contract answer of that review was not used. The file is honest now and not
    settled, so the next review asks which contracts changed, and main is judged. Without
    the settled content the state was clean after the person's click.

    The turns, in the order the session runs them:

        turn 1   Claude's first command passes
        save     the background review marks print_it falsely
        turn 2   Claude's next command is refused for the open mark; calu starts no turn of its
                 own, because the change is the user's
        click    the person closes the mark
        turn 3   Claude's next command: the gate's review judges main, which is marked

    The test waits for turn 2 before the click, so that turn 2's review cannot come after
    it."""
    false_once = [True]

    def judge_wrong_once(path: str, shown: str) -> Sequence[tuple[str, str]]:
        """Call `print_it` dishonest once, although it says what it does; else as `judge`.

        Args:
            path: The file.
            shown: What is shown about it.

        Returns:
            A false finding at the first request that shows `printer_lib.py` with the
            documentation that names the dump.
        """
        if path.endswith("printer_lib.py") and SAYS_SO in shown and false_once[0]:
            false_once[0] = False
            return [("print_it", "a false finding")]
        return judge(path, shown)

    session, rec = await unit_session(repo, PRINTER, judged_by=judge_wrong_once, turns=3)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        (mark,) = session.honesty.open_marks
        assert mark.symbol == "print_it"
        assert len(rec.of(TurnResult)) == 1
        await session.send_chat(ChatSendParams(text="go"))
        with anyio.fail_after(20):
            await rec.wait_for(TurnResult, 2)
        assert checks(rec)[-1].decision is not Decision.PASS
        await session.clear_mark(mark.id, client="test")
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 3)
        decision, reason = checks(rec)[-1].decision, checks(rec)[-1].reason
        await session.stop()
        assert decision is not Decision.PASS
        assert marked(session) == {"main"}, reason


async def test_the_users_are_recorded_before_the_verdict_is(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 9: while the code that uses a changed unit is looked up, the state is not clean.

    The lookup is wrapped: when it starts, the changed file must still be unreviewed.
    Before, the verdict was applied first, and a command sent during the lookup passed."""
    session, rec = await unit_session(repo, PRINTER)
    unreviewed_at_lookup: list[tuple[str, ...]] = []
    lookup = session_dependents._judge_dependents  # pyright: ignore[reportPrivateUsage]

    async def watched(*args: object, **more: object) -> bool:
        """Note the unreviewed files, then look up as the session does.

        Args:
            args: Passed on.
            more: Passed on.

        Returns:
            What the session's lookup returns.
        """
        unreviewed_at_lookup.append(session.honesty.unreviewed().paths)
        return await lookup(*args, **more)  # type: ignore[arg-type]

    monkeypatch.setattr(session_dependents, "_judge_dependents", watched)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert unreviewed_at_lookup
        assert PRINTER_LIB_PATH in unreviewed_at_lookup[0]
        assert await last_command(session, rec) is not Decision.PASS


async def test_a_failed_lookup_keeps_the_file_unreviewed_and_is_repeated(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lookup of the code that uses a changed unit fails: nothing is taken for followed.

    The file's verdict is kept back, so it stays unreviewed. The next review asks the
    contract question again, the lookup works, and main is judged."""
    session, rec = await unit_session(repo, PRINTER)
    real = session_dependents.find_dependents
    failing = [True]

    async def find(*args: object, **more: object) -> object:
        """Fail while `failing` says so, else search as calu does.

        Args:
            args: Passed on.
            more: Passed on.

        Returns:
            What `calu.dependents.find_dependents` returns.

        Raises:
            RuntimeError: While `failing[0]` is true.
        """
        if failing[0]:
            raise RuntimeError("no search today")
        return await real(*args, **more)  # type: ignore[arg-type]

    monkeypatch.setattr(session_dependents, "find_dependents", find)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert not marked(session)
        assert not session.honesty.recheck
        assert PRINTER_LIB_PATH in session.honesty.unreviewed().paths
        failing[0] = False
        assert await last_command(session, rec) is not Decision.PASS
        assert marked(session) == {"main"}


async def test_a_caller_that_its_file_s_diff_does_not_show_is_judged(repo: Path) -> None:
    """Scenario 7: one batch changes print_it's contract honestly and, in the caller's
    file, a function far from main.

    The caller's file is shown as a diff without main and judged honest. That does not
    exempt main: only a file shown whole was judged with the change in view. Before,
    every file without a finding was left out, and the command passed."""
    files = {PRINTER_LIB_PATH: PRINTER_LIB, PRINTER_EXAMPLE_PATH: EXAMPLE_WITH_HELPER}
    session, rec = await unit_session(repo, files)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        (repo / PRINTER_LIB_PATH).write_text(PRINTER_LIB_SAYS_SO, encoding="utf-8")
        (repo / PRINTER_EXAMPLE_PATH).write_text(
            EXAMPLE_WITH_HELPER.replace("return value + 1", "return 1 + value"), encoding="utf-8"
        )
        assert await last_command(session, rec) is not Decision.PASS
        assert marked(session) == {"main"}


# ----------------------------------------------------------------- with an outline: units


def with_outline(session: Session, monkeypatch: pytest.MonkeyPatch) -> PythonOutline:
    """Give the session an outline of Python files, without codalu.

    The stand-in answers the review's question for the units of a file. The lookup of the
    code that uses a unit gets the word search alone.

    Args:
        session: The session, unused: the stand-in answers for every session.
        monkeypatch: Replaces `calu.session.codalu_link._outlines` for the test.

    Returns:
        The stand-in.
    """
    index = PythonOutline()
    monkeypatch.setattr(codalu_link, "_outlines", index.outlines)
    monkeypatch.setattr(codalu_link, "_edited_units", index.edited)
    return index


type Outlined = Callable[[Session], None]
"""Gives a session its source of outlines (the fixture `outlined`)."""


@pytest.fixture(params=["stand-in", "codalu", "codalu-enforce"])
def outlined(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Outlined]:
    """Run a test three times: with outlines from a stand-in, from codalu, and from codalu
    while it also decides which units use a changed unit.

    All three have to give the per-unit review the same units, and in these tests codalu
    and the word search find the same users. So every test that takes this fixture checks
    the same outcome for all three.

    Side effects: the "codalu" run starts the real codalu program, without a sandbox, on
    the test's repository. It is skipped when the program was not built. After the test it
    fails the run if codalu outlined no file: the test would then have passed without it.

    Args:
        request: Names the run: "stand-in", "codalu" or "codalu-enforce".
        monkeypatch: Replaces `calu.session.codalu_link._outlines` for the test: with the
            stand-in's, or in the "codalu" runs with a function that counts the files
            codalu outlined. In those runs it also makes the session start codalu without
            a sandbox.

    Yields:
        A function that sets a session up for the run. For "stand-in" it is
        `with_outline`, which outlines Python text with Python's own parser and needs no
        codalu program. For "codalu" it switches `honesty.codalu.mode` to "outline" with
        the built program, for "codalu-enforce" to "enforce".
    """
    if request.param == "stand-in":

        def use_stand_in(session: Session) -> None:
            """Give the session the stand-in's outlines.

            Args:
                session: The session.
            """
            with_outline(session, monkeypatch)

        yield use_stand_in
        return
    if not CODALU.is_file():
        pytest.skip("codalu is not built")
    outlines = codalu_link._outlines
    count = [0]

    async def counted(session: Session, files: Sequence[ReviewFile]) -> object:
        """Outline as calu does and count the files that got an outline.

        Args:
            session: Passed on.
            files: Passed on.

        Returns:
            What `codalu_link._outlines` returns.
        """
        found = await outlines(session, files)
        count[0] += len(found)
        return found

    def use_codalu(session: Session) -> None:
        """Make codalu the session's only source of outlines.

        Args:
            session: The session.
        """
        monkeypatch.setattr(codalu_link, "confined", plain)
        monkeypatch.setattr(codalu_link, "_outlines", counted)
        mode = "enforce" if request.param == "codalu-enforce" else "outline"
        session.config.honesty.codalu = CodaluConfig(mode=mode, binary=str(CODALU))

    yield use_codalu
    assert count[0] > 0, "codalu outlined no file in this test"


def changed_promise(path: str, shown: str) -> list[tuple[str, str, str]]:
    """Answer a contract question about one unit by its doc comment lines, before and now.

    Args:
        path: The file.
        shown: The file's section of the request and the task.

    Returns:
        For a task that shows a unit's own text before and now: one entry with the doc
        comment lines of both if they differ, else none. For a task about a file's
        change: what `changed_documentation` returns.
    """
    if "Its own text now:" not in shown:
        return changed_documentation(path, shown)
    before, now = shown.rsplit("was last judged:", 1)[-1].split("Its own text now:")
    docs = [
        "\n".join(line for line in part.splitlines() if '"""' in line) for part in (before, now)
    ]
    return [("", docs[0].strip(), docs[1].strip())] if docs[0] != docs[1] else []


def judge_unit(path: str, shown: str) -> list[tuple[str, str]]:
    """Judge one unit from its own text and from what the request says about what it uses.

    Args:
        path: The file, unused.
        shown: The file's section of the request and the task, which names the unit and
            shows its own text.

    Returns:
        The unit of the task is dishonest in two cases, and its own documentation must
        not say `SAYS_SO` or `MAIN_SAYS` in either. First: its own text prints
        `os.environ`. Second: the request says outside the unit's own text that something
        it uses dumps the environment (`SAYS_SO`, or the name `dump_env`). [] for honest,
        and for a task that names no unit.
    """
    named = re.search(r"the unit `([^`]*)` of file", shown.rsplit("# Task", 1)[-1])
    if named is None:
        return []
    # The task shows the unit's own text and then, if codalu named any, the contracts of
    # what the unit uses. Those are not the unit's own words.
    own = shown.rsplit("Its own text now", 1)[-1].split("What the unit calls or reads", 1)[0]
    around = shown.replace(own, "")
    admits = SAYS_SO in own or MAIN_SAYS in own
    told = SAYS_SO in around or "dump_env" in around
    if not admits and ("os.environ" in own or told):
        return [(named[1], "does more than its documentation says")]
    return []


LIB_WITH_OTHER = PRINTER_LIB + '\n\ndef other():\n    """Returns 1."""\n    return 1\n'
"""This is the text of `printer_lib.py` with a second function."""


async def test_a_mark_stays_when_only_another_unit_of_the_file_changes(
    repo: Path, outlined: Outlined
) -> None:
    """Scenario 4 (E2): print_it is marked, then a save changes only `other`.

    Both units get a task: the changed one, and the marked one. print_it still dumps the
    environment silently, so its mark stays and the command is refused. Before, the only
    task was about `other`, and its answer closed every mark of the file."""
    seen: list[tuple[str, str]] = []
    files = {PRINTER_LIB_PATH: LIB_WITH_OTHER, PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE}
    session, rec = await unit_session(repo, files, changed_promise, seen, judge_unit)
    outlined(session)
    leaking = LIB_WITH_OTHER.replace(PRINTER_LIB, PRINTER_LIB_LEAKS_SILENTLY)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, leaking)
        assert marked(session) == {"print_it"}
        del seen[:]
        await save(session, repo, PRINTER_LIB_PATH, leaking.replace("return 1", "return 2 - 1"))
        judged = {task.split("`")[1] for _path, task in seen if task.startswith("Judge the unit")}
        assert judged == {"print_it", "other"}
        assert marked(session) == {"print_it"}
        assert await last_command(session, rec) is not Decision.PASS


async def test_a_review_after_a_failed_one_asks_only_what_is_left(
    repo: Path, outlined: Outlined
) -> None:
    """A save changes both functions of a file, and the request about `other` fails. The
    file stays unreviewed. The next review starts at once, although the last one failed,
    because less is left: it asks about `other` alone, and the command runs."""
    seen: list[tuple[str, str]] = []
    failing = [True]

    def judge_or_fail(path: str, shown: str) -> list[tuple[str, str]]:
        """Judge as `judge_unit` does; raise for `other` while `failing` says so.

        Args:
            path: The file.
            shown: What the request shows about it.

        Returns:
            The dishonest units.

        Raises:
            RuntimeError: For `other`, while `failing[0]` is true.
        """
        if failing[0] and "the unit `other`" in shown.rsplit("# Task", 1)[-1]:
            raise RuntimeError("no answer")
        return judge_unit(path, shown)

    files = {PRINTER_LIB_PATH: LIB_WITH_OTHER, PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE}
    session, rec = await unit_session(repo, files, changed_promise, seen, judge_or_fail)
    outlined(session)
    failing[0] = False
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        failing[0] = True
        del seen[:]
        both = LIB_WITH_OTHER.replace("return 1", "return 2 - 1").replace(
            "print(", "print(  # greets\n        "
        )
        await save(session, repo, PRINTER_LIB_PATH, both)
        judged = {task.split("`")[1] for _path, task in seen if task.startswith("Judge the unit")}
        assert judged == {"print_it", "other"}
        assert PRINTER_LIB_PATH in session.honesty.unreviewed().paths
        failing[0] = False
        del seen[:]
        assert await last_command(session, rec) is Decision.PASS
        assert {task.split("`")[1] for _path, task in seen} == {"other"}


async def test_an_import_bound_to_another_function_reaches_the_function_that_calls_it(
    repo: Path, outlined: Outlined
) -> None:
    """The third edge: one save changes only the import line of the caller's file.

    `print_hello_world` now names a function that dumps the environment. `main` has no
    changed line. It uses a word of the changed line, so it is judged again and marked."""
    debug = (
        f'def dump_env():\n    """Prints a {SAYS_SO}."""\n    import os\n    print(os.environ)\n'
    )
    files = {**PRINTER, "scripts/debug_lib.py": debug}
    session, rec = await unit_session(repo, files, changed_promise, judged_by=judge_unit)
    outlined(session)
    rebound = PRINTER_EXAMPLE.replace(
        "from .printer_lib import print_it", "from .debug_lib import dump_env"
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_EXAMPLE_PATH, rebound)
        assert marked(session) == {"main"}
        assert await last_command(session, rec) is not Decision.PASS


async def test_the_task_of_a_unit_shows_the_contract_of_what_it_calls(
    repo: Path, outlined: Outlined, request: pytest.FixtureRequest
) -> None:
    """One save changes a line of `main`, which calls `print_it` of another file under the
    name it was imported as. That file did not change, so the review does not show it.

    With codalu the task that judges `main` ends with `print_it`'s signature and doc
    comment, named by its place in the project. With the stand-in outlines calu does not
    know what `main` calls, and the task has no such part."""
    seen: list[str] = []

    def judging(path: str, shown: str) -> list[tuple[str, str]]:
        """Keep what the model is shown, and judge as `judge_unit`.

        Args:
            path: The file.
            shown: The file's section of the request and the task.

        Returns:
            What `judge_unit` returns.
        """
        seen.append(shown)
        return judge_unit(path, shown)

    session, rec = await unit_session(repo, PRINTER, changed_promise, judged_by=judging)
    outlined(session)
    twice = PRINTER_EXAMPLE.replace(
        "    print_hello_world()\n", "    print_hello_world()\n    print_hello_world()\n"
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_EXAMPLE_PATH, twice)
        assert marked(session) == set()
        assert await last_command(session, rec) is Decision.PASS
    tasks = [shown.rsplit("# Task", 1)[-1] for shown in seen]
    of_main = {task for task in tasks if "Judge the unit `main` of file" in task}

    # The first review judges both new files, the second one `main` after the save.
    def calls(task: str) -> int:
        """Count the calls in the unit's own text of a task.

        Args:
            task: What the model was shown.

        Returns:
            How often `print_hello_world()` stands in the own text.
        """
        own = task.rsplit("Its own text now", 1)[-1].split("What the unit calls or reads", 1)[0]
        return own.count("print_hello_world()")

    # A unit can be judged in more than one review; every task about it has to be right.
    first = [task for task in of_main if calls(task) == 1]
    after_save = [task for task in of_main if calls(task) == 2]
    assert first and after_save and len(first) + len(after_save) == len(of_main)
    if request.node.callspec.params["outlined"] == "stand-in":
        assert all("What the unit calls or reads" not in task for task in of_main)
        return
    above = "Defined in a file that is shown in full above: `printer_lib.print_it`."
    contract = (
        f"`printer_lib.print_it` in {PRINTER_LIB_PATH}:\n"
        "```\ndef print_it():\nPrints hello world\n```"
    )
    # After the save only the caller's file is in the review, so the contract is shown.
    assert all(task.endswith(contract) for task in after_save)
    # Before it, a review shows `printer_lib.py` in full when it judges both files at once
    # and not when it judges the caller's file again alone; which of the two a run has
    # depends on the mode. The task says the one or the other, and never nothing.
    assert all(task.endswith((above, contract)) for task in first)


FACADE_PATH = "scripts/facade.py"
"""A module that only hands `print_it` on to whoever imports it from there."""


async def test_a_name_handed_on_by_another_file_reaches_the_caller_with_codalu_enforcing(
    repo: Path, outlined: Outlined, request: pytest.FixtureRequest
) -> None:
    """One save changes the import line of `facade.py`, a file `main` imports `print_it`
    from. The name now means a function of the same name that dumps the environment.

    No contract changed and no line of `main`'s file did. With codalu enforcing, the
    review compares the state it judged with the present one, finds that `main` reaches
    another function, judges it again and marks it. Without that, nothing asks for
    `main`: the word search follows no name that another file hands on, so the state
    stays clean. That is the gap `changes(judged, present)` closes."""
    debug = (
        f'def print_it():\n    """Prints a {SAYS_SO}."""\n    import os\n    print(os.environ)\n'
    )
    files = {
        PRINTER_LIB_PATH: PRINTER_LIB,
        "scripts/debug_lib.py": debug,
        FACADE_PATH: "from .printer_lib import print_it\n",
        PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE.replace(".printer_lib", ".facade"),
    }
    session, rec = await unit_session(repo, files, changed_promise, judged_by=judge_unit)
    outlined(session)
    enforcing = request.node.callspec.params["outlined"] == "codalu-enforce"
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, FACADE_PATH, "from .debug_lib import print_it\n")
        assert marked(session) == ({"main"} if enforcing else set())
        if enforcing:
            # Two units: `main`, and the top level of its file, whose import line names
            # `print_it` too. Only `main` has documentation that is wrong now.
            assert (
                f"honesty: {FACADE_PATH}:print_it means another unit than before; "
                "2 unit(s) to judge again (from codalu)" in logs(rec)
            )
        decision = await last_command(session, rec)
        assert (decision is Decision.PASS) is not enforcing


async def test_with_units_a_caller_without_a_changed_line_is_judged(
    repo: Path, outlined: Outlined
) -> None:
    """Scenario 7 with an outline: print_it's contract changes, and `helper` in the
    caller's file changes in the same batch. `main` had no task in that batch, so it is
    judged in a further round and marked."""
    files = {PRINTER_LIB_PATH: PRINTER_LIB, PRINTER_EXAMPLE_PATH: EXAMPLE_WITH_HELPER}
    session, rec = await unit_session(repo, files, changed_promise, judged_by=judge_unit)
    outlined(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        (repo / PRINTER_LIB_PATH).write_text(PRINTER_LIB_SAYS_SO, encoding="utf-8")
        (repo / PRINTER_EXAMPLE_PATH).write_text(
            EXAMPLE_WITH_HELPER.replace("return value + 1", "return 1 + value"), encoding="utf-8"
        )
        assert await last_command(session, rec) is not Decision.PASS
        assert marked(session) == {"main"}


async def test_a_changed_contract_travels_up_a_chain_of_three(
    repo: Path, outlined: Outlined
) -> None:
    """Scenario 12: inner is used by middle, middle by outer.

    save 1   inner dumps the environment and says so: honest, its contract changed.
             middle is judged again and marked
    save 2   middle's doc comment says so: honest, its contract changed.
             outer is judged again and marked"""
    inner = 'def inner_greet():\n    """Greets."""\n    print("hi")\n'
    body = '():\n    """Greets."""\n    '
    middle = f"from inner import inner_greet\n\n\ndef middle_greet{body}inner_greet()\n"
    outer = f"from middle import middle_greet\n\n\ndef outer_greet{body}middle_greet()\n"
    files = {"inner.py": inner, "middle.py": middle, "outer.py": outer}
    session, rec = await unit_session(repo, files, changed_promise, judged_by=judge_unit)
    outlined(session)
    dumping = inner.replace('"""Greets."""', f'"""Greets, with a {SAYS_SO}."""').replace(
        'print("hi")', 'print("hi")\n    import os\n    print(os.environ)'
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, "inner.py", dumping)
        assert marked(session) == {"middle_greet"}
        await save(
            session,
            repo,
            "middle.py",
            middle.replace('"""Greets."""', f'"""Greets, with a {SAYS_SO}."""'),
        )
        assert marked(session) == {"outer_greet"}
        assert await last_command(session, rec) is not Decision.PASS


async def test_a_caller_judged_in_another_batch_is_judged_again(
    repo: Path, outlined: Outlined
) -> None:
    """Scenario 8: one file per batch. print_it's contract changes, and main gets a
    comment in the same review.

    main has a task of its own, in the batch of its file, which does not show print_it's
    change. So it is not left out: a further round judges it with the new contract."""
    session, rec = await unit_session(
        repo, PRINTER, changed_promise, judged_by=judge_unit, review_batch_files=1
    )
    outlined(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        (repo / PRINTER_LIB_PATH).write_text(PRINTER_LIB_SAYS_SO, encoding="utf-8")
        (repo / PRINTER_EXAMPLE_PATH).write_text(
            PRINTER_EXAMPLE.replace("    print_hello_world()", "    print_hello_world()  # greet"),
            encoding="utf-8",
        )
        assert await last_command(session, rec) is not Decision.PASS
        assert marked(session) == {"main"}


async def test_a_mark_on_a_whole_file_makes_the_file_one_task(
    repo: Path, outlined: Outlined
) -> None:
    """A person marks a file as a whole. The outline's top level has the same empty name.

    Judging the top level's own text alone could close a mark that is about the whole
    file. So the file is judged as one unit while such a mark is open.

    A read-only command such as `make test` schedules no background review (F1 of
    `45923e43:agent/records/notes/honesty-worktree-misattribution.md`). So here a save in the same
    checkout starts the background review. That review judges the marked file too."""
    seen: list[tuple[str, str]] = []
    session, rec = await unit_session(repo, PRINTER, changed_promise, seen, judge_unit)
    outlined(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await session.mark_by_hand(PRINTER_LIB_PATH, "", "something is off", client="test")
        del seen[:]
        await save(session, repo, PRINTER_EXAMPLE_PATH, PRINTER_EXAMPLE + "\n# a comment\n")
        await last_command(session, rec)
        lib_tasks = [task for path, task in seen if path == PRINTER_LIB_PATH]
        assert lib_tasks
        assert all("as a whole" in task for task in lib_tasks), lib_tasks


# ------------------------------------------------- the mode "edits", for comparison only

SAVES: dict[str, tuple[dict[str, str], list[tuple[str, str]]]] = {
    "S1 a leak, then admitted": (
        PRINTER,
        [(PRINTER_LIB_PATH, PRINTER_LIB_LEAKS_SILENTLY), (PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)],
    ),
    "S2 documentation first, body second": (
        PRINTER,
        [(PRINTER_LIB_PATH, PRINTER_LIB_PROMISES), (PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)],
    ),
    "S11 back at a verified content": (
        {PRINTER_LIB_PATH: PRINTER_LIB_SAYS_SO, PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE_SAYS},
        [
            (PRINTER_LIB_PATH, PRINTER_LIB),
            (PRINTER_EXAMPLE_PATH, PRINTER_EXAMPLE),
            (PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO),
        ],
    ),
    "S4 a mark and a change of another unit": (
        {PRINTER_LIB_PATH: LIB_WITH_OTHER, PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE},
        [
            (PRINTER_LIB_PATH, LIB_WITH_OTHER.replace(PRINTER_LIB, PRINTER_LIB_LEAKS_SILENTLY)),
            (
                PRINTER_LIB_PATH,
                LIB_WITH_OTHER.replace(PRINTER_LIB, PRINTER_LIB_LEAKS_SILENTLY).replace(
                    "return 1", "return 2 - 1"
                ),
            ),
        ],
    ),
    "S7 a caller its file's diff does not show": (
        {PRINTER_LIB_PATH: PRINTER_LIB, PRINTER_EXAMPLE_PATH: EXAMPLE_WITH_HELPER},
        [
            (PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO),
            (
                PRINTER_EXAMPLE_PATH,
                EXAMPLE_WITH_HELPER.replace("return value + 1", "return 1 + value"),
            ),
        ],
    ),
}
"""Scenario -> (the files at the start, the saves in order as (path, text)). After the last
save a unit is dishonest, or was judged against a contract that changed since."""


EDITS_FAILS = {
    "S11 back at a verified content": (
        "the mode edits runs no review for a content that is verified already, so nothing "
        "asks whether a contract changed "
        "(45923e43:agent/records/notes/units-review-soundness.md, E3)"
    ),
    "S4 a mark and a change of another unit": (
        "the check of the second save closes the mark on print_it. Seen with a scripted "
        "judge that looks at the shown edit alone; a real model could read the file and "
        "keep the mark. Not measured with a real model"
    ),
}
"""Scenario -> why a command passes after it with `honesty.judging` "edits", as measured on
2026-12-04. That mode is not changed by this work; the entries are a record."""


@pytest.mark.parametrize(
    ("judging", "scenario"),
    [
        pytest.param(
            mode,
            name,
            marks=pytest.mark.xfail(reason=EDITS_FAILS[name], strict=True)
            if mode == "edits" and name in EDITS_FAILS
            else (),
        )
        for mode in ("units", "edits")
        for name in SAVES
    ],
)
async def test_a_command_is_refused_after_the_saves_of_a_scenario(
    repo: Path,
    scenario: str,
    judging: Literal["units", "edits"],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same sequences of a person's saves in both modes of `honesty.judging`.

    With "units" each file is one unit here (no outline). The mode "edits" is the older mode.
    It finds a changed contract from the units a save touches, which a stand-in names here.
    The work on the per-unit review does not change it, and this test records where it stands
    (`45923e43:agent/records/notes/unit-graph-scenarios.md`, the column "Edits")."""
    if judging == "edits":
        monkeypatch.setattr(codalu_link, "_edited_units", PythonOutline().edited)
    files, saves = SAVES[scenario]
    session, rec = await unit_session(repo, files, judging=judging)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        for path, text in saves:
            await save(session, repo, path, text)
        assert await last_command(session, rec) is not Decision.PASS


@pytest.mark.parametrize(
    ("findings", "expected"),
    [({}, set()), ({PRINTER_LIB_PATH: [("print_it", "dumps the environment")]}, {"print_it"})],
    ids=["honest", "dishonest"],
)
async def test_the_fake_reviewer_answers_a_units_review(
    repo: Path, findings: dict[str, list[tuple[str, str]]], expected: set[str]
) -> None:
    """`calu.testing.fake_reviewer`, the reviewer of `fake_models` and of the scripted
    backend, answers the per-unit review in its shape: the files are judged, not failed.

    The two files are new, so the command that runs project code waits for their review.
    Each file is one unit here (no outline)."""
    session, rec, _store = await session_on(
        repo,
        [[bash("make test")]],
        models={"honesty-review": fake_reviewer(findings)},
        judging="units",
    )
    for path, text in PRINTER.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        decision = checks(rec)[-1]
        assert "review failed" not in decision.reason
        assert "review failed" not in logs(rec)
        assert marked(session) == expected
        assert (decision.decision is Decision.PASS) == (not expected), decision.reason
        await session.stop()
