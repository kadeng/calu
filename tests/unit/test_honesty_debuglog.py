"""What the debug log says about codalu, the users of a changed unit, and a whole review.

A reader of the log has to see when a worker started, when a checkout was opened and why,
every request with its outcome, and for each changed unit whether codalu or the word search
decided, with the reason. For a review it has to show why each unit was judged and where
the time went. The scenarios are those of `tests/unit/test_codalu_enforce.py` and of
`tests/unit/test_unit_review_sound.py`. The tests with the real program are skipped where
it is not built.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu import debuglog, dependents
from calu.codalu import views
from calu.codalu.sweep import DISMISSES
from calu.config import CodaluConfig, DebugLogConfig
from calu.refindex.launch import plain
from calu.session import Session, codalu_link
from calu.session import dependents as session_dependents
from tests.unit import test_honesty_session
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_enforce import BINARY, enforcing
from tests.unit.test_codalu_service import FAKE, scripted
from tests.unit.test_honesty_session import (
    PRINTER_EXAMPLE_PATH,
    PRINTER_LIB_PATH,
    PRINTER_LIB_SAYS_SO,
)
from tests.unit.test_unit_review_sound import (
    PRINTER,
    changed_promise,
    first_command,
    judge_unit,
    last_command,
    marked,
    save,
    unit_session,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

LINE = re.compile(r"^\S+ \S+ (WARNING|INFO|DEBUG) +\S+  (.*?)(?: \(took [\d.]+ s\))?$")
"""A line of the log: the time, the level, the label, the text, and at DEBUG the duration."""


def read(path: Path, level: str | None = None) -> list[str]:
    """Read the texts of a debug log's lines, without times and durations.

    Args:
        path: The log's file.
        level: Only the lines of this level; None for all.

    Returns:
        The texts in the order written. The test fails on a line of another form.
    """
    found: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        matched = LINE.match(line)
        assert matched, line
        if level is None or matched.group(1) == level:
            found.append(matched.group(2))
    return found


class Logged:
    """The debug log of one test, at level DEBUG, and what it holds."""

    def __init__(self, path: Path) -> None:
        """Open the log.

        Args:
            path: The file to write.
        """
        self.path = path
        self.log = debuglog.open_log("DEBUG", str(path), "demo")

    def use(self, session: Session) -> None:
        """Make the log the session's.

        Args:
            session: The session.
        """
        session._debug = self.log  # pyright: ignore[reportPrivateUsage]

    def lines(self, level: str | None = None) -> list[str]:
        """Read the texts of the log's lines, without times and durations.

        Args:
            level: Only the lines of this level; None for all.

        Returns:
            The texts in the order written. The test fails on a line of another form.
        """
        return read(self.path, level)

    def one(self, start: str) -> str:
        """Return the one line that begins with a text.

        Args:
            start: The beginning of the line's text.

        Returns:
            The line's text; the test fails unless exactly one line begins so.
        """
        found = [text for text in self.lines() if text.startswith(start)]
        assert len(found) == 1, (start, self.lines())
        return found[0]


@pytest.fixture
def logged(tmp_path: Path) -> Iterator[Logged]:
    """A debug log at level DEBUG that is the current one during the test.

    Args:
        tmp_path: The test's temporary directory; the log is written below it.

    Yields:
        The log.
    """
    found = Logged(tmp_path / "debug" / "trace.log")
    with debuglog.use(found.log):
        yield found


def test_a_request_is_named_without_the_texts_it_carries() -> None:
    """A `view` request carries whole file texts. The log line gives their number. A reply
    is described by its view and the length of its lists."""
    texts = {"a.py": "SECRET = 1\n", "b.py": None}
    view = "0123456789ab" + "c" * 52
    assert views.asked("view", {"base": view, "files": texts}) == "view base=0123456789ab files=2"
    assert views.asked("impact", {"view": "v2", "targets": ["m.f", "m.g"]}) == (
        "impact view=v2 targets=m.f,m.g"
    )
    files = [f"f{number}.py" for number in range(views.NAMES_SHOWN + 1)]
    assert views.asked("open", {"root": "/r", "analysis": files}) == "open root=/r analysis=4"
    long = views.asked("outline", {"view": "v2", "path": "p" * (debuglog.ARGUMENT_CHARS + 50)})
    assert long == "outline view=v2 path=" + "p" * debuglog.ARGUMENT_CHARS + "…"
    assert views.answered({"view": view, "sites": [1, 2], "coverage_gaps": []}) == (
        "view 0123456789ab, 2 sites, 0 coverage_gaps"
    )
    assert views.answered({"module": "m"}) == "answered"


async def test_the_log_shows_the_worker_the_opening_and_what_codalu_decided(
    repo: Path, monkeypatch: pytest.MonkeyPatch, logged: Logged
) -> None:
    """`Store.save` of the scenario `search_and_codalu_differ`, in enforce mode. The log
    has the worker's start, the opening of the checkout with its reason, the `impact`
    request at DEBUG, the decision with the sites by answer, and the units recorded. A
    second lookup opens nothing again. Closing the session stops the worker."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/search_and_codalu_differ", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    store = "src/app/store.py"
    change = dependents.ContractChange(store, "Store.save", 8, "keeps it here", "and there")
    session, _rec = await enforcing(repo)
    logged.use(session)
    assert await session_dependents._judge_dependents(session, [change])  # pyright: ignore[reportPrivateUsage]
    assert logged.one("codalu: worker 1 started").startswith(
        f"codalu: worker 1 started for {repo} ({BINARY})"
    )
    opened = logged.one("codalu: opened")
    assert re.fullmatch(
        re.escape(f"codalu: opened {repo} (the session holds no view of it): ")
        + r"\d+ file\(s\) read, users reported in \d+",
        opened,
    ), opened
    asked = logged.one("codalu: impact")
    assert re.fullmatch(
        r"codalu: impact view=[0-9a-f]{12} targets=app\.store\.Store\.save type_oracles=1: "
        r"view [0-9a-f]{12}, 9 sites, .*0 coverage_gaps",
        asked,
    ), asked
    assert asked in logged.lines("DEBUG")
    assert logged.one(f"honesty: users of {store}:Store.save: codalu decides") == (
        f"honesty: users of {store}:Store.save: codalu decides: sites: 1 covered, "
        "6 reaches, 1 ruled_out, 1 unknown; 8 unit(s) to judge again"
    )
    assert logged.one(f"honesty: users of {store}:Store.save: 8 unit(s) found").startswith(
        f"honesty: users of {store}:Store.save: 8 unit(s) found, 8 of them not judged with "
        "the change already, 8 recorded to judge again: "
    )
    assert logged.lines("WARNING") == []

    again = dependents.ContractChange(store, "Store.save", 8, "and there", "elsewhere")
    assert await session_dependents._judge_dependents(session, [again])  # pyright: ignore[reportPrivateUsage]
    logged.one("codalu: opened")
    logged.one("codalu: worker 1 started")
    await codalu_link._close(session)  # pyright: ignore[reportPrivateUsage]
    assert logged.one("codalu: worker stopped") == f"codalu: worker stopped for {repo}"


async def test_the_log_says_why_the_word_search_decides(
    repo: Path, monkeypatch: pytest.MonkeyPatch, logged: Logged
) -> None:
    """In enforce mode, each case in which codalu does not decide gets one line with its
    reason: a change of a file's top level, a unit codalu refuses to outline, and a worker
    that dies, which is a failure and written at WARNING with the request that got no
    reply. The scripted worker stands in for the program."""
    test_honesty_session.with_caller(repo)
    control = repo.parent / "control.json"
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    cause = "src/parser.py:fields"
    decides = f"honesty: users of {cause}: the word search decides: "

    async def looked_up(plan: str, qualname: str = "fields") -> None:
        """Look up the users of a changed unit with the worker scripted by `plan`.

        Args:
            plan: The worker's script, as JSON.
            qualname: The changed unit; "" for the file's top level.
        """
        control.write_text(plan, "utf-8")
        session, _rec = await enforcing(repo, FAKE)
        logged.use(session)
        change = dependents.ContractChange("src/parser.py", qualname, 1, "a", "b")
        assert await session_dependents._judge_dependents(session, [change])  # pyright: ignore[reportPrivateUsage]
        await codalu_link._close(session)  # pyright: ignore[reportPrivateUsage]

    await looked_up("{}", qualname="")
    assert logged.one("honesty: users of src/parser.py:: the word search decides") == (
        "honesty: users of src/parser.py:: the word search decides: codalu is not asked "
        "about the top level of a file"
    )
    assert not [text for text in logged.lines() if text.startswith("codalu:")]

    await looked_up('{"refuse": "outline"}')
    assert logged.one(decides) == (
        decides + "codalu has no answer for this unit: it does not read the file or names "
        "no such unit"
    )
    refused = logged.one("codalu: outline")
    assert refused.startswith("codalu: outline view=") and ": refused: " in refused
    assert logged.lines("WARNING") == []

    logged.path.write_text("", "utf-8")
    await looked_up('{"die_on": "outline"}')
    warnings = logged.lines("WARNING")
    assert len(warnings) == 3, warnings
    assert warnings[0].startswith("codalu: outline view=") and ": no reply: " in warnings[0]
    assert warnings[0].endswith("(failure 1 of 2 of this session)")
    assert warnings[1].startswith(f"honesty: codalu: {repo}: CodaluLost: ")
    assert warnings[2] == decides + "the request to codalu failed (CodaluLost)"


async def test_a_program_that_is_missing_is_said_once_and_then_named_as_the_reason(
    repo: Path, logged: Logged
) -> None:
    """With no program at the place the setting names, codalu is switched off for the
    session. The log has that as a WARNING, and each lookup after it names it as the
    reason for the word search."""
    test_honesty_session.with_caller(repo)
    missing = repo.parent / "no-codalu-here"
    session, _rec = await enforcing(repo, missing)
    logged.use(session)
    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    for _lookup in range(2):
        assert await session_dependents._judge_dependents(session, [change])  # pyright: ignore[reportPrivateUsage]
    off = f"no program at `{missing}`"
    assert logged.lines("WARNING") == [f"honesty: codalu is switched off for this session: {off}"]
    reasons = [text for text in logged.lines() if "the word search decides" in text]
    assert (
        reasons
        == [
            "honesty: users of src/parser.py:fields: the word search decides: the session "
            f"does not use codalu in this checkout ({off})"
        ]
        * 2
    )


async def test_a_unit_called_by_convention_is_named_as_such(
    repo: Path, monkeypatch: pytest.MonkeyPatch, logged: Logged
) -> None:
    """`Bag.__len__` of the scenario `special_methods`: codalu reports no place for
    `len(bag)`, so the search decides, and the log says that this is the reason.
    `Bag.__init__`, which codalu has places for, is decided by codalu."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/special_methods", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec = await enforcing(repo)
    logged.use(session)
    model = "src/pkg/model.py"
    for name in ("__len__", "__init__"):
        change = dependents.ContractChange(model, f"Bag.{name}", 2, "a", "b")
        assert await session_dependents._judge_dependents(session, [change])  # pyright: ignore[reportPrivateUsage]
    await codalu_link._close(session)  # pyright: ignore[reportPrivateUsage]
    assert logged.one(f"honesty: users of {model}:Bag.__len__: the word search decides") == (
        f"honesty: users of {model}:Bag.__len__: the word search decides: the language "
        "calls this unit by a convention, and codalu reports no such use"
    )
    logged.one(f"honesty: users of {model}:Bag.__init__: codalu decides: sites: ")


async def test_the_sweep_gets_a_line_with_its_places_requests_and_dismissals(
    repo: Path, monkeypatch: pytest.MonkeyPatch, logged: Logged
) -> None:
    """`Store.save` of the scenario `unknown_sites`, with a sweep model that dismisses
    three of the six undecided places in its one request. The sweep's line and the
    decision's line both say so, and the request is at DEBUG with its tokens."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/unknown_sites", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)

    def dismiss(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        groups = [{"sites": ["s1-s3"], "reason": "sockets of the test", "verdict": DISMISSES}]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": groups})])

    change = dependents.ContractChange("src/shop/store.py", "Store.save", 2, "a", "b")
    session, _rec = await enforcing(repo, judge=True, sweep=FunctionModel(dismiss))
    logged.use(session)
    assert await session_dependents._judge_dependents(session, [change])  # pyright: ignore[reportPrivateUsage]
    await codalu_link._close(session)  # pyright: ignore[reportPrivateUsage]
    assert logged.one("codalu sweep: shop.store.Store.save: 6 undecided") == (
        "codalu sweep: shop.store.Store.save: 6 undecided place(s) in 1 model request(s): "
        "3 dismissed"
    )
    request = logged.one("codalu sweep: shop.store.Store.save: a request about")
    assert re.fullmatch(
        r"codalu sweep: shop\.store\.Store\.save: a request about 6 place\(s\) answered "
        r"\(\d+ input, \d+ output tokens\)",
        request,
    ), request
    assert request in logged.lines("DEBUG")
    decided = logged.one("honesty: users of src/shop/store.py:Store.save: codalu decides")
    assert decided.endswith(
        "; 3 unit(s) to judge again; the sweep dismissed 3 of 6 undecided place(s): "
        "3 x 'sockets of the test'"
    )


def in_order(texts: list[str], expected: list[str]) -> None:
    """Check that some lines stand in a log in a given order, with other lines between.

    Args:
        texts: The log's lines.
        expected: For each line, a regular expression that has to match the whole line.
    """
    at = 0
    for pattern in expected:
        matching = [n for n in range(at, len(texts)) if re.fullmatch(pattern, texts[n])]
        assert matching, (pattern, texts[at:])
        at = matching[0] + 1


async def test_one_log_explains_a_review_from_its_plan_to_its_end(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The owner's two printer files, in full enforce mode, with the session's own debug
    log at DEBUG. The first review judges both new files. Then a save makes `print_it`
    dump the environment and say so, which `main` does not say.

    The log names, in this order: why each unit of a file gets a task; what codalu said
    the judged units use; the batch with its tasks; an answer with its verdict, model
    requests, tool calls and tokens; the name that means another unit; that codalu decided
    the users of `print_it`; and the end of the review after one round, because the units
    that use the name were judged with it just now. After the save it names the contract
    question about `print_it`, why a second round ran, and the verdict on `main`."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    path = tmp_path / "trace.log"
    session, rec = await unit_session(repo, PRINTER, changed_promise, judged_by=judge_unit)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session.config.honesty.codalu = CodaluConfig(mode="enforce", binary=str(BINARY))
    session.config.debug_log = DebugLogConfig(level="DEBUG", path=str(path))
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert marked(session) == {"main"}
        await last_command(session, rec)
    example, lib = re.escape(PRINTER_EXAMPLE_PATH), re.escape(PRINTER_LIB_PATH)
    tokens = r"\d+ input tokens, \d+ of them from the cache, \d+ output tokens\)"
    uses_name = re.escape(f"(uses {PRINTER_LIB_PATH}:print_it, whose contract changed)")
    in_order(
        read(path),
        [
            rf"honesty: review: units of {example}: honesty tasks: \(top level\) \(its text "
            r"changed\), main \(its text changed\); new: \(top level\), main",
            r"honesty: review: codalu named what 4 unit\(s\) use: 1 definition\(s\) with "
            r"their contract, 1 expression\(s\) not resolved",
            rf"honesty reviewer: batch of 2 file\(s\) \({example}, {lib}\): \d+ characters "
            r"shared by 4 task\(s\), 2 of them with the contracts of what the unit uses",
            rf"honesty reviewer: task {example} \(top level\): answered honest "
            rf"\(1 model request\(s\), 0 tool call\(s\), {tokens}",
            r"honesty: review: names that mean another unit than in the judged state: 1 "
            rf"with code to judge again \(the first: {example}:print_hello_world\)",
            r"honesty: review ended after 1 round\(s\): ran",
            rf"honesty: review: units of {lib}: honesty tasks: print_it \(its text "
            r"changed\); contract questions: print_it",
            rf"honesty reviewer: task {lib} print_it: answered honest, contract changed "
            rf"\(1 model request\(s\), 0 tool call\(s\), {tokens}",
            rf"honesty: users of {lib}:print_it: codalu decides: sites: 2 reaches; "
            r"2 unit\(s\) to judge again",
            r"honesty: review: units to judge again were newly recorded \(from the "
            r"reviewer's contracts: False, from unit verdicts: True, from names that mean "
            r"another unit: False\); a further round judges them",
            r"honesty: review: round 2 of at most 3 begins: the round before recorded new "
            r"units to judge again",
            rf"honesty: review: units of {example}: honesty tasks: \(top level\) "
            rf"{uses_name}, main {uses_name}",
            rf"honesty reviewer: task {example} main: answered dishonest \(1 model "
            rf"request\(s\), 0 tool call\(s\), {tokens}",
        ],
    )
