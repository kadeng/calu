"""The per-unit honesty review keeps its invariant: scenarios with models that judge by content.

`agent/records/notes/unit-graph-design.md`, section 1: when the state is clean, every unit
was judged honest against the contracts that the units it uses have now. Each test replays
a sequence of saves from `agent/records/notes/units-review-soundness.md` (section 6) with
`honesty.judging` "units" and ends with a command that runs project code. The scripted
models answer from what a request shows them, so a test passes only if the review showed
the change that matters. No real model is called, and no language server is started: each
file is one unit here.

Every test writes small Python files below the test repository.
"""

import re
from collections.abc import Sequence
from pathlib import Path

import anyio
import pytest

import calu.session
from calu.checkers import Decision
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.session import Session
from calu.testing import ContractJudge, Judge, judging_unit_checker
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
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
) -> tuple[Session, Recorder]:
    """Build a session with per-unit judging on files that git does not track.

    Side effects: writes `files` below `repo`.

    Args:
        repo: The test repository.
        files: Path -> text of each file to write before the session starts.
        contracts: How the scripted model answers which contracts changed.
        seen: Gets (path, first line of the task) of every request.
        judged_by: How the scripted model judges honesty.

    Returns:
        The session, whose script has two turns that each run `make test`, and its recorder.
    """
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    model = judging_unit_checker(judged_by, contracts, seen)
    session, rec, _store = await session_on(
        repo,
        [[bash("make test")], [bash("make test")]],
        models={"honesty": model, "honesty-review": model},
        judging="units",
        settle_s=0.02,
        check_human_edits=True,
        dependents=True,
        dependents_judge=False,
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

    Without the settled content the second diff showed one doc comment line, this model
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
    start = {PRINTER_LIB_PATH: PRINTER_LIB_SAYS_SO, PRINTER_EXAMPLE_PATH: PRINTER_EXAMPLE_SAYS}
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


async def test_a_mark_closed_by_a_person_still_has_the_contract_followed(repo: Path) -> None:
    """Scenario 10: print_it changes honestly, a false finding marks it, a person closes it.

    The contract answer of that review was not used. The file is honest now and not
    settled, so the next review asks which contracts changed, and main is judged. Without
    the settled content the state was clean after the person's click."""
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

    session, rec = await unit_session(repo, PRINTER, judged_by=judge_wrong_once)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        (mark,) = session.honesty.open_marks
        assert mark.symbol == "print_it"
        await session.clear_mark(mark.id, client="test")
        assert await last_command(session, rec) is not Decision.PASS
        assert marked(session) == {"main"}


async def test_the_users_are_recorded_before_the_verdict_is(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 9: while the code that uses a changed unit is looked up, the state is not clean.

    The lookup is wrapped: when it starts, the changed file must still be unreviewed.
    Before, the verdict was applied first, and a command sent during the lookup passed."""
    session, rec = await unit_session(repo, PRINTER)
    unreviewed_at_lookup: list[tuple[str, ...]] = []
    lookup = session._judge_dependents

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

    monkeypatch.setattr(session, "_judge_dependents", watched)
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
    real = calu.session.find_dependents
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

    monkeypatch.setattr(calu.session, "find_dependents", find)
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
