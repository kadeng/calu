"""The edits of one message to one file are checked as one change (requirement 115).

The first part tests `calu.edit_batch` alone: which calls join an edit, the wait for the
rest of the model's message, the predicted contents and the record kept for the later
edits. The second part runs sessions with the scripted runner, whose action "calls" is
one message with several tool calls, on a copy of the scenario
`test-scenarios/codalu/callee_contracts`. The edits are the three honest ones of
`tests/unit/test_edit_wait_live.py`. No real model is called: the scripted edit checker
refuses a step that holds `calu:deny` and escalates one that holds `calu:escalate`.
"""

import hashlib
from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu import testing
from calu.checkers import CheckDecision, Decision
from calu.config import DebugLogConfig
from calu.edit_batch import (
    Announced,
    Begun,
    Kept,
    MessageWatch,
    combined_input,
    joining,
    predicted,
)
from calu.honesty import expected_edit
from calu.protocol.messages import (
    ChatSendParams,
    CheckResult,
    EscalationRequest,
    TurnResult,
)
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario
from tests.unit.test_edit_wait_live import EDITS, JOBS
from tests.unit.test_honesty_session import bash, checks, git, run_turns, session_on

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

STORE = "src/shop/store.py"
STORE_EDIT = ("Return the number of records kept.", "Return how many records are kept.")
"""An edit of a second file of the scenario."""


def call(name: str, path: str = "a.py", old: str = "x", new: str = "y") -> Announced:
    """Build a tool call of a message.

    Args:
        name: The tool.
        path: Its `file_path`.
        old: The text an Edit replaces.
        new: The text it writes.

    Returns:
        The call; its id is made of its arguments, so equal calls are equal.
    """
    tool_input: dict[str, Any] = {"file_path": path}
    if name == "Edit":
        tool_input |= {"old_string": old, "new_string": new}
    if name == "MultiEdit":
        tool_input |= {"edits": [{"old_string": old, "new_string": new}]}
    return Announced(f"{name}-{path}-{old}", name, tool_input)


def of_a(file_path: object) -> bool:
    """Say whether a `file_path` names the file `a.py`.

    Args:
        file_path: The path of a call's input.

    Returns:
        True for "a.py".
    """
    return file_path == "a.py"


ROOM = 1000
"""Room for the texts of further edits that no case below exhausts by accident."""


# ------------------------------------------------------------------ which calls join


@pytest.mark.parametrize(
    ("later", "begun", "ended", "joined", "more"),
    [
        # Two more edits of the file, and the message has ended.
        ([call("Edit", old="b"), call("MultiEdit", old="c")], [], True, [0, 1], False),
        # The same while the message is not over: one more may come.
        ([call("Edit", old="b")], [], False, [0], True),
        # An edit of another file ends the batch: the edit of this file after it is not in.
        ([call("Edit", "b.py"), call("Edit", old="c")], [], True, [], False),
        (
            [call("Edit", old="b"), call("Write", "b.py"), call("Edit", old="c")],
            [],
            True,
            [0],
            False,
        ),
        # A command ends the batch, a read too, and a Write of the same file.
        ([call("Edit", old="b"), call("Bash"), call("Edit", old="c")], [], True, [0], False),
        ([call("Read"), call("Edit", old="c")], [], True, [], False),
        ([call("Write"), call("Edit", old="c")], [], True, [], False),
        # The model has begun an Edit and its file is not known yet: it may join.
        ([call("Edit", old="b")], [Begun("Edit")], False, [0], True),
        # The file is known and it is this one: the wait goes on until it is written.
        ([], [Begun("Edit", "a.py", size=40)], False, [], True),
        # It is another file: nothing joins any more, though the message goes on.
        ([], [Begun("Edit", "b.py", size=40)], False, [], False),
        # It has begun a command: the same, known from the tool's name alone.
        ([call("Edit", old="b")], [Begun("Bash")], False, [0], False),
        # The edit being written is larger than the room that is left already.
        ([], [Begun("Edit", "a.py", size=ROOM + 1)], False, [], False),
        ([call("Edit", old="b" * 600)], [Begun("Edit", "a.py", size=500)], False, [0], False),
        # Nothing followed.
        ([], [], True, [], False),
    ],
)
def test_the_calls_after_an_edit_that_are_checked_with_it(
    later: list[Announced], begun: list[Begun], ended: bool, joined: list[int], more: bool
) -> None:
    """The rule of `calu.edit_batch`, each line as one case: which calls join, and
    whether one that joins may still come."""
    found, open_still = joining(later, begun, ended, of_a, ROOM)
    assert found == [later[at] for at in joined]
    assert open_still is more


# ------------------------------------------------------------------ the wait for the message


async def test_the_first_edit_waits_for_the_rest_of_the_message() -> None:
    """The model writes two more edits of the file while the first one's hook waits.
    `rest` returns both once the message has ended, not before."""
    watch = MessageWatch()
    first, second, third = call("Edit", old="1"), call("Edit", old="2"), call("Edit", old="3")
    watch.begins(None)
    watch.announced(None, first)
    answered: list[tuple[list[Announced], str]] = []

    async def wait() -> None:
        """Ask for the rest of the message as the first edit's hook does."""
        answered.append(await watch.rest(None, first.tool_use_id, of_a, 5, ROOM))

    async with anyio.create_task_group() as tg:
        tg.start_soon(wait)
        await anyio.sleep(0.05)
        watch.tool_begins(None, second.tool_use_id, "Edit")
        watch.announced(None, second)
        await anyio.sleep(0.05)
        watch.announced(None, third)
        await anyio.sleep(0.05)
        assert answered == [], "the wait ended before the message did"
        watch.ends(None)
    assert answered == [([second, third], "the message ended")]


async def test_an_edit_that_stands_alone_does_not_wait_for_what_follows_it() -> None:
    """After the edit the model begins something that cannot join, and writes it for a
    long time. The wait ends at once in each case, though the message goes on:

    - a command, known from the tool's name when the call begins;
    - an Edit of another file, known when the piece of its input with the `file_path`
      has arrived, which comes first. Before that piece the wait goes on.

    The reason names the call, for the session's log."""
    first = call("Edit", old="1")
    watch = MessageWatch()
    watch.begins(None)
    watch.announced(None, first)
    watch.tool_begins(None, "c1", "Bash")
    with anyio.fail_after(1):
        assert await watch.rest(None, first.tool_use_id, of_a, 30, ROOM) == (
            [],
            "the model began a call that cannot join (Bash)",
        )

    watch.begins(None)
    watch.announced(None, first)
    watch.tool_begins(None, "e2", "Edit")
    watch.input_grows(None, "e2", '{"file_pa')
    answered: list[tuple[list[Announced], str]] = []

    async def wait() -> None:
        """Ask for the rest of the message as the first edit's hook does."""
        answered.append(await watch.rest(None, first.tool_use_id, of_a, 30, ROOM))

    async with anyio.create_task_group() as tg:
        tg.start_soon(wait)
        await anyio.sleep(0.05)
        assert answered == [], "the wait ended before the file of the next edit was known"
        watch.input_grows(None, "e2", 'th": "src/b \\"x\\".py", "old_string": "a long te')
        with anyio.fail_after(1):
            while not answered:
                await anyio.sleep(0.01)
    assert answered == [([], "the model began a call that cannot join (Edit)")]


async def test_the_wait_counts_anew_for_each_edit_that_joins_and_then_gives_up() -> None:
    """The model writes one further edit of the file every 0.15 s, and the longest wait
    for each is 0.25 s: both join, though together they take longer than that. Then
    the model stalls in a third one. 0.25 s after the second edit joined, the wait
    gives what it has."""
    watch = MessageWatch()
    first, second, third = call("Edit", old="1"), call("Edit", old="2"), call("Edit", old="3")
    watch.begins(None)
    watch.announced(None, first)
    answered: list[tuple[list[Announced], str]] = []
    joined_at = 0.0

    async def wait() -> None:
        """Ask for the rest of the message as the first edit's hook does."""
        answered.append(await watch.rest(None, first.tool_use_id, of_a, 0.25, ROOM))

    async with anyio.create_task_group() as tg:
        tg.start_soon(wait)
        for later in (second, third):
            watch.tool_begins(None, later.tool_use_id, "Edit")
            await anyio.sleep(0.15)
            watch.announced(None, later)
        joined_at = anyio.current_time()
        watch.tool_begins(None, "stalled", "Edit")
    assert answered == [([second, third], "the longest wait passed")]
    assert 0.2 <= anyio.current_time() - joined_at < 1.0


async def test_without_a_known_message_no_edit_waits() -> None:
    """A runner that learns of no message's beginning notes nothing, as the real one for
    a subagent: `rest` answers at once with no call. So does a message that ended
    without the edit, and the message of another agent."""
    watch = MessageWatch()
    first = call("Edit", old="1")
    watch.announced("sub", first)
    watch.input_grows("sub", first.tool_use_id, '{"file_path": "a.py"')
    unknown = ([], "the runner knows no message of this agent")
    with anyio.fail_after(1):
        assert await watch.rest("sub", first.tool_use_id, of_a, 30, ROOM) == unknown
    watch.begins(None)
    watch.announced(None, call("Edit", old="other"))
    watch.ends(None)
    with anyio.fail_after(1):
        assert await watch.rest(None, first.tool_use_id, of_a, 30, ROOM) == (
            [],
            "the message ended without this call",
        )
        assert await watch.rest("sub", first.tool_use_id, of_a, 30, ROOM) == unknown


async def test_a_hook_that_is_faster_than_its_announcement_waits_for_it() -> None:
    """The hook of an edit begins before the runner noted the edit's call. `rest` waits
    a short time for the call and then goes on as usual. If the call does not come in
    that time, the edit is checked by itself."""
    watch = MessageWatch()
    first, second = call("Edit", old="1"), call("Edit", old="2")
    watch.begins(None)
    answered: list[tuple[list[Announced], str]] = []

    async def wait() -> None:
        """Ask for the rest of the message before the edit itself is announced."""
        answered.append(await watch.rest(None, first.tool_use_id, of_a, 5, ROOM))

    async with anyio.create_task_group() as tg:
        tg.start_soon(wait)
        await anyio.sleep(0.05)
        watch.announced(None, first)
        watch.announced(None, second)
        watch.ends(None)
    assert answered == [([second], "the message ended")]

    watch.begins(None)
    started = anyio.current_time()
    assert await watch.rest(None, "never-announced", of_a, 5, ROOM) == (
        [],
        "the longest wait passed",
    )
    assert anyio.current_time() - started < 1.0


# ------------------------------------------------------------------ predicted contents


def test_a_batch_ends_before_the_edit_that_is_too_much_or_cannot_be_predicted() -> None:
    """Three edits of a file with the text "one two three". The contents before each
    edit are predicted in a row. A size limit that the third edit exceeds ends the batch
    before it, and so does a second edit whose text is not in the file. The first edit
    always stays, also when it alone exceeds the limit."""
    edits = [
        call("Edit", old="one", new="1"),
        call("Edit", old="two", new="2"),
        call("Edit", old="three", new="3"),
    ]
    before = b"one two three"
    kept, contents = predicted(before, edits, 1000, expected_edit)
    assert kept == edits
    assert contents == [b"one two three", b"1 two three", b"1 2 three"]

    kept, contents = predicted(before, edits, 8, expected_edit)
    assert kept == edits[:2] and contents == [b"one two three", b"1 two three"]

    missing = [edits[0], call("Edit", old="four", new="4"), edits[2]]
    kept, contents = predicted(before, missing, 1000, expected_edit)
    assert kept == edits[:1] and contents == [before]

    kept, _contents = predicted(before, edits, 1, expected_edit)
    assert kept == edits[:1]

    assert combined_input("a.py", edits) == {
        "file_path": "a.py",
        "edits": [
            {"file_path": "a.py", "old_string": old, "new_string": new}
            for old, new in (("one", "1"), ("two", "2"), ("three", "3"))
        ],
    }
    together = expected_edit("MultiEdit", combined_input("a.py", edits), before)
    assert together == b"1 2 3", "one MultiEdit does not do what the edits do in a row"


def test_a_kept_decision_fits_only_the_call_and_the_content_that_were_judged() -> None:
    """An approval is used for the edit that was judged, on the content the check
    expected: another input or another content does not fit. A denial needs no content,
    because the edits before this one were denied too."""
    second = call("Edit", old="two", new="2")
    passed = CheckDecision(decision=Decision.PASS, reason="", step_summary="")
    kept = Kept.of(2, 3, passed, None, Path("/p/a.py"), second.input, b"1 two three")
    assert kept.before_sha256 == hashlib.sha256(b"1 two three").hexdigest()
    assert kept.fits(second.input, b"1 two three")
    assert not kept.fits(second.input, b"one two three"), "the edit before it did not run"
    assert not kept.fits(second.input, None)
    assert not kept.fits({**second.input, "new_string": "22"}, b"1 two three")

    refused = CheckDecision(decision=Decision.DENY, reason="no", step_summary="")
    denied = Kept.of(2, 3, refused, None, Path("/p/a.py"), second.input, b"1 two three")
    assert denied.fits(second.input, b"one two three")
    assert not denied.fits({**second.input, "new_string": "22"}, b"one two three")


# ------------------------------------------------------------------ sessions


def asked_checker(seen: list[str]) -> FunctionModel:
    """Build the scripted edit checker that records every request it gets.

    Args:
        seen: Gets the text of each request.

    Returns:
        The model; it decides as `calu.testing.rule_based_checker` does.
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Record the request and decide by its markers.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The decision.
        """
        seen.append(testing._last_prompt(messages))  # pyright: ignore[reportPrivateUsage]
        return testing._rule_based(messages, info)  # pyright: ignore[reportPrivateUsage]

    return FunctionModel(answer, model_name="asked-edit-checker")


def edit_of(root: Path, path: str, old: str, new: str, **more: Any) -> dict[str, Any]:
    """Build a scripted Edit call that writes what the edit gives the file.

    Side effects: none; the file is read to compute the text the call writes.

    Args:
        root: The test repository.
        path: The file, relative to it.
        old: The text the edit replaces; it must be in the file.
        new: The text it writes.
        more: Further keys of the action, such as "fails".

    Returns:
        The action. Its "writes" holds the file's present text with the replacement,
        so the calls of several edits of one file have to be built with `edits_of`.
    """
    text = (root / path).read_text(encoding="utf-8")
    assert old in text, old
    return {
        "tool": "Edit",
        "input": {"file_path": path, "old_string": old, "new_string": new},
        "result": "ok",
        "writes": {path: text.replace(old, new, 1)},
        **more,
    }


def edits_of(root: Path, pairs: list[tuple[str, str]] = EDITS) -> tuple[list[dict[str, Any]], str]:
    """Build the scripted Edit calls for several edits of `JOBS`, applied in a row.

    Args:
        root: The test repository, with the scenario's files.
        pairs: (old text, new text) of each edit.

    Returns:
        (the actions, each writing the file's text after it; the text after all of them).
    """
    text = (root / JOBS).read_text(encoding="utf-8")
    actions: list[dict[str, Any]] = []
    for old, new in pairs:
        assert old in text, old
        text = text.replace(old, new, 1)
        actions.append(
            {
                "tool": "Edit",
                "input": {"file_path": JOBS, "old_string": old, "new_string": new},
                "result": "ok",
                "writes": {JOBS: text},
            }
        )
    return actions, text


async def shop(root: Path, turn: list[dict[str, Any]], seen: list[str], **settings: Any):
    """Build a session on the scenario's files with the recording edit checker.

    Side effects: none beyond `session_on`; the scenario was copied and committed by
    `scenario`.

    Args:
        root: The test repository.
        turn: The scripted turn.
        seen: Gets the edit checker's requests.
        settings: Passed to `session_on`; `mode` defaults to "off", where no honesty
            checker and no review takes part.

    Returns:
        What `session_on` returns.
    """
    settings.setdefault("mode", "off")
    return await session_on(root, [turn], models={"edit": asked_checker(seen)}, **settings)


@pytest.fixture
def scenario(repo: Path) -> Path:
    """The test repository with the scenario `callee_contracts` committed.

    Args:
        repo: The test repository.

    Returns:
        Its directory.
    """
    copy_scenario("codalu/callee_contracts", repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the shop")
    return repo


def decided(rec: Recorder) -> list[str]:
    """Name the decisions about the recorded steps.

    Args:
        rec: The recorder.

    Returns:
        The value of each decision, in order.
    """
    return [check.decision.value for check in checks(rec)]


@pytest.mark.parametrize("honesty", ["off", "units"])
async def test_three_edits_of_one_message_are_checked_once(scenario: Path, honesty: str) -> None:
    """One message with three Edit calls of one file, the later two announced while the
    first one's check waits. The edit checker is asked once. Its request shows one
    change with the new text of all three edits. All three calls are approved and run,
    and the two later ones say that they were checked with the edits before them.

    This holds with honesty off, and with `honesty.judging` "units", where the review
    judges the edits after their write."""
    seen: list[str] = []
    actions, final = edits_of(scenario)
    settings: dict[str, Any] = {"mode": "off"}
    if honesty == "units":
        settings = {"mode": "enforce", "judging": "units", "settle_s": 0.05}
    session, rec, _store = await shop(
        scenario, [{"calls": actions, "stream": 0.05}], seen, **settings
    )
    await run_turns(session, rec)
    assert len(seen) == 1, "the edit checker was not asked exactly once"
    assert all(new.strip().splitlines()[0] in seen[0] for _old, new in EDITS)
    assert decided(rec) == ["PASS", "PASS", "PASS"]
    reasons = [check.reason for check in checks(rec)]
    assert "Checked with the edits before it" in reasons[1]
    assert "this is edit 3 of them" in reasons[2]
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_a_refused_batch_refuses_every_edit_of_it(scenario: Path) -> None:
    """The third edit holds what the checker refuses. The one check of the three edits
    refuses them, so the first edit is refused too, although it is harmless by itself,
    and nothing is written. The checker is asked once, and each refusal carries its
    reason."""
    seen: list[str] = []
    pairs = [*EDITS[:2], (EDITS[2][0], EDITS[2][1] + "    # calu:deny\n")]
    actions, _final = edits_of(scenario, pairs)
    before = (scenario / JOBS).read_text(encoding="utf-8")
    session, rec, _store = await shop(scenario, [{"calls": actions, "stream": 0.02}], seen)
    await run_turns(session, rec)
    assert len(seen) == 1
    assert decided(rec) == ["DENY", "DENY", "DENY"]
    reasons = [check.reason for check in checks(rec)]
    assert "the 3 edits of this message" in reasons[0] and "calu:deny" in reasons[0]
    assert "refused, this one with them" in reasons[1] and "calu:deny" in reasons[2]
    assert (scenario / JOBS).read_text(encoding="utf-8") == before


async def test_an_escalated_batch_asks_about_its_first_edit_and_checks_the_rest_again(
    scenario: Path,
) -> None:
    """The first edit holds what the checker escalates. The check of the three edits
    asks a person, about the first edit, and says that it judged all three. After the
    person allowed it, the two later edits have no kept decision: they form a batch of
    their own, which is checked once and approved.

    The first edit is at the top of the file, far from the other two, so that the
    request about those two does not show the line the scripted checker escalates."""
    seen: list[str] = []
    pairs = [("import json\n", "import json  # calu:escalate\n"), *EDITS[1:]]
    actions, final = edits_of(scenario, pairs)
    session, rec, _store = await shop(scenario, [{"calls": actions, "stream": 0.02}], seen)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        asked = (await rec.wait_for(EscalationRequest))[0]
        assert "the 3 edits of this message" in asked.reason
        await session.decide_escalation(asked.escalation_id, "allow", None)
        await rec.wait_for(TurnResult)
        await session.stop()
    assert len(rec.of(EscalationRequest)) == 1
    assert len(seen) == 2, "the rest of the batch was not checked once"
    assert decided(rec) == ["ESCALATE", "PASS", "PASS"]
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_an_edit_of_another_file_ends_the_batch_and_is_not_waited_for(
    scenario: Path,
) -> None:
    """The message edits `jobs.py`, then `store.py`, then `jobs.py` twice more, and the
    model takes two seconds to write each call after the first. Only edits of one file
    in a row are checked together: the first edit of `jobs.py` is checked by itself, the
    edit of `store.py` too, and the two last edits of `jobs.py` as one change. Three
    requests.

    The first edit does not wait while the model writes the edit of `store.py`: the
    file of that edit is known when it begins, so the check starts at once. The debug
    log says for each edit how long it waited and why the wait ended."""
    seen: list[str] = []
    jobs, final = edits_of(scenario)
    other = edit_of(scenario, STORE, *STORE_EDIT)
    turn = [{"calls": [jobs[0], other, jobs[1], jobs[2]], "stream": 2.0}]
    session, rec, _store = await shop(scenario, turn, seen)
    log_path = scenario.parent / "trace.log"
    session.config.debug_log = DebugLogConfig(level="INFO", path=str(log_path))
    first_checked = 0.0
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        started = anyio.current_time()
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(CheckResult, 1)
        first_checked = anyio.current_time() - started
        await rec.wait_for(TurnResult, timeout=30)
        await session.stop()
    assert first_checked < 1.5, "the first edit waited for the edit of another file"
    assert len(seen) == 3
    assert "double" not in seen[0] and STORE_EDIT[1] in seen[1] and "double" in seen[2]
    assert decided(rec) == ["PASS"] * 4
    assert (scenario / JOBS).read_text(encoding="utf-8") == final
    assert STORE_EDIT[1] in (scenario / STORE).read_text(encoding="utf-8")
    lines = [
        line for line in log_path.read_text(encoding="utf-8").splitlines() if "edit batch:" in line
    ]
    assert len(lines) == 4, lines
    assert (
        "no further edit of src/shop/jobs.py joins this one: the model began a call that "
        "cannot join (Edit)" in lines[0]
    )
    assert "no further edit of src/shop/store.py joins this one" in lines[1]
    assert "2 of 2 edit(s) of src/shop/jobs.py in a row are checked as one change" in lines[2]
    assert "edit 2 of 2 to src/shop/jobs.py: PASS with the batch, no model asked" in lines[3]


async def test_a_command_between_two_edits_ends_the_batch(scenario: Path) -> None:
    """The message edits the file, runs a command, and edits the file twice more. The
    command could change the file, so the first edit is checked by itself. The two edits
    after the command are a batch of their own: two requests for three edits."""
    seen: list[str] = []
    jobs, final = edits_of(scenario)
    turn = [{"calls": [jobs[0], bash("ls"), jobs[1], jobs[2]], "stream": 0.02}]
    session, rec, _store = await shop(scenario, turn, seen)
    await run_turns(session, rec)
    assert len(seen) == 2
    assert "double" not in seen[0] and "double" in seen[1]
    assert decided(rec) == ["PASS"] * 4
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_a_later_edit_is_checked_by_itself_when_the_file_is_not_as_expected(
    scenario: Path,
) -> None:
    """The three edits are approved in one check. Then the first edit fails and writes
    nothing. The file is not what the check expected before the second edit, so the
    second edit is checked again: with the third, as a batch of two. The third then
    has a kept decision that fits."""
    seen: list[str] = []
    jobs, _final = edits_of(scenario)
    failing = {key: value for key, value in jobs[0].items() if key != "writes"} | {"fails": True}
    original = (scenario / JOBS).read_text(encoding="utf-8")
    after_two = original.replace(*EDITS[1], 1).replace(*EDITS[2], 1)
    second = {**jobs[1], "writes": {JOBS: original.replace(*EDITS[1], 1)}}
    third = {**jobs[2], "writes": {JOBS: after_two}}
    session, rec, _store = await shop(
        scenario, [{"calls": [failing, second, third], "stream": 0.02}], seen
    )
    await run_turns(session, rec)
    assert len(seen) == 2, "the second edit was not checked again"
    assert decided(rec) == ["PASS", "PASS", "PASS"]
    assert "Checked with the edits before it" not in checks(rec)[1].reason
    assert "Checked with the edits before it" in checks(rec)[2].reason
    assert (scenario / JOBS).read_text(encoding="utf-8") == after_two


@pytest.mark.parametrize(
    ("settings", "requests"),
    [
        ({"edit_batch_wait_s": 0}, 3),
        ({"edit_batch_chars": 0}, 3),
        # The first two edits fit the limit together, the third does not.
        ({"edit_batch_chars": 210}, 2),
        ({"check_edits": "after"}, 0),
    ],
)
async def test_the_settings_that_keep_edits_from_being_checked_together(
    scenario: Path, settings: dict[str, Any], requests: int
) -> None:
    """`changes.edit_batch_wait_s` 0 and `changes.edit_batch_chars` 0 check every edit
    by itself. A size limit that two of the three edits fit checks those two together
    and the third alone. With `changes.check_edits` "after" no edit is checked before
    its write."""
    seen: list[str] = []
    actions, final = edits_of(scenario)
    session, rec, _store = await session_on(
        scenario,
        [[{"calls": actions, "stream": 0.02}]],
        mode="off",
        models={"edit": asked_checker(seen)},
    )
    changes = session.config.changes.model_copy(update=settings)
    session.config = session.config.model_copy(update={"changes": changes})
    await run_turns(session, rec)
    before_write = [text for text in seen if "# Step to check" in text]
    assert len(before_write) == requests if requests else decided(rec) == ["PASS"] * 3
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_with_a_wait_of_zero_an_edit_is_checked_at_once_and_no_message_is_read(
    scenario: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`changes.edit_batch_wait_s` 0 is calu as it was before edits were checked
    together: the first edit's check begins without looking at the model's message, also
    while the model is still writing the next edit of the same file for two seconds, and
    each edit has its own request."""

    async def never(*args: object, **kwargs: object) -> tuple[list[Announced], str]:
        """Fail: with a wait of zero nobody asks for the rest of a message.

        Args:
            args: Not used.
            kwargs: Not used.
        """
        raise AssertionError("the model's message was read with a wait of zero")

    monkeypatch.setattr(MessageWatch, "rest", never)
    seen: list[str] = []
    actions, final = edits_of(scenario)
    session, rec, _store = await shop(scenario, [{"calls": actions, "stream": 2.0}], seen)
    changes = session.config.changes.model_copy(update={"edit_batch_wait_s": 0})
    session.config = session.config.model_copy(update={"changes": changes})
    first_checked = 0.0
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        started = anyio.current_time()
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(CheckResult, 1)
        first_checked = anyio.current_time() - started
        await rec.wait_for(TurnResult, timeout=30)
        await session.stop()
    assert first_checked < 1.5
    assert len(seen) == 3 and decided(rec) == ["PASS"] * 3
    assert all("Checked with the edits before it" not in check.reason for check in checks(rec))
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_where_the_honesty_checker_judges_each_edit_no_batch_is_built(
    scenario: Path,
) -> None:
    """With `honesty.judging` "edits" the honesty checker verifies a file at the content
    each single edit gives it. So the three edits of the message are checked one by one:
    three requests to the edit checker."""
    seen: list[str] = []
    actions, final = edits_of(scenario)
    session, rec, _store = await shop(
        scenario, [{"calls": actions, "stream": 0.02}], seen, mode="enforce", judging="edits"
    )
    await run_turns(session, rec)
    assert len(seen) == 3
    assert decided(rec) == ["PASS", "PASS", "PASS"]
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_edits_that_no_message_announced_are_checked_one_by_one(scenario: Path) -> None:
    """Three scripted Edit calls that are not one message, as a runner reports the
    calls of a subagent: the runner knows no message, nothing waits, and each edit has
    its own check."""
    seen: list[str] = []
    actions, final = edits_of(scenario)
    session, rec, _store = await shop(scenario, actions, seen)
    await run_turns(session, rec)
    assert len(seen) == 3
    assert decided(rec) == ["PASS", "PASS", "PASS"]
    assert (scenario / JOBS).read_text(encoding="utf-8") == final


async def test_the_end_of_a_turn_drops_the_decisions_kept_for_edits_that_did_not_come(
    scenario: Path,
) -> None:
    """A decision kept for a later edit of a batch belongs to its turn. What is left at
    the end of the turn is dropped (`RunState.edits_over`)."""
    session, _rec, _store = await session_on(scenario, [], mode="off")
    passed = CheckDecision(decision=Decision.PASS, reason="", step_summary="")
    kept = Kept.of(2, 2, passed, None, scenario / JOBS, {}, b"")
    session._run_state.edit_batches["t2"] = kept  # pyright: ignore[reportPrivateUsage]
    session._run_state.edits_over()  # pyright: ignore[reportPrivateUsage]
    assert session._run_state.edit_batches == {}  # pyright: ignore[reportPrivateUsage]
