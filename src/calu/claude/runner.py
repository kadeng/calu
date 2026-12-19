"""Interface between the session orchestrator and a running Claude Code session.

    Session ──(ToolGate)──► decides about tool calls      ◄── runner asks before each call
    Session ──(EventSink)─► receives normalised events    ◄── runner reports what Claude does
    Session ──(ClaudeRunner.send/interrupt/stop)──► runner

`SdkRunner` (`sdk_runner.py`) implements `ClaudeRunner` with the Claude Agent SDK. `FakeRunner`
(`fake_runner.py`) replays a script and is used by tests and front-end development.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol

from calu.checkers.model import Step, SubagentResult
from calu.edit_batch import MessageWatch
from calu.protocol.messages import AgentInfo, ChatImage, ContextUsage, Event, RateLimit

EventSink = Callable[[Event], Awaitable[None]]
"""Receives events in the order Claude produced them. Must not block for long.

The contract between a runner and its sink (`ClaudeRunner.run`): the runner calls the sink
once for every event, in order, and an exception the sink raises never ends the stream and
never keeps a later event from being delivered. The runner logs such an exception at level
"error" with its traceback. It does not deliver the event a second time, so a sink that keeps
state (the session's "a turn is running") has to bring that state up to date before anything
in it can raise, or in a `finally`."""

NOT_FROM_USER: Literal["system"] = "system"
"""`UserInput.source` of a user-role message that no human sent through calu.

Claude Code puts more into the user role than the user's words: calu's own notes (a checker's
remark on a subagent result or on a write set), notifications of finished background tasks,
hook feedback, the marker of an interrupted request. The checkers accept only the user's
messages as authorization, so a runner reports every such text with this source; the session
then records it narrated, as a separate turn entry under `NOT_FROM_USER_LABEL`, and never
under "User:". A message of another Claude session keeps its own source, "cross_session"
(`calu.context.foreign`)."""

NOT_FROM_USER_LABEL = "Automatic message from calu or Claude Code, not from the user"
"""Turn entry label of a `NOT_FROM_USER` message, as the checkers read it."""


def joined_run(text: str, parts: Sequence[str]) -> range | None:
    r"""Find the sent texts that a user message replayed by Claude Code consists of.

    Claude Code replays each user message it takes in. Messages that wait together in its
    input are taken in as one user message: their texts joined, one newline between two.
    This was measured with CLI 2.1.337. Two "later" messages were written while a tool call
    ran, and they came back as one message "A\nB". So a replayed text is either one sent
    text or a join of several consecutive ones.

    The search has two passes:

    1. One part whose text equals `text`, both stripped of surrounding white space. Of
       several, the oldest (lowest index).
    2. Two or more consecutive parts whose texts, joined with newlines, have the same words
       as `text`: equal after every run of white space is replaced by one space. Of several,
       the one that starts first.

    Args:
        text: The text of a user message as Claude Code replayed it.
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


class ModelChangeFailed(Exception):
    """The model of the running session was not changed; the message says why."""


class PermissionModeChangeFailed(Exception):
    """Claude Code's permission mode was not changed; the message says why."""


@dataclass(frozen=True)
class UsageReport:
    """What Claude Code says about the usage of its account when asked (`usage_report`).

    Nothing of it costs a model call or becomes part of the conversation.
    """

    text: str = ""
    """Claude Code's `/usage` text (cost, durations, code changes, tokens); "" if not read."""
    problem: str = ""
    """Why `text` is empty; "" if it is not."""
    account_limits: tuple[RateLimit, ...] = ()
    """The plan's usage limits as Claude Code reads them from the account now; empty for an
    account without such limits or when Claude Code did not say."""
    subscription: str = ""
    """The account's plan as Claude Code names it ("pro", "max", ...); "" if none."""
    account_problem: str = ""
    """Why `account_limits` could not be read: `get_usage` failed or answered in a shape calu
    does not know; "" if it answered (also when the account has no limits)."""


class StartRefused(Exception):
    """A runner did not start the session, because calu could not be sure it would be safe.

    The message says what was found and what to do about it. Nothing was started: no Claude
    Code process runs, and no step was taken.
    """


Priority = Literal["next", "later"]
"""Delivery of a user message: "next" = after the running tool calls, "later" = after the turn."""


class Verdict(StrEnum):
    """Result of the first stage of a tool call check (PreToolUse), see agent/records/PLAN.md D21.

    PASS leaves the decision to Claude Code's own approval (the hook answers without a
    decision); ALLOW runs the step whatever Claude Code would have decided; DENY stops it; ASK
    makes the runner call `ToolGate.ask` and wait for the human. Where Claude Code has no
    approval of its own to defer to (auto mode off or unavailable), PASS acts like ALLOW.
    """

    PASS = "pass"
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@dataclass(frozen=True)
class GateResult:
    """Verdict on a tool call.

    `reason` is shown to Claude for DENY. `context` is extra text that Claude receives together
    with the verdict (used for remarks of a checker on an allowed step); empty for none. Both
    reach the agent that made the call. `main_note` is for the main agent instead: the runner
    sends it as a priority "next" message before it answers (the review of a report a subagent
    hands back with `SubagentHandback`, D252); empty for none.
    """

    verdict: Verdict
    reason: str = ""
    context: str = ""
    main_note: str = ""


def hook_decision(verdict: Verdict, mode: str | None, require_auto_mode: bool) -> str | None:
    """Translate the gate's verdict into the PreToolUse hook's `permissionDecision`.

        PASS  + mode "auto"                 -> None    auto mode's classifier decides as well
        PASS  + another mode, require_auto  -> "ask"   a human decides in the classifier's place
        PASS  + another mode                -> "allow" the checkers decide alone (D21)
        ALLOW -> "allow"     DENY -> "deny"     ASK -> "ask"

    `mode` is the permission mode Claude Code is in when the answer goes out, not the one the
    hook input named when the check began: a switch that lands while a step is checked decides
    the answer (agent/records/PLAN.md D250). A mode that is not known counts as one without
    auto mode.

    Args:
        verdict: The gate's verdict.
        mode: Claude Code's permission mode for the calling agent at this moment; None if not
            known.
        require_auto_mode: `claude.require_auto_mode`.

    Returns:
        "allow", "deny" or "ask", or None for no decision.
    """
    if verdict is Verdict.PASS:
        if mode == "auto":
            return None
        return "ask" if require_auto_mode else "allow"
    return verdict.value


def runs_in_background(agent_input: Mapping[str, Any]) -> bool:
    """Tell whether Claude Code runs an Agent call's subagent in the background, by its input.

    In a session of the Agent SDK, Claude Code runs a subagent in the background unless the
    call sets `run_in_background` to false; a call without the field runs in the background
    (measured with CLI 2.1.319, agent/records/notes/spike-results.md, 2026-11-25). The settings
    can still force the foreground (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`), so a runner
    corrects this guess
    with what the call's tool result reports.

    Args:
        agent_input: The Agent call's input as the model wrote it (not validated).

    Returns:
        False when `run_in_background` is false, 0 or the text "false", "0" or "no"; True
        otherwise, also when the field is absent.
    """
    value = agent_input.get("run_in_background")
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no")
    return value is None or bool(value)


@dataclass(frozen=True)
class HumanAnswer:
    """The answer to an ASK verdict.

    `message` is shown to Claude when `allow` is False. `note` is the user's own text (may be
    empty); it is passed on to Claude for allowed steps too. `answer` is the user's own answer
    to a question of the agent (empty for a decision about a step); `message` then holds it
    with calu's framing for Claude.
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

    A forked session gets a new session id, which leaves the original conversation untouched.

    Without a fork point (all three fields None) the whole conversation is kept: the fork
    continues after its last turn (`calu run --fork ID`).

    With a fork point (`calu run --resume ID --fork-before-turn N`), `resume_at` is the
    transcript uuid of the last entry of the turn that is kept, `drops_turn` the uuid of the
    prompt that starts the first discarded turn, and `before_turn` is N. Claude Code validates
    the pair of uuids and refuses a mismatch. That check holds only where the discarded turn
    is the newest one; a fork further back is made with `resume_at` alone (the SDK runner
    drops `drops_turn` when Claude Code refuses the pair for that reason).
    """

    resume_at: str | None = None
    drops_turn: str | None = None
    before_turn: int | None = None
    """Number of the first turn the fork discards; None keeps every turn."""


class ToolGate(Protocol):
    """Decides whether Claude's tool calls may run."""

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Decide about `step`. The runner calls this before every tool call.

        Args:
            step: The tool call that is about to run.

        Returns:
            ALLOW, DENY (with a reason for Claude) or ASK (the runner then calls `ask`).
        """
        ...

    async def ask(self, step: Step) -> HumanAnswer:
        """Wait for the human's decision about a step that got an ASK verdict.

        May wait without a time limit.

        Args:
            step: The tool call that got the ASK verdict.

        Returns:
            Whether the step may run, and a message for Claude if it may not.
        """
        ...

    async def review_write_set(self, step: Step) -> str:
        """Review what a finished command wrote, before the agent goes on.

        See agent/records/PLAN.md D31.

        The runner calls this after a command has run, while the agent waits, so the review may
        take its time and may even ask a human. It is a no-op unless the write-set snapshot is
        configured (`changes.snapshot`) and something was written, so a runner may call it for
        every command.

        Args:
            step: The tool call that has just run.

        Returns:
            A note for the agent, or "" if there is nothing to say. A note says what the review
            found and, if the change was undone, that it was undone.
        """
        ...

    async def tool_succeeded(self, step: Step) -> None:
        """Take note that an edit has run without error, before the agent goes on.

        The runner calls this after a successful Edit, Write, MultiEdit or NotebookEdit call,
        while the agent waits; for a command, `review_write_set` is called instead. The gate
        then applies what the call's checkers recorded for the case that it succeeds. A runner
        may call it for every successful tool call: a call nothing was recorded for is ignored.

        Args:
            step: The tool call that has just run.
        """
        ...

    async def review_subagent_result(self, result: SubagentResult) -> str:
        """Review a subagent's final result before the main agent acts on it.

        The runner holds the result back while this runs (it may wait for the human) and
        sends a non-empty return value to the main agent as a priority "next" message.

        Args:
            result: The subagent's task and final result.

        Returns:
            A note for the main agent, or "" if there is nothing to say.
        """
        ...


class ClaudeRunner(Protocol):
    """A Claude Code session that is driven programmatically.

    Lifecycle: `run` is started in a task and returns after `stop` (or when the session ends).
    `send` and `interrupt` may be called while `run` is active, after `wait_ready` returned.

    `session_id` is Claude's session id once known. `agents` holds the subagents of the session
    by protocol agent id (the id of the Agent tool call that started them).
    `permission_mode` is the main agent's permission mode as Claude Code last reported it, or,
    before its first report, the mode the runner started it in; None while neither is known.
    The runner reports every change of it as a `PermissionModeChanged` event (`client` None).
    `messages` holds what the runner knows of the message each agent's model is writing:
    its tool calls so far and whether it has ended (`calu.edit_batch.MessageWatch`). The
    session reads it to check the edits of one message to one file together. A runner
    that does not learn where a message ends notes nothing there.
    """

    session_id: str | None
    agents: dict[str, AgentInfo]
    messages: MessageWatch

    @property
    def permission_mode(self) -> str | None:
        """The main agent's permission mode (see the class docstring); read-only here.

        Returns:
            The mode as last reported, or the mode of the start before a report; None while
            neither is known.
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

        The runner calls `sink` once for every event, in the order Claude produced them. A
        sink that raises does not end the session and does not stop the stream: the runner
        logs the exception at level "error" and goes on with the next event (`EventSink`).
        Every turn that Claude Code ends is reported with one `turn.result` event, also when
        the runner could not read the details of the result.

        Args:
            gate: Asked before every tool call of the main agent and of subagents.
            sink: Receives the session's events in order.
            resume_id: Claude session id to resume, or None for a new session.
            fork: Where to branch off the resumed conversation (agent/records/PLAN.md D36); None
                resumes it whole. Needs `resume_id`, and gives the new session its own id.
            session_id: The id the conversation gets, a UUID, so that the caller knows it
                before the first turn (D203). Used for a new conversation and for a fork; a
                plain resume keeps the id of `resume_id` and ignores it. None lets Claude Code
                choose.

        Raises:
            StartRefused: If the runner did not start the session because calu could not be
                sure of a protection it relies on; the message says which and what to do.
        """
        ...

    async def wait_ready(self) -> None:
        """Return once the session accepts `send` calls."""
        ...

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a message of the human user to the main agent.

        Only text that a human client sent belongs here (a prompt, a queued or injected chat
        message, a comment): the runner reports the replay of exactly these texts as
        `UserInput` with source "user", and every other user-role message of the stream with
        `NOT_FROM_USER`.

        Args:
            text: The message text.
            priority: "next" delivers it after the running tool calls, "later" after the turn.
            images: Images the user attached; they reach Claude with the text, and the
                runner reports them with the `UserInput` of that text.
        """
        ...

    async def send_note(self, text: str) -> None:
        """Send a message of calu itself to the main agent, not of the user.

        While no turn runs, the message starts one. The runner reports its replay as
        `UserInput` with `NOT_FROM_USER`, so no checker takes it for the user's words.

        Args:
            text: calu's text for Claude.
        """
        ...

    async def interrupt(self) -> None:
        """Stop Claude's current turn. The session stays usable."""
        ...

    async def stop(self) -> None:
        """End the session; `run` returns soon after."""
        ...

    async def side_question(self, question: str, history: Sequence[tuple[str, str]] = ()) -> str:
        """Ask Claude a question beside the running work and return its answer.

        Claude Code answers from the conversation as it stands, without tools, while a turn of
        the main agent may be running. The question and the answer do not enter the
        conversation: no turn starts or ends, no tool call is made, and no event is reported
        to the sink.

        Args:
            question: The question.
            history: Earlier side questions of the same asker with their answers, oldest
                first, so that a follow-up can refer to them.

        Returns:
            The answer text.

        Raises:
            SideQuestionFailed: If no session runs, or Claude Code gave no answer (it was
                cancelled, refused, or timed out); the message says which.
        """
        ...

    async def context_usage(self) -> ContextUsage | None:
        """Ask Claude Code how full the context window of the main agent is.

        Returns:
            The numbers, or None if no session runs or Claude Code did not answer.
        """
        ...

    async def usage_report(self) -> UsageReport:
        """Ask Claude Code for its `/usage` text and the account's usage limits, without a turn.

        No message is sent to the model and nothing enters the conversation: no turn starts,
        no event is reported to the sink, no step is taken.

        Returns:
            The report; a field Claude Code did not answer stays empty, and `problem` says
            why the text is missing. Never raises for an unanswered request.
        """
        ...

    async def set_model(self, model: str | None) -> None:
        """Change the model of the running session; it applies from the next model request.

        Args:
            model: A Claude Code alias or model id; None for Claude Code's default model.

        Raises:
            ModelChangeFailed: If no session runs or Claude Code refused the change.
        """
        ...

    async def set_permission_mode(self, mode: str) -> None:
        """Switch Claude Code's permission mode; it applies from the next tool call on.

        Works between turns and inside a running turn. Claude Code reports the new mode
        afterwards, and the runner passes that report on as a `PermissionModeChanged` event;
        this call does not wait for it.

        Args:
            mode: A permission mode Claude Code knows; which ones calu offers is the session's
                decision (`calu.protocol.messages.SWITCHABLE_PERMISSION_MODES`).

        Raises:
            PermissionModeChangeFailed: If no session runs or Claude Code refused the mode.
        """
        ...
