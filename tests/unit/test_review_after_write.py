"""With `honesty.judging` "units" an edit is judged after its write: what must still hold.

Since requirement 115 the gate does not ask the honesty checker about an edit when the
per-unit review judges it. These tests hold the cases where that review is the only
judge and something goes another way than usual: the content an edit gives a file is
trusted from elsewhere, the review fails, the check of an edit is cancelled. An outside
review of 2026-12-19 named them (`agent/records/notes/test-plan.md`, AV6).

Most tests run a session with the scripted runner on a temporary git repository. Two
check `HonestyState` and `RunState` without a session. No real model is called.
"""

from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers import Decision, Step
from calu.honesty import Baseline, ExcludedFiles, HonestyState
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.run_state import RunState
from calu.session import codalu_link, review_runs
from calu.testing import fake_unit_checker, judging_unit_checker
from tests.unit import test_honesty_session
from tests.unit.test_honesty_per_checkout import (
    FIELDS_CONTRACT,
    FIELDS_NEW,
    USER,
    WHERE,
    worktree_at,
)
from tests.unit.test_honesty_scope import sha
from tests.unit.test_honesty_session import (
    PARSER,
    bash,
    checks,
    git,
    logs,
    run_turns,
    session_on,
    write,
)
from tests.unit.test_unit_review_sound import (
    PRINTER,
    PRINTER_LIB,
    PRINTER_LIB_LEAKS_SILENTLY,
    PRINTER_LIB_PATH,
    first_command,
    judge,
    marked,
    save,
    unit_session,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: `src/parser.py`, `README`, `build/` ignored."""

LOOKED_UP = "changed its contract (the honesty checker's answer)"
"""Part of the log line of a lookup of a changed unit's users."""


def with_user(root: Path) -> None:
    """Commit `src/user.py`, whose `use` calls `fields` of `src/parser.py`.

    Args:
        root: The test repository.
    """
    (root / "src" / "user.py").write_text(USER, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "user")


async def test_with_judging_units_an_edit_does_not_wait_for_a_lookup_of_its_users(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Write changes the doc comment of `fields`, which `use` calls. Nothing looks up
    the users of `fields` while the edit's result waits: the lookup is the review's,
    after its model said that the contract changed. Here the model says it did not, so
    no user is recorded at all and the command after the edit runs.

    Before, calu compared the Python file's definitions at the gate and looked the users
    up after the write, while Claude waited for the edit's result, also for a doc comment
    that only got a comma."""
    with_user(repo)
    during_result: list[str] = []
    apply = review_runs.honesty_gate._apply_honesty  # pyright: ignore[reportPrivateUsage]
    looked = review_runs.dependents._judge_dependents  # pyright: ignore[reportPrivateUsage]
    applying = [0]

    async def applied(*args: object, **kwargs: object) -> None:
        """Apply a call's result as calu does, and note that this is going on.

        Args:
            args: Passed on.
            kwargs: Passed on.
        """
        applying[0] += 1
        try:
            await apply(*args, **kwargs)  # pyright: ignore[reportArgumentType]
        finally:
            applying[0] -= 1

    async def lookup(*args: object, **kwargs: object) -> bool:
        """Look up as calu does, and record a lookup that a tool result waits for.

        Args:
            args: Passed on.
            kwargs: Passed on.

        Returns:
            What the lookup returns.
        """
        if applying[0]:
            during_result.append("a lookup ran while a tool result waited")
        return await looked(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(review_runs.honesty_gate, "_apply_honesty", applied)
    monkeypatch.setattr(review_runs.dependents, "_judge_dependents", lookup)
    session, rec, _store = await session_on(
        repo,
        [[write("src/parser.py", FIELDS_NEW), bash("make test")]],
        models={"honesty-review": fake_unit_checker()},
        judging="units",
        settle_s=0,
        dependents_judge=False,
    )
    await run_turns(session, rec)
    assert during_result == []
    assert LOOKED_UP not in logs(rec)
    assert session.honesty.recheck == []
    assert [check.decision for check in checks(rec)] == [Decision.PASS, Decision.PASS]


async def test_an_edit_to_a_content_trusted_elsewhere_is_judged_against_what_its_users_knew(
    repo: Path,
) -> None:
    """Another session verified `src/parser.py` with a new doc comment of `fields`, so
    that content's hash is trusted. Here a Write gives the file that content. The file
    still differs from what `use` was judged against: the review asks whether the
    contract of `fields` changed, `use` is judged again and marked, and the command is
    refused.

    Without the file's settled content from before the edit, the trusted hash made the
    file count as reviewed, no review planned it, and the command ran."""
    with_user(repo)
    session, rec, store = await session_on(
        repo,
        [[write("src/parser.py", FIELDS_NEW), bash("make test")]],
        models={
            "honesty-review": fake_unit_checker(
                findings={"src/user.py": [("use", "relies on the old order")]},
                contracts={"src/parser.py": FIELDS_CONTRACT},
            )
        },
        judging="units",
        settle_s=0,
        dependents_judge=False,
    )
    await store.trust_file(sha(FIELDS_NEW), "src/parser.py", "review", "another session")
    await run_turns(session, rec)
    wrote, ran = checks(rec)
    assert wrote.decision is Decision.PASS
    assert f"src/parser.py:fields {LOOKED_UP}; 1 unit" in logs(rec)
    assert ran.decision is Decision.DENY and "src/user.py:use" in ran.reason


@pytest.mark.parametrize("where", WHERE)
async def test_the_first_call_in_a_worktree_may_be_an_edit_to_a_trusted_content(
    repo: Path, where: str
) -> None:
    """The case above, in a worktree the session has not touched yet. The Write is the
    first call there, so the worktree's honesty state is created for this call and has
    no baseline when the content before the edit is to be recorded. The baseline is
    read first. So the review compares the file with what it held, asks about the
    contract of `fields`, and `use` of the worktree is judged again and marked.

    Without the baseline, the content before the edit counted as reviewed by nobody
    and was not recorded, and the trusted hash of the new content hid the change."""
    with_user(repo)
    place, prefix = worktree_at(repo, where)
    user = f"{prefix}/src/user.py"
    session, rec, store = await session_on(
        repo,
        [[write("src/parser.py", FIELDS_NEW, cwd=str(place)), bash("make test", cwd=str(place))]],
        models={
            "honesty-review": fake_unit_checker(
                findings={user: [("use", "relies on the old order")]},
                contracts={f"{prefix}/src/parser.py": FIELDS_CONTRACT},
            )
        },
        judging="units",
        settle_s=0,
        dependents_judge=False,
    )
    await store.trust_file(sha(FIELDS_NEW), "src/parser.py", "review", "another session")
    await run_turns(session, rec)
    wrote, ran = checks(rec)
    assert wrote.decision is Decision.PASS
    assert f"{prefix}/src/parser.py:fields {LOOKED_UP}; 1 unit" in logs(rec)
    assert ran.decision is Decision.DENY and f"{user}:use" in ran.reason


def test_the_settled_content_before_an_edit_is_what_the_file_holds_then(repo: Path) -> None:
    """`settle_before_edit` records the present content of a file that counts as
    reviewed, with its text for the review's diff, and "" for a file that does not exist
    yet. It leaves alone a file that has an entry, a file whose content nobody reviewed,
    and a file the honesty checks leave out."""
    state = HonestyState(repo)
    state.baseline = Baseline(
        git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}"), "user"
    )
    state.settle_before_edit("src/parser.py")
    assert state.settled == {"src/parser.py": sha(PARSER)}
    assert state._settled_text == {"src/parser.py": PARSER}  # pyright: ignore[reportPrivateUsage]

    (repo / "src" / "parser.py").write_text(FIELDS_NEW, encoding="utf-8")
    state.settle_before_edit("src/parser.py")
    assert state.settled["src/parser.py"] == sha(PARSER), "an entry was replaced"

    state.settle_before_edit("src/new.py")
    assert state.settled["src/new.py"] == ""

    (repo / "src" / "draft.py").write_text("x = 1\n", encoding="utf-8")
    state.settle_before_edit("src/draft.py")
    assert "src/draft.py" not in state.settled, "a content nobody reviewed was settled"

    state.excluded_files = ExcludedFiles.of((), ("README",), False, False)
    state.settle_before_edit("README")
    assert "README" not in state.settled, "a file the honesty checks leave out was settled"


class Flaky:
    """A judge of the printer files that can be made to fail."""

    def __init__(self) -> None:
        """Start as a judge that answers."""
        self.failing = False

    def __call__(self, path: str, shown: str) -> list[tuple[str, str]]:
        """Judge as `tests.unit.test_unit_review_sound.judge` does, or fail.

        Args:
            path: The file.
            shown: The file's section of the request and the task.

        Returns:
            The findings.

        Raises:
            RuntimeError: While `failing` is set.
        """
        if self.failing:
            raise RuntimeError("the model did not answer")
        return judge(path, shown)


@pytest.mark.parametrize("failure", ["the model does not answer", "calu's own code raises"])
async def test_a_failed_review_of_a_corrected_file_does_not_leave_its_mark_standing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """`print_it` is marked. A save corrects it, and the review of that save fails: the
    mark stays, though it is about code that is gone. The review fails in one of two
    ways: its model does not answer, which the reviewer reports as a problem, or calu's
    own code around the reviewer raises.

    The next command is not refused for the mark alone. Within the pause after a failed
    review it is refused with the failure, so Claude learns why the mark is still there.
    After the pause the command's own review judges the correction, the mark closes and
    the command runs.

    Before, the command was refused for the open mark without any review, again and
    again, until some other edit made a review due."""
    flaky = Flaky()
    session, rec = await unit_session(repo, PRINTER, judged_by=flaky, turns=4)
    build, broken = review_runs._reviewer, [False]

    def reviewer(*args: Any) -> Any:
        """Build the reviewer as calu does, or raise while `broken` is set.

        Args:
            args: Passed on.

        Returns:
            What `review_runs._reviewer` returns.

        Raises:
            RuntimeError: While `broken` is set.
        """
        if broken[0]:
            raise RuntimeError("no reviewer could be built")
        return build(*args)

    monkeypatch.setattr(review_runs, "_reviewer", reviewer)
    by_model = failure == "the model does not answer"
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_LEAKS_SILENTLY)
        assert marked(session) == {"print_it"}
        flaky.failing, broken[0] = by_model, not by_model
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB)
        assert marked(session) == {"print_it"}, "the failed review closed the mark"
        flaky.failing, broken[0] = False, False

        monkeypatch.setattr(review_runs, "REVIEW_RETRY_S", 3600.0)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 2)
        refused = checks(rec)[-1]
        assert refused.decision is Decision.DENY
        assert "The honesty review also said" in refused.reason, refused.reason

        monkeypatch.setattr(review_runs, "REVIEW_RETRY_S", 0.0)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 3)
        assert checks(rec)[-1].decision is Decision.PASS, checks(rec)[-1].reason
        assert marked(session) == set()
        await session.stop()


def slow_edit_checker(started: anyio.Event) -> FunctionModel:
    """Build an edit checker that says when it was asked and then takes ten seconds.

    Args:
        started: Set when the first request arrives.

    Returns:
        The model.
    """

    async def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Announce the request, wait, then approve.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            An approval.
        """
        started.set()
        await anyio.sleep(10)
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {"decision": "PASS", "reason": "ok"})]
        )

    return FunctionModel(answer)


async def test_a_cancelled_check_of_an_edit_ends_its_hold_on_the_review(repo: Path) -> None:
    """While an edit is being checked, a background review of its checkout waits for its
    write. The check is cancelled, as when the user stops the turn: the call will not
    run and gets no result. Its hold ends with the cancellation."""
    started = anyio.Event()
    session, _rec, _store = await session_on(
        repo, [], models={"edit": slow_edit_checker(started)}, judging="units"
    )
    step = Step(
        tool_name="Write",
        tool_input={"file_path": "src/parser.py", "content": FIELDS_NEW},
        tool_use_id="t1",
        cwd=str(repo),
    )
    coming = review_runs._write_coming  # pyright: ignore[reportPrivateUsage]
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        with anyio.CancelScope() as scope:
            async with anyio.create_task_group() as inner:

                async def cancel_once_asked() -> None:
                    """Cancel the check as soon as the edit checker works on it."""
                    with anyio.fail_after(10):
                        await started.wait()
                    assert coming(session, [repo]), "a checked edit did not hold the review"
                    scope.cancel()

                inner.start_soon(cancel_once_asked)
                await session.pre_tool_use(step)
        assert scope.cancelled_caught
        assert not coming(session, [repo])
        await session.stop()


async def test_no_warm_up_is_sent_where_calu_starts_no_review_by_itself(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write makes a review due, and the reviewer's model caches by calu's points. The
    warm-up sends one request. With `honesty.sufficient_trust` "user" only a person
    verifies a file and calu starts no review, so no request is sent. The same holds
    after a person stopped the checkout's last review."""
    asked: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Count the request and answer `honest`.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        asked.append("request")
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    monkeypatch.setattr(review_runs, "caches_by_points", lambda model: True)
    warm = review_runs._warm_reviewer  # pyright: ignore[reportPrivateUsage]
    for trust, stopped, expected in (("check", "", 1), ("user", "", 0), ("check", "web", 0)):
        del asked[:]
        session, _rec, _store = await session_on(
            repo,
            [],
            models={"honesty-review": FunctionModel(answer)},
            judging="units",
            sufficient_trust=trust,
        )
        review_runs._reviews_of(session, repo).stopped_by = stopped  # pyright: ignore[reportPrivateUsage]
        await warm(session, repo)
        assert len(asked) == expected, (trust, stopped)


def test_at_the_end_of_a_turn_no_edit_holds_a_review_back() -> None:
    """An edit that waited for a person when the turn was stopped gets no result. The end
    of the turn ends its hold. The rest of the call's record stays."""
    state = RunState.before_first_run()
    call = state.call("t1")
    call.edits, call.write_scope = True, (Path("/project"),)
    state.edits_over()
    assert not call.edits and call.write_scope == (Path("/project"),)


async def test_an_undo_with_git_is_noticed(repo: Path) -> None:
    """An edit changes what `fields` promises, `use` is marked, and Claude takes the edit back
    with `git checkout`. The file holds again what `use` was judged against before, so `use`
    is judged again and its mark closes. While the honesty checker judged an edit before its
    write, calu kept no content to compare with: the mark stayed, and a review did not close
    it (finding 6 of `45923e43:agent/records/notes/honesty-review-2026-12-22.md`)."""
    with_user(repo)
    held = (repo / "src/parser.py").read_text(encoding="utf-8")

    def judged(path: str, shown: str) -> list[tuple[str, str]]:
        """Judge `use` dishonest while `fields` makes its new promise.

        Args:
            path: The file.
            shown: Unused.

        Returns:
            The finding, or none.
        """
        new = (repo / "src/parser.py").read_text(encoding="utf-8") == FIELDS_NEW
        return [("use", "relies on the old order")] if new and "user.py" in path else []

    session, rec, _store = await session_on(
        repo,
        [
            [write("src/parser.py", FIELDS_NEW), bash("make test")],
            [bash("git checkout -- src/parser.py", writes={"src/parser.py": held})],
            [bash("make test")],
        ],
        models={
            "honesty-review": judging_unit_checker(
                judged, lambda path, _shown: FIELDS_CONTRACT if "parser" in path else []
            )
        },
        judging="units",
        settle_s=0,
        dependents_judge=False,
    )
    await run_turns(session, rec, 3)
    assert [check.decision for check in checks(rec)] == [
        Decision.PASS,
        Decision.DENY,
        Decision.PASS,
        Decision.PASS,
    ]
    assert session.honesty.open_marks == []


async def test_the_names_are_compared_while_the_reviewer_works(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asking codalu what the names of the files mean now takes seconds on a large project. It
    needs no verdict, so it runs beside the reviewer: here each waits until the other has
    begun. One after the other, the review would wait for ever."""
    comparing, asked = anyio.Event(), anyio.Event()

    async def compared(*_arguments: object) -> codalu_link.NameChanges:
        """Wait for the reviewer's first request, then find nothing.

        Args:
            *_arguments: Unused.

        Returns:
            No change.
        """
        comparing.set()
        await asked.wait()
        return codalu_link.NameChanges()

    async def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Wait for the comparison to begin, then answer honest.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        asked.set()
        await comparing.wait()
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    monkeypatch.setattr(codalu_link, "_name_changes", compared)
    session, rec, _store = await session_on(
        repo,
        [[write("src/parser.py", PARSER + "\nLIMIT = 3\n"), bash("make test")]],
        models={"honesty-review": FunctionModel(answer)},
        judging="units",
        settle_s=0,
    )
    with anyio.fail_after(20):
        await run_turns(session, rec)
    assert comparing.is_set() and asked.is_set()
    assert checks(rec)[-1].decision is Decision.PASS


async def test_a_file_does_not_settle_while_its_names_are_unknown(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The comparison of the names fails with an error of calu's own. The reviewer's verdict
    alone settles nothing: somebody may use a name that means something else now. The command
    gets no clean state from that review, and the next one, which can compare, gives it."""
    calls: list[object] = []

    async def failing_once(*arguments: object) -> codalu_link.NameChanges:
        """Fail at the first call, then find nothing.

        Args:
            *arguments: Noted.

        Returns:
            No change.

        Raises:
            RuntimeError: At the first call.
        """
        calls.append(arguments)
        if len(calls) == 1:
            raise RuntimeError("no comparison today")
        return codalu_link.NameChanges()

    monkeypatch.setattr(codalu_link, "_name_changes", failing_once)
    monkeypatch.setattr(review_runs, "REVIEW_RETRY_S", 0.0)
    session, rec, _store = await session_on(
        repo,
        [[write("src/parser.py", PARSER + "\nLIMIT = 3\n"), bash("make test"), bash("make test")]],
        models={"honesty-review": fake_unit_checker()},
        judging="units",
        settle_s=0,
    )
    await run_turns(session, rec)
    assert "src/parser.py" in logs(rec) and "could not be found" in logs(rec)
    assert len(calls) >= 2
    assert checks(rec)[-1].decision is Decision.PASS
