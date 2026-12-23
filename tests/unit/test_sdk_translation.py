"""Translating the Agent SDK's messages into calu's events (`calu.harness.adapters.claude`).

The fake runner covers the session's behaviour; this covers the layer below it, which turns what
the SDK reports into what the checkers, the clients and the database see. The subagent
life-cycle messages are the interesting part: nothing else tracks whether a background subagent
is still running, and the web interface and `calu attach` show exactly this.
"""

from pathlib import Path
from typing import Any, cast

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TaskNotificationMessage,
    TaskStartedMessage,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from calu.config import ClaudeConfig
from calu.harness.adapters.claude.sdk_runner import SdkRunner, command_output, tool_result_text
from calu.protocol.messages import AgentInfo, AgentsUpdate, TurnResult


def runner(tmp_path: Path) -> SdkRunner:
    """Build a runner without starting anything.

    Args:
        tmp_path: A workspace directory.

    Returns:
        The runner.
    """
    return SdkRunner(tmp_path, ClaudeConfig())


def test_a_tool_result_is_rendered_for_a_human_and_a_checker() -> None:
    """The result text reaches a checker and a client, so every shape has to render."""
    assert tool_result_text(None) == ""
    assert tool_result_text("plain") == "plain"
    assert tool_result_text([{"type": "text", "text": "one"}, {"type": "text", "text": "two"}]) == (
        "one\ntwo"
    )
    # A block that is not text is named rather than dropped silently.
    assert tool_result_text([{"type": "image", "source": {}}]) == "[image]"
    assert tool_result_text([{"nothing": True}]) == "[block]"
    assert tool_result_text(["not a dict"]) == "[block]"
    assert tool_result_text(42) == "42"
    # Too long is cut, and says that it was.
    cut = tool_result_text("x" * 50, limit=10)
    assert cut.startswith("x" * 10)
    assert "truncated" in cut
    assert tool_result_text("x" * 10, limit=10) == "x" * 10  # exactly the limit is not cut


def test_a_started_subagent_is_tied_to_its_tool_call(tmp_path: Path) -> None:
    """The SDK's task id and the Agent tool call id are two names for one subagent."""
    sdk = runner(tmp_path)
    sdk.agents["call-1"] = AgentInfo(agent_id="call-1", description="review the diff")
    events = sdk._translate(
        TaskStartedMessage(
            subtype="task_started",
            data={},
            task_id="task-9",
            description="review the diff",
            uuid="u1",
            session_id="claude-1",
            tool_use_id="call-1",
        )
    )
    assert sdk._task_to_tool_use == {"task-9": "call-1"}
    assert sdk.agents["call-1"].sdk_agent_id == "task-9"
    update = events[0]
    assert isinstance(update, AgentsUpdate)
    assert [info.agent_id for info in update.agents] == ["call-1"]

    # A task calu never saw as a tool call is remembered but reported about nothing.
    assert (
        sdk._translate(
            TaskStartedMessage(
                subtype="task_started",
                data={},
                task_id="task-x",
                description="",
                uuid="u2",
                session_id="claude-1",
                tool_use_id="unknown-call",
            )
        )
        == []
    )


def test_the_status_of_a_subagent_follows_its_notifications(tmp_path: Path) -> None:
    """The statuses "completed" and "failed" are kept. Any other status means the task stopped."""
    sdk = runner(tmp_path)
    sdk.agents["call-1"] = AgentInfo(agent_id="call-1")

    def notify(status: str) -> str:
        """Send one notification and return the agent's status afterwards.

        Args:
            status: The status the SDK reports.

        Returns:
            The status calu recorded.
        """
        events = sdk._translate(
            TaskNotificationMessage(
                subtype="task_notification",
                data={},
                task_id="t",
                status=cast(Any, status),
                output_file="",
                summary="",
                uuid="u3",
                session_id="claude-1",
                tool_use_id="call-1",
            )
        )
        assert [type(event) for event in events] == [AgentsUpdate]
        return sdk.agents["call-1"].status

    assert notify("completed") == "completed"
    assert notify("failed") == "failed"
    assert notify("cancelled") == "stopped"
    assert notify("anything else") == "stopped"

    # A notification about a subagent calu does not know changes nothing.
    assert (
        sdk._translate(
            TaskNotificationMessage(
                subtype="task_notification",
                data={},
                task_id="t",
                status="completed",
                output_file="",
                summary="",
                uuid="u4",
                session_id="claude-1",
                tool_use_id="other",
            )
        )
        == []
    )


def agent_call(sdk: SdkRunner, call: str) -> None:
    """Let Claude call the Agent tool, as the stream reports it.

    Args:
        sdk: The runner.
        call: Id of the call.
    """
    tool_input = {"description": call, "prompt": "look"}
    sdk._translate(
        AssistantMessage(content=[ToolUseBlock(id=call, name="Agent", input=tool_input)], model="m")
    )


def agent_answer(sdk: SdkRunner, call: str, error: bool, details: Any) -> dict[str, str] | None:
    """Report the result of an Agent call and return the statuses the clients are told.

    Args:
        sdk: The runner.
        call: Id of the call.
        error: Whether the result is an error.
        details: The result's `tool_use_result`.

    Returns:
        Description -> status of every subagent; None if the clients are told nothing.
    """
    events = sdk._translate(
        UserMessage(
            content=[ToolResultBlock(tool_use_id=call, content="text", is_error=error)],
            tool_use_result=details,
        )
    )
    updates = [event for event in events if isinstance(event, AgentsUpdate)]
    return {info.description: info.status for info in updates[0].agents} if updates else None


def test_a_refused_subagent_does_not_stay_running(tmp_path: Path) -> None:
    """Stabilization run, R9: an Agent call that a checker or a person refuses starts nothing.

    Claude Code answers such a call with an error result whose details are a text, and sends no
    notification. The subagent beside it, launched in the same message, goes on.
    """
    sdk = runner(tmp_path)
    for call in ("refused", "launched", "no details"):
        agent_call(sdk, call)
    launch = {"status": "async_launched", "agentId": "a2", "isAsync": True}
    assert agent_answer(sdk, "launched", False, launch) == {
        "refused": "running",
        "launched": "running",
        "no details": "running",
    }
    assert agent_answer(sdk, "refused", True, "Error: calu denied this step") == {
        "refused": "failed",
        "launched": "running",
        "no details": "running",
    }
    assert agent_answer(sdk, "no details", True, None) == {
        "refused": "failed",
        "launched": "running",
        "no details": "failed",
    }


def test_an_error_result_keeps_the_status_a_notification_gave(tmp_path: Path) -> None:
    """A subagent that the user stopped is reported as stopped before its call's error result."""
    sdk = runner(tmp_path)
    agent_call(sdk, "stopped")
    sdk.agents["stopped"].status = "stopped"
    assert agent_answer(sdk, "stopped", True, "Error: stopped") is None
    assert sdk.agents["stopped"].status == "stopped"


def test_an_interrupt_stops_a_waiting_subagent_call(tmp_path: Path) -> None:
    """The user's interrupt is no failure of the subagent."""
    sdk = runner(tmp_path)
    agent_call(sdk, "waiting")
    sdk._interrupting = True
    assert agent_answer(sdk, "waiting", True, "Error: interrupted") == {"waiting": "stopped"}


def test_a_result_message_ends_the_turn_and_records_the_session(tmp_path: Path) -> None:
    """`TurnResult` is what a client shows as the end of a turn, and what `--batch` waits for."""
    sdk = runner(tmp_path)
    events = sdk._translate(
        ResultMessage(
            subtype="success",
            duration_ms=1200,
            duration_api_ms=900,
            is_error=False,
            num_turns=3,
            session_id="claude-5",
            total_cost_usd=0.012,
            result="done",
        )
    )
    assert sdk.session_id == "claude-5"
    assert [type(event) for event in events] == [TurnResult]
    result = events[0]
    assert isinstance(result, TurnResult)
    assert (result.session_id, result.result, result.num_turns) == ("claude-5", "done", 3)
    assert result.is_error is False
    assert result.cost_usd == pytest.approx(0.012)

    # An error turn keeps its subtype, which is what the session logs and a client shows.
    errored = sdk._translate(
        ResultMessage(
            subtype="error_during_execution",
            duration_ms=1,
            duration_api_ms=1,
            is_error=True,
            num_turns=1,
            session_id="claude-5",
            total_cost_usd=None,
            result=None,
        )
    )
    assert isinstance(errored[0], TurnResult)
    assert errored[0].is_error and errored[0].subtype == "error_during_execution"
    assert errored[0].result == ""  # None becomes "", so a client can print it


def test_the_session_id_arrives_with_the_init_message(tmp_path: Path) -> None:
    """Claude's own session id is what `--resume` and a fork need, so it is taken early."""
    sdk = runner(tmp_path)
    assert sdk._translate(SystemMessage(subtype="init", data={"session_id": "claude-7"})) == []
    assert sdk.session_id == "claude-7"
    # Another system message does not clear it.
    assert sdk._translate(SystemMessage(subtype="something", data={})) == []
    assert sdk.session_id == "claude-7"
    # An init without an id leaves what is known.
    assert sdk._translate(SystemMessage(subtype="init", data={})) == []
    assert sdk.session_id == "claude-7"


def test_what_claude_code_says_it_is_asking_about_is_collected() -> None:
    """The SDK says to show its own prompt sentence rather than rebuild one.

    See agent/records/PLAN.md D60.
    """
    from calu.harness.adapters.claude.sdk_runner import permission_prompt

    class Context:
        """A stand-in for the SDK's permission context."""

        title = "Allow network connection to example.net?"
        description = "the sandbox allows only the configured domains"
        decision_reason = None
        blocked_path = None

    said = permission_prompt(Context())
    assert said.startswith("Allow network connection to example.net?")
    assert "only the configured domains" in said

    # A path that triggered the request is named, and repeated text is not doubled.
    class WithPath:
        """A request about a file outside the allowed directories."""

        title = "Claude wants to read /etc/shadow"
        description = "Claude wants to read /etc/shadow"
        decision_reason = "the sandbox denies this path"
        blocked_path = "/etc/shadow"

    said = permission_prompt(WithPath())
    assert said.count("Claude wants to read /etc/shadow") == 1
    assert "the path it asked for: /etc/shadow" in said
    assert "the sandbox denies this path" in said

    # An older CLI says nothing, and that is not an error.
    assert permission_prompt(object()) == ""


@pytest.mark.anyio
async def test_the_runner_puts_the_prompt_on_the_step(tmp_path: Path) -> None:
    """`can_use_tool` is where a capability request arrives, and the step must carry it.

    The test calls the runner's real `can_use_tool` callback with a gate that records the
    `asked_about` of the step it is asked to decide. Nothing is started.
    """
    from claude_agent_sdk import ToolPermissionContext

    from calu.checkers.model import Step
    from tests.unit.test_sdk_runner import AllowAll

    asked: list[Step] = []

    class Recording(AllowAll):
        """Records the step that `ask` receives."""

        async def ask(self, step: Step) -> Any:
            asked.append(step)
            return await super().ask(step)

    context = ToolPermissionContext(
        tool_use_id="call-1", title="Allow network connection to example.net?"
    )
    options = runner(tmp_path)._options(Recording(), None)
    assert options.can_use_tool is not None
    await options.can_use_tool("SandboxNetworkAccess", {}, context)
    assert [step.asked_about for step in asked] == ["Allow network connection to example.net?"]


def test_tools_without_a_route_are_named_once(tmp_path: Path) -> None:
    """D154: CLI 2.1.319 offers tools calu never routed on purpose (RemoteTrigger, Artifact,
    ...). They go to the default route; the user hears once which ones they are."""
    from calu.checkers.policy import Route
    from calu.protocol.messages import Log

    sdk = SdkRunner(tmp_path, ClaudeConfig(), tool_routes={"Artifact": Route.ESCALATE})
    tools = [
        "Bash",
        "Read",
        "Edit",
        "WebFetch",
        "RemoteTrigger",
        "Artifact",
        "mcp__x__y",
        "CronCreate",
    ]
    first = sdk._translate(SystemMessage(subtype="init", data={"session_id": "c", "tools": tools}))
    (warning,) = first
    assert isinstance(warning, Log) and warning.level == "warning"
    assert "CronCreate, RemoteTrigger" in warning.message, "sorted, routed and MCP tools left out"
    assert "Artifact" not in warning.message and "mcp__" not in warning.message
    again = sdk._translate(SystemMessage(subtype="init", data={"session_id": "c", "tools": tools}))
    assert again == [], "once per session, not per turn"


def test_the_turn_result_carries_the_running_background_tasks(tmp_path: Path) -> None:
    """D158: `background_tasks_changed` lists Claude Code's running background tasks."""
    from claude_agent_sdk import ResultMessage

    sdk = runner(tmp_path)
    tasks = [{"task_id": "b1", "task_type": "local_bash"}, {"task_id": "w1"}]
    assert (
        sdk._translate(SystemMessage(subtype="background_tasks_changed", data={"tasks": tasks}))
        == []
    )

    def result() -> ResultMessage:
        return ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="s",
        )

    (turn,) = sdk._translate(result())
    assert isinstance(turn, TurnResult) and turn.background_tasks == 2
    sdk._translate(SystemMessage(subtype="background_tasks_changed", data={"tasks": []}))
    (turn,) = sdk._translate(result())
    assert isinstance(turn, TurnResult) and turn.background_tasks == 0


def test_a_rate_limit_report_becomes_a_usage_update_with_every_known_limit(tmp_path: Path):
    from claude_agent_sdk.types import RateLimitEvent, RateLimitInfo

    from calu.protocol.messages import UsageUpdate

    runner = SdkRunner(tmp_path, ClaudeConfig())
    first = RateLimitEvent(
        rate_limit_info=RateLimitInfo(
            status="allowed_warning",
            resets_at=1_800_000_000,
            rate_limit_type="five_hour",
            utilization=0.82,
        ),
        uuid="u1",
        session_id="s",
    )
    (event,) = runner._translate(first)
    assert isinstance(event, UsageUpdate)
    (limit,) = event.rate_limits
    assert (limit.type, limit.status, limit.utilization) == ("five_hour", "allowed_warning", 0.82)
    assert limit.resets_at is not None and limit.resets_at.year == 2027
    second = RateLimitEvent(
        rate_limit_info=RateLimitInfo(status="allowed", rate_limit_type="seven_day"),
        uuid="u2",
        session_id="s",
    )
    (event,) = runner._translate(second)
    assert isinstance(event, UsageUpdate)
    assert [entry.type for entry in event.rate_limits] == ["five_hour", "seven_day"]


@pytest.mark.anyio
async def test_a_side_question_and_a_model_change_need_a_connected_client(tmp_path: Path):
    from calu.harness.api import ModelChangeFailed, SideQuestionFailed

    runner = SdkRunner(tmp_path, ClaudeConfig())
    with pytest.raises(SideQuestionFailed, match="no Claude session is running"):
        await runner.side_question("anything?")
    with pytest.raises(ModelChangeFailed, match="no Claude session is running"):
        await runner.set_model("opus")
    assert await runner.context_usage() is None


@pytest.mark.anyio
async def test_a_side_question_goes_out_as_the_control_request_of_the_cli(tmp_path: Path):
    from calu.harness.api import SideQuestionFailed

    sent: list[tuple[dict, float]] = []

    class Query:
        """Stands in for the SDK's control channel."""

        answer: object = {"response": "Two callers.", "synthetic": False}

        async def _send_control_request(self, request: dict, timeout: float = 60.0) -> object:
            """Record the request and return the scripted answer."""
            sent.append((request, timeout))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    class Client:
        """Stands in for a connected `ClaudeSDKClient`."""

        _query = Query()

    runner = SdkRunner(tmp_path, ClaudeConfig())
    runner._client = Client()  # type: ignore[assignment]
    assert await runner.side_question("How many?", [("Before?", "Yes.")]) == "Two callers."
    assert sent == [
        (
            {
                "subtype": "side_question",
                "question": "How many?",
                "history": [{"question": "Before?", "response": "Yes."}],
            },
            180.0,
        )
    ]
    Client._query.answer = {"response": None}
    with pytest.raises(SideQuestionFailed, match="returned no answer"):
        await runner.side_question("And now?")
    Client._query.answer = Exception("Side question cancelled")
    with pytest.raises(SideQuestionFailed, match="Side question cancelled"):
        await runner.side_question("And now?")


def _result(num_turns: int) -> ResultMessage:
    """Build the result message of a turn with this many model calls."""
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=0,
        is_error=False,
        num_turns=num_turns,
        session_id="claude-5",
        total_cost_usd=0.0,
        result="",
    )


def test_a_slash_command_that_claude_code_runs_itself_is_reported_as_the_users_input(
    tmp_path: Path,
) -> None:
    """Measured with a real Claude Code (CLI 2.1.327): `/cost`, `/context`, `/compact` and
    `/clear` are not replayed as user messages; only their effect arrives. The client never
    saw the message taken in, and it stayed "pending for the next turn" for ever."""
    from claude_agent_sdk import AssistantMessage, TextBlock, UserMessage

    from calu.protocol.messages import AssistantText, Log, UserInput

    sdk = runner(tmp_path)
    # /cost: a text Claude Code wrote itself, then the end of a turn without a model call.
    sdk._human_texts.append(("/cost", []))
    events = sdk._translate(
        AssistantMessage(content=[TextBlock(text="Estimated cost: $0.00")], model="<synthetic>")
    )
    assert [type(event) for event in events] == [UserInput, AssistantText]
    assert isinstance(events[0], UserInput)
    assert (events[0].text, events[0].source) == ("/cost", "user")
    # One line stays as it is; aligned plain lines keep their line breaks in a code fence;
    # Markdown (the table of /context) stays Markdown.
    assert isinstance(events[1], AssistantText) and events[1].text == "Estimated cost: $0.00"
    assert command_output("Cost:  $0.01\nTime:  2s\n") == "```\nCost:  $0.01\nTime:  2s\n```"
    table = "## Context Usage\n\n| Category | Tokens |\n|---|---|\n| Messages | 8 |"
    assert command_output(table) == table
    assert [type(event) for event in sdk._translate(_result(0))] == [TurnResult]
    assert sdk._human_texts == []

    # /compact: the status line comes first; what the command printed is a line of the
    # program, not a message of anybody.
    sdk._human_texts.append(("/compact keep the plan", []))
    events = sdk._translate(SystemMessage(subtype="status", data={"status": "compacting"}))
    assert [type(event) for event in events] == [UserInput, Log]
    assert isinstance(events[0], UserInput) and events[0].text == "/compact keep the plan"
    (printed,) = sdk._translate(
        UserMessage(content="<local-command-stdout>Compacted </local-command-stdout>")
    )
    assert isinstance(printed, Log) and printed.message == "Claude Code: Compacted"

    # /clear prints nothing: the end of the turn reports it.
    sdk._human_texts.append(("/clear", []))
    events = sdk._translate(_result(0))
    assert [type(event) for event in events] == [UserInput, TurnResult]

    # A synthetic text without a pending command (an error text) adds no input, and a
    # pending prompt that is no command waits for its replay.
    sdk._human_texts.append(("Fix /etc/hosts please", []))
    events = sdk._translate(
        AssistantMessage(content=[TextBlock(text="API Error")], model="<synthetic>")
    )
    assert [type(event) for event in events] == [AssistantText]
    assert [type(event) for event in sdk._translate(_result(0))] == [TurnResult]
    assert sdk._human_texts == [("Fix /etc/hosts please", [])]
    # The end of a turn with model calls reports no command either.
    sdk._human_texts.append(("/review", []))
    assert [type(event) for event in sdk._translate(_result(2))] == [TurnResult]


def test_clearing_the_conversation_is_said_to_the_clients(tmp_path: Path) -> None:
    """After `/clear` Claude knows nothing of the transcript the clients still show."""
    from calu.protocol.messages import Log, UserInput

    class ConversationResetMessage:
        """Stands in for the SDK's message of that name (newer SDKs only)."""

    sdk = runner(tmp_path)
    sdk._human_texts.append(("/clear", []))
    command, notice = sdk._translate(ConversationResetMessage())
    assert isinstance(command, UserInput) and command.text == "/clear"
    assert isinstance(notice, Log) and notice.level == "warning"
    assert "no longer knows" in notice.message


def test_the_users_interrupt_ends_the_turn_as_interrupted_not_as_an_error(tmp_path: Path) -> None:
    """Measured with a real Claude Code (CLI 2.1.327): an interrupted turn ends as
    "error_during_execution" with the error flag, after the user-role text "[Request
    interrupted by user]". The client showed "turn ended: error during execution" in red and
    the text as a "system message (not from you)"."""
    from claude_agent_sdk import UserMessage

    def ended() -> ResultMessage:
        return ResultMessage(
            subtype="error_during_execution",
            duration_ms=1,
            duration_api_ms=1,
            is_error=True,
            num_turns=2,
            session_id="claude-5",
            total_cost_usd=0.003,
            result=None,
        )

    sdk = runner(tmp_path)
    sdk._interrupting = True  # what `interrupt` sets before it asks the SDK
    assert sdk._translate(UserMessage(content="[Request interrupted by user]")) == []
    (result,) = sdk._translate(ended())
    assert isinstance(result, TurnResult)
    assert (result.subtype, result.is_error) == ("interrupted", False)
    # The next turn that ends this way was not interrupted by the user: it is an error.
    (text,) = sdk._translate(UserMessage(content="[Request interrupted by user]"))
    assert type(text).__name__ == "UserInput"
    (error,) = sdk._translate(ended())
    assert isinstance(error, TurnResult)
    assert (error.subtype, error.is_error) == ("error_during_execution", True)
