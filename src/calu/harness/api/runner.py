"""Interface between the session orchestrator and a running coding-harness session.

    Session ──(ToolGate)──► decides about tool calls      ◄── runner asks before each call
    Session ──(EventSink)─► receives normalised events    ◄── runner reports agent activity
    Session ──(Runner.send/interrupt/stop)──► runner

Each adapter package below `calu.harness.adapters` implements `Runner`, for example
`calu.harness.adapters.claude.sdk_runner.SdkRunner`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from calu.checkers.model import Step, SubagentResult
    from calu.harness.api.harness import Capabilities
    from calu.harness.api.tools import ToolDefinition
    from calu.protocol.messages import AgentInfo, ChatImage, ContextUsage, Event, RateLimit

EventSink = Callable[["Event"], Awaitable[None]]
"""Receives events in the order the harness produced them. Must not block for long.

The contract between a runner and its sink (`Runner.run`): the runner calls the sink
once for every event, in order, and an exception the sink raises never ends the stream and
never keeps a later event from being delivered. The runner logs such an exception at level
"error" with its traceback. It does not deliver the event a second time, so a sink that keeps
state (the session's "a turn is running") has to bring that state up to date before anything
in it can raise, or in a `finally`."""

NOT_FROM_USER: Literal["system"] = "system"
"""`UserInput.source` of a user-role message that no human sent through calu.

A harness can place non-user messages into the user role: calu's own notes (a checker's
remark on a subagent result or on a write set), notifications of finished background tasks,
hook feedback, or an interrupt marker. Checkers accept only the user's messages as
authorization, so a runner reports every such text with this source; the session then
records it narrated, as a separate turn entry under `NOT_FROM_USER_LABEL`, and never under
"User:". A cross-session message keeps its own source, "cross_session" (`calu.context.foreign`)."""

NOT_FROM_USER_LABEL = "Automatic message from calu or Claude Code, not from the user"
"""Turn entry label of a `NOT_FROM_USER` message, as the checkers read it."""


def joined_run(text: str, parts: Sequence[str]) -> range | None:
    r"""Find the sent texts that a replayed user message consists of.

    Some harnesses join queued user messages that wait together into a single user message
    separated by newlines. A replayed text is therefore either one sent text or a join of
    several consecutive ones.

    The search has two passes:

    1. One part whose text equals `text`, both stripped of surrounding white space. Of
       several, the oldest (lowest index).
    2. Two or more consecutive parts whose texts, joined with newlines, have the same words
       as `text`: equal after every run of white space is replaced by one space. Of several,
       the one that starts first.

    Args:
        text: The text of a user message as the harness replayed it.
        parts: The texts that were sent and not matched yet, oldest first.

    Returns:
        The indices of `parts` that make up `text`, as a range; None if no part or run of
        parts makes it up.

    Example:
        `joined_run("A\nB", ["x", "A", "B"])` is `range(1, 3)`;
        `joined_run("B", ["A", "B"])` is `range(1, 2)`; `joined_run("A B", ["A"])` is None.
    """
    target = text.strip()
    stripped = [part.strip() for part in parts]
    for i, part in enumerate(stripped):
        if part == target:
            return range(i, i + 1)
    words = " ".join(target.split())
    for start in range(len(stripped)):
        joined = " ".join(stripped[start].split())
        for end in range(start + 1, len(stripped)):
            if not words.startswith(joined + " "):
                break
            joined = f"{joined} {' '.join(stripped[end].split())}".strip()
            if joined == words:
                return range(start, end + 1)
    return None


class SideQuestionFailed(Exception):
    """A side question got no answer; the message says why, for the client that asked."""


SIDE_QUESTION = (
    "The user asks you something beside your work. Answer from this conversation, in this one "
    "reply. No tool will run, so do not call one. Neither the question nor your answer stays in "
    "the conversation, and your work goes on as if nobody had asked."
)
"""What stands before a side question that an adapter puts to the model itself."""


def side_prompt(question: str, history: Sequence[tuple[str, str]] = ()) -> str:
    """Write the prompt of a side question.

    Args:
        question: The question.
        history: Earlier side questions of the same asker with their answers, oldest first.

    Returns:
        `SIDE_QUESTION`, the earlier questions and answers, and the question.
    """
    earlier = "".join(f"Asked before: {q}\nYour answer: {a}\n\n" for q, a in history)
    return f"{SIDE_QUESTION}\n\n{earlier}{question}"


class ModelChangeFailed(Exception):
    """The model of the running session was not changed; the message says why."""


class PermissionModeChangeFailed(Exception):
    """The harness's execution/permission mode was not changed; the message says why."""


class ForkRefused(Exception):
    """The harness refused to fork at the requested turn; the message says why."""


@dataclass(frozen=True)
class UsageReport:
    """Account and session usage information reported by a harness (`usage_report`).

    Nothing of it costs a model call or becomes part of the conversation.
    """

    text: str = ""
    """Harness usage summary text (cost, durations, code changes, tokens); "" if not read."""
    problem: str = ""
    """Why `text` is empty; "" if it is not."""
    account_limits: tuple[RateLimit, ...] = ()
    """The plan's usage limits as the harness reads them from the account now; empty for an
    account without such limits or when the harness did not report them."""
    subscription: str = ""
    """The account's plan name ("pro", "max", ...); "" if none."""
    account_problem: str = ""
    """Why `account_limits` could not be read; "" if it answered (also when there are no
    limits)."""


class StartRefused(Exception):
    """A runner did not start the session.

    Either calu could not be sure it would be safe (a protection is missing, or the agent's
    version is not a tested one), or the agent's program could not be started or opened no
    conversation. The message says what was found. No step was taken, and no agent process is
    left running: one that was started to find this out has been ended.
    """


def refuse_hidden_names(section: str, names: Sequence[str], hidden: Collection[str]) -> None:
    """Refuse a start whose `pass_env` names a variable that calu hides from the agent.

    Args:
        section: The agent's section of the configuration, for example "antigravity".
        names: Its `pass_env`.
        hidden: The names calu hides (`SessionSpec.hidden_env`).

    Raises:
        StartRefused: If a name is in both.
    """
    both = sorted(set(names) & set(hidden))
    if both:
        raise StartRefused(
            f"{section}.pass_env names {', '.join(both)}, which calu hides from the agent "
            "(a checker key, a name of calu's env file or of hidden_env); remove it with "
            f"`calu config remove {section}.pass_env {both[0]}`"
        )


Priority = Literal["next", "later"]
"""Delivery of a user message: "next" = after the running tool calls, "later" = after the turn."""


class Verdict(StrEnum):
    """Result of the first stage of a tool call check (`ToolGate.pre_tool_use`), PLAN.md D21.

    PASS means calu has no objection. A harness with its own approval instance behind the gate
    (such as Claude Code's auto mode) lets that decide; a harness without one treats PASS as
    ALLOW. ALLOW runs the step regardless; DENY stops it; ASK makes the runner call
    `ToolGate.ask` and wait for a human.
    """

    PASS = "pass"
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@dataclass(frozen=True)
class GateResult:
    """Verdict on a tool call.

    `reason` is shown to the agent for DENY. `context` is extra text that the calling agent
    receives together with the verdict (used for remarks of a checker on an allowed step);
    empty for none. `main_note` is for the main agent instead: the runner sends it as a
    priority "next" message before answering (for example the review of a report a subagent
    hands back, D252); empty for none.
    """

    verdict: Verdict
    reason: str = ""
    context: str = ""
    main_note: str = ""


@dataclass(frozen=True)
class HumanAnswer:
    """The answer to an ASK verdict.

    `message` is shown to the agent when `allow` is False. `note` is the user's own text (may
    be empty); it is passed on to the agent for allowed steps too. `answer` is the user's own
    answer to a question of the agent (empty for a decision about a step); `message` then
    holds it with calu's framing for the agent.
    """

    allow: bool
    message: str = ""
    note: str = ""
    answer: str = ""
    cancelled: bool = False
    """True if no human decided (interrupt, stop); callers must not present it as a decision."""


@dataclass(frozen=True)
class Fork:
    """Where a resumed session branches off (agent/records/PLAN.md D36, D203).

    A forked session gets a new conversation id, leaving the original conversation untouched.

    Without a fork point (all three fields None) the whole conversation is kept: the fork
    continues after its last turn (`calu run --fork ID`).

    With a fork point (`calu run --resume ID --fork-before-turn N`), `resume_at` identifies
    the last kept entry, `drops_turn` identifies the first discarded turn (where the harness
    uses one), and `before_turn` is N.
    """

    resume_at: str | None = None
    drops_turn: str | None = None
    before_turn: int | None = None
    """Number of the first turn the fork discards; None keeps every turn."""


class ToolGate(Protocol):
    """Decides whether an agent's tool calls may run."""

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Decide about `step`. The runner calls this before every tool call.

        Args:
            step: The tool call that is about to run.

        Returns:
            PASS, ALLOW, DENY (with a reason for the agent) or ASK (the runner then calls
            `ask`).
        """
        ...

    async def ask(self, step: Step) -> HumanAnswer:
        """Wait for a human's decision about a step that got an ASK verdict.

        May wait without a time limit.

        Args:
            step: The tool call that got the ASK verdict.

        Returns:
            Whether the step may run, and a message for the agent if it may not.
        """
        ...

    async def review_write_set(self, step: Step) -> str:
        """Review what a finished command wrote, before the agent goes on (PLAN.md D31).

        The runner calls this after a command has run, while the agent waits, so the review may
        take its time and may even ask a human. The runner calls it for every command, whatever
        the configuration is:

        - With `changes.snapshot` the gate measures what the command wrote. With
          `changes.review` as well, it has the change reviewed, and undoes a refused change in
          the workspace.
        - In every case the gate applies what the call's checkers recorded for honesty.
        - With `changes.check_command_edits` it starts the check of the files the command
          changed, without waiting for it.

        Args:
            step: The tool call that has just run.

        Returns:
            A note for the agent, or "" if there is nothing to say.
        """
        ...

    async def tool_succeeded(self, step: Step) -> None:
        """Take note that an edit has run without error, before the agent goes on.

        The runner calls this after a successful edit tool call while the agent waits; for a
        command, `review_write_set` is called instead. The gate then applies what the call's
        checkers recorded for the case that it succeeds. A runner may call it for every
        successful tool call: a call nothing was recorded for is ignored.

        Args:
            step: The tool call that has just run.
        """
        ...

    async def review_subagent_result(self, result: SubagentResult) -> GateResult:
        """Review a subagent's final result before the main agent acts on it.

        The runner holds the result back while this runs (it may wait for a human). It gives
        `main_note`, if there is one, to the main agent before its next step.

        Args:
            result: The subagent's task and final result.

        Returns:
            PASS, or DENY if a checker or a person refused the result. A runner that can still
            keep a refused result from the main agent does so.
        """
        ...


class Runner(Protocol):
    """One running session of a coding harness, driven programmatically.

    Lifecycle: `run` is started in a task and returns after `stop` (or when the session ends).
    `send` and `interrupt` may be called while `run` is active, after `wait_ready` returned.

    Contracts every adapter must meet
    (`45923e43:agent/records/notes/harness-abstraction-design.md`, section 3.1):
    - `gate.pre_tool_use` is called before every tool call of every agent, and a call the gate
      did not approve does not run.
    - `session_id` is set before `wait_ready` returns.
    - Every text calu sent via `send_note` or hook context is reported once as `UserInput`
      with source `NOT_FROM_USER`; only text sent via `send` is reported with source `"user"`.
    - `send_note` starts a turn when none is running.
    - The main agent's finished text arrives as `AssistantText` with `agent_id` None.
    - Every turn the agent ends is reported with exactly one `TurnResult`. Its `result` is the
      agent's last text, which the session stores as the turn's answer, or the error.
    - A sink that raises never ends the stream.
    """

    agents: dict[str, AgentInfo]

    @property
    def session_id(self) -> str | None:
        """The conversation's id in the harness.

        Returns:
            The id, or None before the session has started.
        """
        ...

    @property
    def capabilities(self) -> Capabilities:
        """Capabilities supported by this running session.

        Returns:
            `Capabilities` describing which optional operations this runner supports.
        """
        ...

    @property
    def mode(self) -> str | None:
        """The main agent's execution/permission mode, or None while not known.

        Returns:
            The mode as last reported, or the launch mode before a report; None if unknown or
            unsupported by this harness.
        """
        ...

    @property
    def gate_budget_s(self) -> float | None:
        """Maximum seconds `pre_tool_use` may take before the harness times out the call.

        Returns:
            Timeout budget in seconds (for example 900.0 for Claude Code's PreToolUse hook),
            or None if the harness imposes no hook timeout.
        """
        ...

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Start the session and forward its events to `sink` until stopped.

        Args:
            gate: Asked before every tool call of the main agent and of subagents.
            sink: Receives the session's events in order.
            resume_id: Conversation id to resume, or None for a new session.
            fork: Where to branch off the resumed conversation (PLAN.md D36); None resumes it
                whole. Needs `resume_id`, and gives the new session its own id.
            session_id: Requested id for a new conversation or fork (D203). A harness that
                assigns conversation ids itself may ignore it; a plain resume ignores it.

        Raises:
            StartRefused: If a required protection could not be guaranteed, or the agent's
                program could not be started or opened no conversation. An adapter may raise
                an error of its own for a program that cannot be started.
            ForkRefused: If the harness refused the requested fork point.
        """
        ...

    async def wait_ready(self) -> None:
        """Return once the session accepts `send` calls and `session_id` is set."""
        ...

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a message of the human user to the main agent.

        Only text that a human client sent belongs here: the runner reports its delivery as
        `UserInput` with source `"user"`, and every other non-user message with
        `NOT_FROM_USER`. The report comes after this method has returned, never during it:
        the session lists the message as waiting once it is sent and takes it off the list
        when the report arrives.

        Args:
            text: The message text.
            priority: "next" delivers it after the running tool calls, "later" after the turn.
            images: Images the user attached.
        """
        ...

    async def send_note(self, text: str) -> None:
        """Send a message of calu itself to the main agent, not of the user.

        While no turn runs, the message starts one. The runner reports its delivery as
        `UserInput` with `NOT_FROM_USER`, so no checker takes it for the user's words.

        Args:
            text: calu's text for the agent.
        """
        ...

    async def interrupt(self) -> None:
        """Stop the agent's current turn. The session stays usable."""
        ...

    async def stop(self) -> None:
        """End the session; `run` returns soon after."""
        ...

    async def side_question(self, question: str, history: Sequence[tuple[str, str]] = ()) -> str:
        """Ask the agent a side question beside the running work without altering the turn.

        Args:
            question: The question.
            history: Earlier side questions of the same asker with their answers, oldest first.

        Returns:
            The answer text.

        Raises:
            SideQuestionFailed: If no session runs, the harness does not support side
                questions, or the question failed.
        """
        ...

    async def context_usage(self) -> ContextUsage | None:
        """Ask the harness how full the main agent's context window is.

        Returns:
            Context usage numbers, or None if unavailable.
        """
        ...

    async def usage_report(self) -> UsageReport:
        """Ask the harness for account/session usage without starting a turn.

        Returns:
            Usage report; missing fields stay empty and `problem` explains why. Never raises
            for an unanswered request.
        """
        ...

    async def tool_definitions(self, name: str) -> dict[str, ToolDefinition]:
        """Find out how the agent's tools are described to its model, one of them above all.

        It may start the agent's program once more in an empty session, which takes seconds and
        starts its MCP servers again. It may ask the agent's model.

        Args:
            name: The tool that is wanted.

        Returns:
            Definitions by tool name; without `name` if it could not be found out. {} on a
            harness that cannot tell, or whose steps carry the definition (`Step.definition`).

        Raises:
            Exception: Whatever starting the program raised.
        """
        ...

    async def set_model(self, model: str | None) -> None:
        """Change the model of the running session; applies from the next model request.

        Args:
            model: Model alias or id for this harness, or None for its default.

        Raises:
            ModelChangeFailed: If no session runs or the harness refused the change.
        """
        ...

    async def set_mode(self, mode: str) -> None:
        """Switch the harness's execution/permission mode; applies from the next tool call.

        Args:
            mode: A mode supported by this harness.

        Raises:
            PermissionModeChangeFailed: If no session runs or the harness refused the mode.
        """
        ...
