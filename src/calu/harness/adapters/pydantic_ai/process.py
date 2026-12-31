"""calu's own agent in a process of its own, as the user, while calu runs as root (D363).

    calu (root)                                          the agent's process (the user)
    AgentProcess, a Runner ── stdin and stdout ────────  main: a PydanticAiRunner
      the gate, the session     JSON-RPC, a message        the loop, its file tools,
      the checkers' keys        per line                   its commands, the MCP servers

Claude Code and Antigravity CLI are programs of their own, so the operating system keeps them
away from calu when it is root. Our own agent is a library. Inside calu's process every file it
opens and every program it starts would have to remember whose rights to use, and one forgotten
place would be root's.

| Message of calu | Meaning |
|---|---|
| `run` | opens the conversation; the answer comes when the session is over |
| `send`, `send_note`, `interrupt`, `stop` | the method of `Runner` with that name |
| `side_question`, `context_usage`, `set_model` | the same |

| Message of the agent | Meaning |
|---|---|
| `ready` | the conversation's id; messages are taken from now on |
| `event` | an event; the answer comes when the session has taken it |
| `gate` | a method of `ToolGate`, with a number for `cancel` |
| `cancel` | nobody waits for that `gate` call now; the answer comes when it has ended |

The process gets the key of its model's provider in `run`, and that of a new model's provider in
`set_model`, but never in its first environment or its arguments. The agent's commands run as the
same user, so its memory must not be readable for them: it starts as root, becomes the user
without an `execve` and clears its "dumpable" flag, all before it takes a key (`main`). No
program that it starts gets a key (`calu.asuser.hide`). As root it runs only the
imports of this module, all from calu's installation; the agent and its libraries are imported as
the user.
"""

from __future__ import annotations

import contextlib
import itertools
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
from anyio.abc import Process
from pydantic import TypeAdapter

from calu import asuser
from calu.acp.peer import Peer, RpcError
from calu.checkers.model import Step, SubagentResult
from calu.configbase import PROVIDER_KEYS_BY_PREFIX
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.runner import PydanticAiBase, PydanticAiRunner
from calu.harness.api.runner import (
    EventSink,
    Fork,
    ForkRefused,
    GateResult,
    HumanAnswer,
    ModelChangeFailed,
    Priority,
    SideQuestionFailed,
    StartRefused,
    ToolGate,
    refuse_hidden_names,
)
from calu.harness.stdio import StdioChild
from calu.launch import (
    LAUNCH_ENV,
    REFUSED,
    LaunchError,
    LaunchSpec,
    RunAs,
    become,
    harden_process,
)
from calu.paths import INSIDE_SESSION_ENV
from calu.protocol.messages import EVENTS, AgentsUpdate, ChatImage, ContextUsage, Event

if TYPE_CHECKING:
    from pydantic_ai.models import Model

log = logging.getLogger(__name__)

COMMAND = (sys.executable, "-I", "-m", __name__)
"""How the process is started; `-I` keeps the project directory out of the module path."""

ERRORS: dict[str, type[Exception]] = {
    kind.__name__: kind
    for kind in (
        FileNotFoundError,
        ForkRefused,
        ModelChangeFailed,
        SideQuestionFailed,
        StartRefused,
    )
}
"""The exceptions of `Runner`'s contract, by the name that crosses the connection."""

EVENT_TYPES = {event.method: event for event in EVENTS}

GATE_RESULT = TypeAdapter(GateResult)
HUMAN_ANSWER = TypeAdapter(HumanAnswer)
FORK = TypeAdapter(Fork | None)
SUBAGENT_RESULT = TypeAdapter(SubagentResult)

GONE = (ConnectionError, anyio.BrokenResourceError, anyio.ClosedResourceError)
"""What a request raises when the other side has ended."""

STOP_S = 10.0
"""How long the agent may take to end its turn and store it, before its process is ended."""

VARIABLE_FAMILIES = {"bedrock": "AWS", "cohere": "CO", "huggingface": "HF"}
"""How the variables of a provider start whose own name they don't start with."""

GATEWAY_VARIABLES = ("PYDANTIC_AI_GATEWAY_", "PAIG_")
"""How the variables of the Pydantic AI Gateway start, which serves the `gateway/...` models."""


def provider_environment(model: str, environ: Mapping[str, str]) -> dict[str, str]:
    """Pick the variables that a model's provider needs.

    They are chosen by name. A provider's variables start with the part of its prefix before
    the first hyphen, in capitals, or with the name in `VARIABLE_FAMILIES`. The variables of
    its key in `PROVIDER_KEYS_BY_PREFIX` are added, and for Azure `OPENAI_API_VERSION`, which
    Pydantic AI reads for it. A model of the Pydantic AI Gateway, such as `gateway/openai:gpt-5`,
    gets the gateway's own variables (`GATEWAY_VARIABLES`) and none of the provider behind it.

    Args:
        model: A Pydantic AI model string, for example "mistral:mistral-small-2603".
        environ: calu's environment.

    Returns:
        The provider's key and its other variables, such as `MISTRAL_BASE_URL`; for both
        Bedrock providers the `AWS_*` variables. No key of another provider, and nothing of
        calu's own. Empty for any other prefix with other signs than letters, digits and
        hyphens.
    """
    prefix = model.partition(":")[0]
    if prefix.startswith("gateway/"):
        return {n: v for n, v in environ.items() if n.startswith(GATEWAY_VARIABLES)}
    base = prefix.partition("-")[0]
    family = VARIABLE_FAMILIES.get(base, base.upper())
    if not family.isalnum() or family == "CALU":
        return {}
    keys = PROVIDER_KEYS_BY_PREFIX.get(prefix, ())
    if base == "azure":
        keys = (*keys, "OPENAI_API_VERSION")
    return {n: v for n, v in environ.items() if n.startswith(f"{family}_") or n in keys}


# ---------------------------------------------------------------------------- calu's side


class AgentProcess(PydanticAiBase):
    """A `Runner` whose agent works in another process, as another user."""

    def __init__(
        self,
        workspace: Path,
        config: PydanticAiConfig,
        model: str,
        run_as: RunAs,
        *,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
        storage_root: Path | None = None,
        command: Sequence[str] = COMMAND,
    ) -> None:
        """Prepare a session; `run` starts the process.

        Args:
            workspace: The project directory.
            config: The harness's settings; `model` is used in place of the one in them.
            model: The model by name.
            run_as: The user; the calling process has switched to that user (`asuser.enter`).
            system_append: What calu adds to the system prompt.
            hidden_env: Names of variables the shell commands don't get.
            storage_root: Where conversations are kept; None uses the default directory, which
                is the same one that calu's list of conversations reads.
            command: The command line of the process; tests name one with a played model.
        """
        super().__init__(config)
        from calu.harness.pydantic_ai.storage import default_storage_root

        self._workspace = workspace
        self._config = config
        self._model = model
        self._run_as = run_as
        self._system_append = system_append
        self._hidden_env = hidden_env
        self._storage_root = storage_root or default_storage_root()
        self._command = command

        self._gate: ToolGate
        self._sink: EventSink
        self._session_id: str | None = None
        self._ready = anyio.Event()
        self._child: StdioChild | None = None
        self._stopped = False
        self._over = anyio.Event()
        """Set when the session has ended in the process."""
        self._sending = anyio.Lock()
        """Held while a message is handed over: its report must not overtake the end of `send`."""
        self._gate_calls: dict[int, tuple[anyio.CancelScope, anyio.Event]] = {}

    @property
    def session_id(self) -> str | None:
        """The conversation's id.

        Returns:
            The id; None before the session has started.
        """
        return self._session_id

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Start the process and run the session until `stop`.

        Side effects: starts the process, and hands it the key of the model's provider.

        Args:
            gate: Asked before every tool call.
            sink: Gets the session's events.
            resume_id: The conversation to go on with; None starts one.
            fork: Go on with a copy of it, whole or up to a turn.
            session_id: The id of a new conversation or copy.

        Raises:
            StartRefused: If `pydantic_ai.pass_env` names a variable calu hides, or the process
                cannot be started.
            FileNotFoundError: If there is no conversation `resume_id`.
            ForkRefused: If it does not have the turn to fork before.
            RuntimeError: If the process ended by itself, or the session failed.
        """
        refuse_hidden_names("pydantic_ai", self._config.pass_env, self._hidden_env)
        self._gate, self._sink = gate, sink
        child = self._child = StdioChild(await self._start(), "Calu's own agent", self._handle)
        try:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(child.serve)
                try:
                    if not self._stopped:
                        await self._call(
                            "run",
                            workspace=str(self._workspace),
                            config=self._config.model_dump(mode="json"),
                            model=self._model,
                            environ=provider_environment(self._model, os.environ),
                            system_append=self._system_append,
                            hidden_env=sorted(self._hidden_env),
                            storage_root=str(self._storage_root),
                            resume_id=resume_id,
                            fork=FORK.dump_python(fork, mode="json"),
                            session_id=session_id,
                        )
                except GONE:
                    if not self._stopped:
                        raise await child.ended_by_itself() from None
                finally:
                    self._over.set()
                    with anyio.CancelScope(shield=True):
                        await child.end()
                    tasks.cancel_scope.cancel()
        except* Exception as group:
            if len(group.exceptions) == 1:
                raise group.exceptions[0] from None
            raise

    async def _start(self) -> Process:
        """Start the process, as calu's own user: it becomes the agent's user itself.

        Returns:
            The process, in a session of its own, so that Ctrl-C in calu's terminal does not
            reach it, and with `/` as its directory, so that no library reads a `.env` of the
            project as its settings. The agent gets the project by name.

        Raises:
            StartRefused: If it cannot be started.
        """
        hidden = dict.fromkeys(self._hidden_env, "")
        env = {**os.environ, **hidden, INSIDE_SESSION_ENV: "1"}
        keep = (INSIDE_SESSION_ENV, *self._config.pass_env)
        built = (await anyio.to_thread.run_sync(asuser.agent, env, keep))["env"]
        try:
            return await anyio.open_process(
                self._command,
                cwd="/",
                env={**built, LAUNCH_ENV: self._run_as.spec("").dump()},
                start_new_session=True,
            )
        except OSError as exc:
            raise StartRefused(f"could not start calu's own agent: {exc}") from exc

    async def _call(self, method: str, **params: Any) -> Any:
        """Send the agent a request and wait for the answer.

        Args:
            method: The message.
            **params: Its parameters.

        Returns:
            The answer.

        Raises:
            ConnectionError: If the process was never started, or ended before it answered. If
                its input is closed already, one of the other exceptions of `GONE` is raised.
            Exception: What the method raised there, if `ERRORS` has it; else a RuntimeError
                with its text.
        """
        if self._child is None:
            raise ConnectionError("the session has not started")
        try:
            return await self._child.peer.request(method, params)
        except RpcError as exc:
            raise ERRORS.get(str(exc.data), RuntimeError)(exc.message) from None

    # ---------------------------------------------------------------- Messages of the agent

    async def _handle(self, method: str, params: dict[str, Any]) -> Any:
        """Handle a message of the agent (the table in the module's docstring).

        Args:
            method: The message.
            params: Its parameters.

        Returns:
            The answer.

        Raises:
            RpcError: For an unknown message.
        """
        if method == "ready":
            self._session_id = str(params["session_id"])
            self._ready.set()
        elif method == "event":
            await self._take_event(EVENT_TYPES[params["method"]].model_validate(params["event"]))
        elif method == "gate":
            return await self._ask_gate(params["id"], params["method"], params["subject"])
        elif method == "cancel":
            if (running := self._gate_calls.get(params["id"])) is not None:
                scope, ended = running
                scope.cancel()
                await ended.wait()
        else:
            raise RpcError(-32601, f"unknown message {method}")
        return None

    async def _take_event(self, event: Event) -> None:
        """Hand an event to the session; what the session raises is logged.

        Args:
            event: The event.
        """
        async with self._sending:
            pass
        if isinstance(event, AgentsUpdate):
            self.agents = {agent.agent_id: agent for agent in event.agents}
        try:
            await self._sink(event)
        except Exception:
            log.exception("the event sink failed on %s", event.method)

    async def _ask_gate(self, number: int, method: str, subject: dict[str, Any]) -> Any:
        """Ask the session's gate for the agent.

        Args:
            number: The call's number, for `cancel`.
            method: The method of `ToolGate`.
            subject: The step, or the result of a subagent.

        Returns:
            The gate's answer as JSON; None also for a call that was cancelled.

        Raises:
            RpcError: For an unknown method.
        """
        ended = anyio.Event()
        with anyio.CancelScope() as scope:
            self._gate_calls[number] = (scope, ended)
            try:
                if method == "review_subagent_result":
                    result = SUBAGENT_RESULT.validate_python(subject)
                    review = await self._gate.review_subagent_result(result)
                    return GATE_RESULT.dump_python(review, mode="json")
                step = Step.model_validate(subject)
                if method == "pre_tool_use":
                    decision = await self._gate.pre_tool_use(step)
                    return GATE_RESULT.dump_python(decision, mode="json")
                if method == "ask":
                    answer = await self._gate.ask(step)
                    return HUMAN_ANSWER.dump_python(answer, mode="json")
                if method == "review_write_set":
                    return await self._gate.review_write_set(step)
                if method == "tool_succeeded":
                    return await self._gate.tool_succeeded(step)
                raise RpcError(-32601, f"unknown gate method {method}")
            finally:
                del self._gate_calls[number]
                ended.set()
        return None

    # ---------------------------------------------------------------- Runner

    async def wait_ready(self) -> None:
        """Return once the session takes messages and `session_id` is set."""
        await self._ready.wait()

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a message of the user.

        Args:
            text: The text.
            priority: "next" reaches the running turn, "later" gets a turn of its own.
            images: Images the user attached.

        Raises:
            ConnectionError: As for `_call`, with the other exceptions of `GONE`: the session
                has not started, or the process has ended.
        """
        attached = [image.model_dump(mode="json") for image in images]
        async with self._sending:
            await self._call("send", text=text, priority=priority, images=attached)

    async def send_note(self, text: str) -> None:
        """Send a message of calu's own; it starts a turn if none runs.

        Args:
            text: The text. It is dropped if the process has ended.
        """
        with contextlib.suppress(*GONE):
            await self._call("send_note", text=text)

    async def interrupt(self) -> None:
        """End the running turn; the session goes on. Nothing to do if the process has ended."""
        with contextlib.suppress(*GONE):
            await self._call("interrupt")

    async def stop(self) -> None:
        """End the session, and the process if it does not do so within `STOP_S`."""
        self._stopped = True
        if self._child is None:
            return
        with anyio.move_on_after(STOP_S), contextlib.suppress(*GONE):
            await self._call("stop")
            await self._over.wait()
        if not self._over.is_set():
            await self._child.end()

    async def side_question(self, question: str, history: Sequence[tuple[str, str]] = ()) -> str:
        """Ask the model a question beside the work (`CodingAgent.side_question`).

        Args:
            question: The question.
            history: Earlier side questions with their answers, oldest first.

        Returns:
            The answer.

        Raises:
            SideQuestionFailed: If there was none.
        """
        try:
            return await self._call("side_question", question=question, history=list(history))
        except GONE:
            raise SideQuestionFailed("The session has ended.") from None

    async def context_usage(self) -> ContextUsage | None:
        """Report how full the model's context window is.

        Returns:
            As `PydanticAiRunner.context_usage`; None also while no session runs.
        """
        try:
            usage = await self._call("context_usage")
        except GONE:
            return None
        return ContextUsage.model_validate(usage) if usage else None

    async def set_model(self, model: str | None) -> None:
        """Use another model from the next turn on; hands over its provider's key.

        Args:
            model: A Pydantic AI model string; None for the one the session started with.

        Raises:
            ModelChangeFailed: If the model cannot be used, for example without its key.
        """
        environ = provider_environment(model or self._model, os.environ)
        try:
            await self._call("set_model", model=model, environ=environ)
        except GONE:
            raise ModelChangeFailed("The session has ended.") from None


# ---------------------------------------------------------------------------- The agent's side


class _RemoteGate:
    """The session's `ToolGate`, asked over the connection."""

    def __init__(self, peer: Peer) -> None:
        """Remember the connection.

        Args:
            peer: The connection to calu.
        """
        self._peer = peer
        self._numbers = itertools.count(1)

    async def _ask(self, method: str, subject: Any) -> Any:
        """Ask one question and wait for its answer, or until this call is cancelled.

        Args:
            method: The method of `ToolGate`.
            subject: Its argument as JSON.

        Returns:
            The answer as JSON.
        """
        number = next(self._numbers)
        try:
            return await self._peer.request(
                "gate", {"id": number, "method": method, "subject": subject}
            )
        except anyio.get_cancelled_exc_class():
            # The session must have let go of the call before the agent goes on.
            with anyio.CancelScope(shield=True):
                try:
                    await self._peer.request("cancel", {"id": number})
                except OSError:
                    pass  # calu is gone, and this process ends too
            raise

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Ask whether a call may run.

        Args:
            step: The call.

        Returns:
            The decision.
        """
        answer = await self._ask("pre_tool_use", step.model_dump(mode="json"))
        return GATE_RESULT.validate_python(answer)

    async def ask(self, step: Step) -> HumanAnswer:
        """Wait for a person's decision.

        Args:
            step: The call.

        Returns:
            The answer.
        """
        answer = await self._ask("ask", step.model_dump(mode="json"))
        return HUMAN_ANSWER.validate_python(answer)

    async def review_write_set(self, step: Step) -> str:
        """Have a finished command's changes reviewed.

        Args:
            step: The command.

        Returns:
            A note for the agent, or "".
        """
        return str(await self._ask("review_write_set", step.model_dump(mode="json")) or "")

    async def tool_succeeded(self, step: Step) -> None:
        """Report that a call has run without error.

        Args:
            step: The call.
        """
        await self._ask("tool_succeeded", step.model_dump(mode="json"))

    async def review_subagent_result(self, result: SubagentResult) -> GateResult:
        """Have a subagent's result reviewed.

        Args:
            result: The result.

        Returns:
            Whether the main agent may have it, and a note for the main agent.
        """
        subject = SUBAGENT_RESULT.dump_python(result, mode="json")
        return GATE_RESULT.validate_python(await self._ask("review_subagent_result", subject))


class _Hosted:
    """The agent of this process, driven by calu's messages."""

    def __init__(self, model: Model | None) -> None:
        """Wait for `run`.

        Args:
            model: Used in place of the model that calu names, by tests; None for that one.
        """
        self._played = model
        self._runner: PydanticAiRunner | None = None
        self._stopped = False
        self.peer: Peer

    async def handle(self, method: str, params: dict[str, Any]) -> Any:
        """Handle a message of calu (the table in the module's docstring).

        Args:
            method: The message.
            params: Its parameters.

        Returns:
            The answer.

        Raises:
            RpcError: If the method failed; `data` is the exception's name (`ERRORS`).
        """
        try:
            return await self._act(method, params)
        except Exception as exc:
            cause: BaseException = exc
            while isinstance(cause, BaseExceptionGroup) and len(cause.exceptions) == 1:
                cause = cause.exceptions[0]
            name = type(cause).__name__
            if name not in ERRORS:
                log.error("%s failed", method, exc_info=cause)
            raise RpcError(-32000, str(cause) or name, name) from None

    async def _act(self, method: str, params: dict[str, Any]) -> Any:
        """Carry out a message.

        Args:
            method: The message.
            params: Its parameters.

        Returns:
            The answer.

        Raises:
            ConnectionError: If there is no session yet.
        """
        if method == "run":
            return await self._run(**params)
        self._stopped = self._stopped or method == "stop"
        runner = self._runner
        if runner is None:
            if self._stopped:
                return None  # `_run` sees it
            raise ConnectionError("the session has not started")
        if method == "send":
            images = [ChatImage.model_validate(image) for image in params["images"]]
            return await runner.send(params["text"], params["priority"], images)
        if method == "set_model":
            self._take_secrets(params["environ"])
            return await runner.set_model(params["model"])
        if method == "context_usage":
            usage = await runner.context_usage()
            return usage and usage.model_dump(mode="json")
        plain: dict[str, Callable[..., Awaitable[Any]]] = {
            "send_note": runner.send_note,
            "interrupt": runner.interrupt,
            "stop": runner.stop,
            "side_question": runner.side_question,
        }
        return await plain[method](**params)

    def _take_secrets(self, environ: dict[str, str]) -> None:
        """Put a provider's variables where its library looks for them, and nowhere else.

        Args:
            environ: The variables. No program that this process starts gets them.
        """
        asuser.hide(environ)
        os.environ.update(environ)

    async def _run(
        self,
        *,
        workspace: str,
        config: dict[str, Any],
        model: str,
        environ: dict[str, str],
        system_append: str,
        hidden_env: list[str],
        storage_root: str,
        resume_id: str | None,
        fork: dict[str, Any] | None,
        session_id: str | None,
    ) -> None:
        """Run the session until it ends.

        Side effects: those of `PydanticAiRunner.run`; adds `environ` to this process's
        environment, and to what the agent's commands don't get.

        Args:
            workspace: The project directory.
            config: The harness's settings.
            model: The model by name.
            environ: What its provider needs (`provider_environment`).
            system_append: What calu adds to the system prompt.
            hidden_env: Names of variables the commands don't get.
            storage_root: Where conversations are kept.
            resume_id: As for `Runner.run`.
            fork: As for `Runner.run`.
            session_id: As for `Runner.run`.
        """
        self._take_secrets(environ)
        runner = PydanticAiRunner(
            Path(workspace),
            PydanticAiConfig.model_validate(config),
            self._played or model,
            system_append=system_append,
            hidden_env=frozenset(hidden_env) | environ.keys(),
            storage_root=Path(storage_root),
        )
        self._runner = runner
        if self._stopped:
            return

        async def report(event: Event) -> None:
            """Send calu an event and wait until the session has taken it.

            Args:
                event: The event.
            """
            sent = {"method": event.method, "event": event.model_dump(mode="json")}
            await self.peer.request("event", sent)

        async def say_ready() -> None:
            """Tell calu the conversation's id once it is known."""
            await runner.wait_ready()
            await self.peer.notify("ready", {"session_id": runner.session_id})

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(say_ready)
            await runner.run(
                _RemoteGate(self.peer), report, resume_id, FORK.validate_python(fork), session_id
            )
            tasks.cancel_scope.cancel()


def main(model: Model | None = None) -> None:
    """Become the agent's user and serve calu on stdin and stdout until stdin ends.

    Side effects: replaces stdin by `/dev/null` and stdout by stderr, so that nothing a library
    or a command prints gets into the connection. Changes this process's groups, gid and uid for
    good; makes its memory unreadable for the user's other processes.

    Args:
        model: Used in place of the model that calu names; for tests.

    Raises:
        SystemExit: With status `REFUSED` if calu's launch record is missing, the user cannot be
            taken or the memory cannot be protected; the reason is on stderr.
    """
    requests = anyio.wrap_file(os.fdopen(os.dup(0), encoding="utf-8", errors="replace"))
    answers = anyio.wrap_file(os.fdopen(os.dup(1), "w", encoding="utf-8", errors="replace"))
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    try:
        become(LaunchSpec.parse(os.environ.pop(LAUNCH_ENV, "")))
        # After the change of the user, which may set the flag (`fs.suid_dumpable`).
        problem = "" if harden_process() else "the memory of this process cannot be protected"
    except LaunchError as exc:
        problem = str(exc)
    if problem:
        print(problem, file=sys.stderr)
        raise SystemExit(REFUSED)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

    async def write_line(line: str) -> None:
        """Write one message.

        Args:
            line: The message without its newline.
        """
        await answers.write(line + "\n")
        await answers.flush()

    hosted = _Hosted(model)
    hosted.peer = Peer(requests.readline, write_line, hosted.handle)
    anyio.run(hosted.peer.serve)


if __name__ == "__main__":
    main()
